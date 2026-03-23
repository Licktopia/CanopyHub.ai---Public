"""
PostgreSQL + pgvector vector store repository.

This module is the *only* place in the codebase that touches PostgreSQL directly.
Services and API handlers go through this class — never call psycopg2 from anywhere else.

Design:
  - One `chunks` table holds all chunks for all documents.
    Per-document filtering is done via SQL WHERE on document_id.
  - A `documents` table stores document-level metadata (replacing document_registry.json).
  - A `bundles` table stores bundle-level metadata (replacing bundle_registry.json).
  - pgvector's <=> cosine-distance operator handles similarity search.

Bundle design:
  - bundle_id is stored in every chunk row (empty string when unassigned).
    This allows assign/remove to update in-place without re-embedding.
  - Bundle-scoped queries filter chunks by document_id list derived from
    the documents table — keeps BM25 consistent.

Connection modes:
  - Production: pass a DSN (or rely on DATABASE_URL env var); a persistent
    psycopg2 connection is created and reused.
  - Tests: pass a pre-built `conn` object (psycopg2 connection opened against
    a test database). The store does not close injected connections.
"""

import json
import logging
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import psycopg2
import psycopg2.extras

from shared.config import settings
from shared.models.schemas import (
    BundleDocumentEntry,
    BundleRecord,
    BundleRole,
    ChunkMetadata,
    ChunkType,
    CitationMetadata,
    DocumentChunk,
    DocumentEntityIndex,
    DocumentRecord,
    EmbeddedChunk,
    EntityIndexEntry,
)

logger = logging.getLogger(__name__)


# ── Schema DDL ────────────────────────────────────────────────────────────────
# Keep the DDL here (not only in schema.sql) so the store is self-bootstrapping.
# All statements use IF NOT EXISTS — safe to run repeatedly.

_SCHEMA_SQL = (Path(__file__).parent / "schema.sql").read_text()


# ── Helpers ───────────────────────────────────────────────────────────────────

def _vec_str(v: list[float]) -> str:
    """Format a float list as a pgvector literal: '[1.0,2.0,...]'.

    pgvector accepts this format in a SQL cast: %s::vector
    """
    return "[" + ",".join(str(x) for x in v) + "]"


def _row_to_chunk(row: dict) -> DocumentChunk:
    """Deserialize a psycopg2 RealDictRow into a DocumentChunk.

    psycopg2 returns JSONB columns as Python dicts/lists and array columns as
    Python lists, so no manual JSON parsing is needed here.
    """
    # page_bboxes: JSONB → dict[str, tuple[float,...]] | None
    page_bboxes = None
    if row.get("page_bboxes"):
        page_bboxes = {k: tuple(v) for k, v in row["page_bboxes"].items()}

    meta = ChunkMetadata(
        document_id=row["document_id"],
        document_name=row["document_name"],
        chunk_id=row["chunk_id"],
        page_numbers=list(row["page_numbers"]) if row["page_numbers"] else [],
        doc_page_numbers=list(row["doc_page_numbers"]) if row["doc_page_numbers"] else None,
        section_title=row["section_title"],
        chunk_type=ChunkType(row["chunk_type"]),
        token_count=int(row["token_count"]),
        page_bboxes=page_bboxes,
        has_figure=bool(row["has_figure"]),
        figure_caption=row["figure_caption"],
        entity_mentions=row.get("entity_mentions"),
        file_format=row.get("file_format", "pdf"),
    )
    return DocumentChunk(text=row["text"], metadata=meta)


def _doc_page_lt(a: str, b: str) -> bool:
    """
    Compare two doc page labels for ordering.

    Doc page labels are strings (e.g. "3", "13", "A-1"). Try numeric comparison
    first so "3" < "13" works correctly; fall back to lexicographic comparison
    for non-numeric labels like Roman numerals or appendix letters.
    """
    try:
        return int(a) < int(b)
    except (ValueError, TypeError):
        return a < b


# ── PGVectorStore ─────────────────────────────────────────────────────────────

class PGVectorStore:
    """
    Repository layer for storing and retrieving document chunks via PostgreSQL + pgvector.

    The calling pattern throughout the project:
      1. IngestionService calls add_chunks() after embedding.
      2. IngestionService calls register_document() to record document-level info.
      3. Retriever calls query() to find relevant chunks.
      4. API endpoints call list_documents() / delete_document().

    All PostgreSQL interaction is encapsulated here. No other module imports psycopg2.
    """

    def __init__(
        self,
        dsn: str | None = None,
        conn: "psycopg2.extensions.connection | None" = None,
    ) -> None:
        """
        Initialize the vector store.

        Args:
            dsn:  PostgreSQL DSN string (e.g. "postgresql://user:pass@host/db").
                  Defaults to settings.database_url. Ignored when conn is provided.
            conn: Optional pre-built psycopg2 connection. Pass this in tests to avoid
                  opening a new connection per test — the caller manages the connection
                  lifecycle. Schema creation still runs on __init__.
        """
        if conn is not None:
            # Test path: caller injects a pre-built connection and manages its lifecycle.
            # _ensure_schema() creates tables directly so tests work without Alembic.
            self._db = conn
            self._owns_conn = False
            self._ensure_schema()
        else:
            # Production path: schema is managed by Alembic (run at app startup in
            # query/main.py lifespan before this constructor is called).
            effective_dsn = dsn or settings.database_url
            self._db = psycopg2.connect(effective_dsn)
            self._db.autocommit = False
            self._owns_conn = True

        logger.info("PGVectorStore initialized")

    def _ensure_schema(self) -> None:
        """Create all tables and indexes idempotently (IF NOT EXISTS).

        Sets a short lock_timeout so that DDL statements (like CREATE INDEX)
        fail fast rather than waiting indefinitely if another session holds a
        lock — this prevents the task from hanging on startup.
        """
        with self._db.cursor() as cur:
            cur.execute("SET lock_timeout = '10s'")
            cur.execute(_SCHEMA_SQL)
        self._db.commit()

    def _ensure_connection(self) -> None:
        """Re-establish the database connection if it has been lost.

        A single persistent psycopg2 connection will be dropped if the RDS
        instance reboots (e.g. after a minor version upgrade or failover).
        This method detects a closed or broken connection and reconnects so
        that the next query succeeds without requiring a container restart.
        Only called when we own the connection (i.e. not in test mode).
        """
        if not self._owns_conn:
            return
        try:
            # closed == 0 means open; anything else means the connection is gone
            if self._db.closed != 0:
                raise psycopg2.OperationalError("connection closed")
            # ping with a cheap query
            self._db.cursor().execute("SELECT 1")
        except psycopg2.OperationalError:
            logger.warning("Database connection lost — reconnecting")
            try:
                self._db.close()
            except Exception:
                pass
            self._db = psycopg2.connect(settings.database_url)
            self._db.autocommit = False
            logger.info("Database reconnected successfully")
        except psycopg2.DatabaseError:
            # Connection is alive but stuck in a failed transaction (e.g. after
            # an aborted migration or a prior query error).  Roll back to clear
            # the aborted state so subsequent queries can proceed normally.
            logger.warning("Database connection in failed transaction state — rolling back")
            try:
                self._db.rollback()
            except Exception:
                pass

    def _cur(self) -> "psycopg2.extras.RealDictCursor":
        """Return a RealDictCursor so column names are accessible by name."""
        self._ensure_connection()
        return self._db.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

    def close(self) -> None:
        """Close the database connection if we own it."""
        if self._owns_conn:
            self._db.close()

    # ── Write Operations ───────────────────────────────────────────────────────

    def add_chunks(self, embedded_chunks: list[EmbeddedChunk]) -> None:
        """
        Store a batch of embedded chunks in PostgreSQL.

        Uses ON CONFLICT DO UPDATE so re-ingesting the same document is safe —
        existing chunks are overwritten with fresh embeddings rather than duplicated.

        Bundle membership is managed separately via the bundle_documents join table;
        chunks no longer carry a bundle_id column.

        Args:
            embedded_chunks: Output of the Embedder — chunks paired with their vectors.
        """
        if not embedded_chunks:
            return

        with self._cur() as cur:
            psycopg2.extras.execute_values(
                cur,
                """
                INSERT INTO chunks (
                    chunk_id, document_id, document_name, text, embedding,
                    page_numbers, doc_page_numbers, section_title,
                    chunk_type, token_count, page_bboxes,
                    has_figure, figure_caption, entity_mentions, file_format
                ) VALUES %s
                ON CONFLICT (chunk_id) DO UPDATE SET
                    text            = EXCLUDED.text,
                    embedding       = EXCLUDED.embedding,
                    page_numbers    = EXCLUDED.page_numbers,
                    doc_page_numbers= EXCLUDED.doc_page_numbers,
                    section_title   = EXCLUDED.section_title,
                    chunk_type      = EXCLUDED.chunk_type,
                    token_count     = EXCLUDED.token_count,
                    page_bboxes     = EXCLUDED.page_bboxes,
                    has_figure      = EXCLUDED.has_figure,
                    figure_caption  = EXCLUDED.figure_caption,
                    entity_mentions = EXCLUDED.entity_mentions,
                    file_format     = EXCLUDED.file_format
                """,
                [
                    (
                        ec.chunk.metadata.chunk_id,
                        ec.chunk.metadata.document_id,
                        ec.chunk.metadata.document_name,
                        ec.chunk.text,
                        _vec_str(ec.embedding),
                        ec.chunk.metadata.page_numbers or [],
                        ec.chunk.metadata.doc_page_numbers,
                        ec.chunk.metadata.section_title,
                        ec.chunk.metadata.chunk_type.value,
                        ec.chunk.metadata.token_count,
                        psycopg2.extras.Json(ec.chunk.metadata.page_bboxes)
                        if ec.chunk.metadata.page_bboxes else None,
                        ec.chunk.metadata.has_figure,
                        ec.chunk.metadata.figure_caption,
                        psycopg2.extras.Json(ec.chunk.metadata.entity_mentions)
                        if ec.chunk.metadata.entity_mentions is not None else None,
                        ec.chunk.metadata.file_format,
                    )
                    for ec in embedded_chunks
                ],
                # %s::vector casts the string literal '[1.0,2.0,...]' to pgvector type
                template="(%s, %s, %s, %s, %s::vector, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            )
        self._db.commit()
        logger.debug("Stored %d chunks in PostgreSQL", len(embedded_chunks))

    def register_document(
        self,
        document_id: str,
        filename: str,
        document_name: str,
        page_count: int,
        chunk_count: int,
        abbreviations: dict[str, str] | None = None,
        description: str | None = None,
        # Ingestion quality signal columns — all optional; None = not computed.
        has_toc: bool | None = None,
        table_count: int | None = None,
        avg_chars_per_chunk: int | None = None,
        section_title_coverage: float | None = None,
        vision_chunk_count: int | None = None,
        figure_extraction_error_count: int | None = None,
        entity_count: int | None = None,
        toc: list[dict] | None = None,
        citation_metadata: CitationMetadata | None = None,
    ) -> None:
        """
        Record document-level metadata in the documents table.

        Called by IngestionService after add_chunks() completes.
        Uses ON CONFLICT DO UPDATE so re-ingesting is safe.

        Bundle membership is managed separately via assign_document_to_bundle()
        (stored in the bundle_documents join table, not on the document row).

        Quality signal columns are optional keyword arguments; pass them when
        the value is available at ingestion time.  quality_notes is never
        touched here — it is written only by update_quality_notes() when the
        user dismisses a warning in the UI.
        """
        with self._cur() as cur:
            cur.execute(
                """
                INSERT INTO documents (
                    document_id, filename, document_name,
                    page_count, chunk_count, abbreviations, description,
                    has_toc, table_count, avg_chars_per_chunk,
                    section_title_coverage, vision_chunk_count,
                    figure_extraction_error_count, entity_count, toc,
                    citation_metadata
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s, %s, %s
                )
                ON CONFLICT (document_id) DO UPDATE SET
                    filename                      = EXCLUDED.filename,
                    document_name                 = EXCLUDED.document_name,
                    page_count                    = EXCLUDED.page_count,
                    chunk_count                   = EXCLUDED.chunk_count,
                    abbreviations                 = EXCLUDED.abbreviations,
                    description                   = EXCLUDED.description,
                    has_toc                       = EXCLUDED.has_toc,
                    table_count                   = EXCLUDED.table_count,
                    avg_chars_per_chunk           = EXCLUDED.avg_chars_per_chunk,
                    section_title_coverage        = EXCLUDED.section_title_coverage,
                    vision_chunk_count            = EXCLUDED.vision_chunk_count,
                    figure_extraction_error_count = EXCLUDED.figure_extraction_error_count,
                    entity_count                  = EXCLUDED.entity_count,
                    toc                           = EXCLUDED.toc,
                    citation_metadata             = EXCLUDED.citation_metadata
                """,
                (
                    document_id, filename, document_name,
                    page_count, chunk_count,
                    psycopg2.extras.Json(abbreviations or {}),
                    description,
                    has_toc, table_count, avg_chars_per_chunk,
                    section_title_coverage, vision_chunk_count,
                    figure_extraction_error_count, entity_count,
                    psycopg2.extras.Json(toc) if toc else None,
                    psycopg2.extras.Json(citation_metadata.model_dump(mode="json")) if citation_metadata else None,
                ),
            )
        self._db.commit()
        logger.info(
            "Registered document %s (%s, %d pages, %d chunks, %d abbreviations)",
            document_id, filename, page_count, chunk_count, len(abbreviations or {}),
        )

    def update_quality_notes(
        self,
        document_id: str,
        signals: dict[str, dict],
    ) -> None:
        """
        Merge per-signal dismissal entries into the document's quality_notes.

        Only the keys present in `signals` are touched; all other existing
        entries in quality_notes are preserved (jsonb || jsonb merge).

        Args:
            document_id: Target document.
            signals:     Dict mapping signal key → {"dismissed": bool, "note": str}.
        """
        with self._cur() as cur:
            cur.execute(
                """
                UPDATE documents
                SET quality_notes = quality_notes || %s::jsonb
                WHERE document_id = %s
                """,
                (psycopg2.extras.Json(signals), document_id),
            )
            if cur.rowcount == 0:
                raise ValueError(f"Document not found: {document_id}")
        self._db.commit()
        logger.info("Updated quality_notes for document %s: %s", document_id, list(signals))

    def update_citation_metadata(
        self,
        document_id: str,
        citation_metadata: CitationMetadata,
    ) -> None:
        """
        Replace the citation_metadata JSONB on a document row.

        Called from the ingestion UI when a lawyer reviews/corrects the
        auto-extracted citation fields, and from the backfill script.

        Args:
            document_id:       Target document.
            citation_metadata: Validated CitationMetadata to store.

        Raises:
            ValueError: If the document_id does not exist.
        """
        with self._cur() as cur:
            cur.execute(
                """
                UPDATE documents
                SET citation_metadata = %s
                WHERE document_id = %s
                """,
                (
                    psycopg2.extras.Json(citation_metadata.model_dump(mode="json")),
                    document_id,
                ),
            )
            if cur.rowcount == 0:
                raise ValueError(f"Document not found: {document_id}")
        self._db.commit()
        logger.info(
            "Updated citation_metadata for document %s: type=%s, verified=%s",
            document_id, citation_metadata.citation_type, citation_metadata.verified,
        )

    def get_citation_metadata_batch(
        self,
        document_ids: list[str],
    ) -> dict[str, CitationMetadata]:
        """
        Fetch citation_metadata for multiple documents in one query.

        Returns a dict mapping document_id → CitationMetadata for documents
        that have non-NULL citation_metadata. Documents without metadata are
        omitted from the result.

        Used by the retriever to populate SourceChunk.citation_metadata
        without N+1 queries.
        """
        if not document_ids:
            return {}
        with self._cur() as cur:
            cur.execute(
                """
                SELECT document_id, citation_metadata
                FROM documents
                WHERE document_id = ANY(%s)
                  AND citation_metadata IS NOT NULL
                """,
                (list(document_ids),),
            )
            rows = cur.fetchall()
        return {
            row["document_id"]: CitationMetadata(**row["citation_metadata"])
            for row in rows
        }

    def update_document_toc(self, document_id: str, toc: list[dict]) -> None:
        """
        Store (or replace) the structured TOC for a document.

        Used by the backfill script to populate toc for documents ingested
        before this column was added.

        Args:
            document_id: Target document.
            toc:         List of {level, title, page} dicts.
        """
        with self._cur() as cur:
            cur.execute(
                "UPDATE documents SET toc = %s WHERE document_id = %s",
                (psycopg2.extras.Json(toc), document_id),
            )
            if cur.rowcount == 0:
                raise ValueError(f"Document not found: {document_id}")
        self._db.commit()
        logger.info("Stored TOC for document %s (%d entries)", document_id, len(toc))

    def get_document_toc(self, document_id: str) -> list[dict] | None:
        """
        Return the stored structured TOC for a document, or None if not set.

        Each entry is {"level": int, "title": str, "page": int}.
        """
        with self._cur() as cur:
            cur.execute(
                "SELECT toc FROM documents WHERE document_id = %s",
                (document_id,),
            )
            row = cur.fetchone()
        if row is None or row["toc"] is None:
            return None
        return row["toc"]

    # ── Bundle Write Operations ────────────────────────────────────────────────

    def create_bundle(
        self,
        bundle_id: str,
        title: str,
        program: str,
        is_draft: bool = False,
        predecessor_bundle_id: str | None = None,
    ) -> BundleRecord:
        """
        Create a new empty bundle row.

        Args:
            bundle_id:            UUID for the new bundle (caller generates it).
            title:                Human-readable name for the bundle.
            program:              Regulatory program (e.g. 'regional_haze', 'naaqs').
            is_draft:             When True, the bundle is hidden from the query app
                                  until promoted via promote_bundle().
            predecessor_bundle_id: bundle_id this draft will supersede on promotion.
        """
        now = datetime.now(timezone.utc).isoformat()
        with self._cur() as cur:
            cur.execute(
                """
                INSERT INTO bundles (bundle_id, title, created_at, program, is_draft, predecessor_bundle_id)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (bundle_id, title, now, program, is_draft, predecessor_bundle_id),
            )
        self._db.commit()
        logger.info(
            "Created bundle %s (%r, program=%s, is_draft=%s)", bundle_id, title, program, is_draft
        )
        return BundleRecord(
            bundle_id=bundle_id,
            title=title,
            created_at=now,
            master_document_id=None,
            documents=[],
            program=program,
            version=1,
            is_draft=is_draft,
            predecessor_bundle_id=predecessor_bundle_id,
        )

    def delete_bundle(self, bundle_id: str) -> None:
        """
        Remove a bundle row. Does NOT touch member documents or their chunks.

        The caller (IngestionService) is responsible for removing documents
        from the bundle first or deleting them entirely.
        """
        with self._cur() as cur:
            cur.execute("DELETE FROM bundles WHERE bundle_id = %s", (bundle_id,))
        self._db.commit()
        logger.info("Deleted bundle %s from bundles table", bundle_id)

    def assign_document_to_bundle(
        self,
        document_id: str,
        bundle_id: str,
        bundle_role: BundleRole,
        role: str | None,
        description: str | None,
    ) -> None:
        """
        Assign a document to a bundle by inserting a row in bundle_documents.

        A document can now belong to multiple bundles simultaneously (this is
        what makes partial re-ingestion work — unchanged documents are shared
        across bundle versions without re-embedding).

        Enforces the one-master-per-bundle rule.

        Raises:
            KeyError:   document_id not registered.
            ValueError: bundle_role is "master" and a different master already exists.
        """
        with self._cur() as cur:
            cur.execute(
                "SELECT document_id FROM documents WHERE document_id = %s", (document_id,)
            )
            if cur.fetchone() is None:
                raise KeyError(f"Document {document_id!r} not registered")

        if bundle_role == "master":
            existing_master = self.get_bundle_master_document_id(bundle_id)
            if existing_master is not None and existing_master != document_id:
                raise ValueError(
                    f"Bundle {bundle_id!r} already has a master document: {existing_master!r}. "
                    "Remove or reassign it before designating a new master."
                )

        with self._cur() as cur:
            cur.execute(
                """
                INSERT INTO bundle_documents (bundle_id, document_id, bundle_role, role, description)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (bundle_id, document_id) DO UPDATE
                    SET bundle_role = EXCLUDED.bundle_role,
                        role        = EXCLUDED.role,
                        description = COALESCE(EXCLUDED.description, bundle_documents.description)
                """,
                (bundle_id, document_id, bundle_role, role, description),
            )
        self._db.commit()
        logger.info(
            "Assigned document %s to bundle %s (%s)", document_id, bundle_id, bundle_role
        )

    def update_document_metadata(
        self,
        document_id: str,
        document_name: str | None = None,
        description: str | None = None,
    ) -> None:
        """
        Update mutable metadata on a document row.

        Args:
            document_id:   The document to update.
            document_name: New human-readable name for citations (if changing).
            description:   New auto-generated summary text (if changing).
        """
        updates = {}
        if document_name is not None:
            updates["document_name"] = document_name
        if description is not None:
            updates["description"] = description
        if not updates:
            return
        set_clause = ", ".join(f"{col} = %s" for col in updates)
        with self._cur() as cur:
            cur.execute(
                f"UPDATE documents SET {set_clause} WHERE document_id = %s",
                (*updates.values(), document_id),
            )
        self._db.commit()
        logger.info("Updated document %s metadata: %s", document_id, list(updates))

    def update_bundle_title(self, bundle_id: str, title: str) -> None:
        """
        Update the display title of a bundle.

        Args:
            bundle_id: The bundle to rename.
            title:     New human-readable title.
        """
        with self._cur() as cur:
            cur.execute(
                "UPDATE bundles SET title = %s WHERE bundle_id = %s",
                (title, bundle_id),
            )
        self._db.commit()
        logger.info("Renamed bundle %s to %r", bundle_id, title)

    def update_bundle_program(self, bundle_id: str, program: str) -> None:
        """
        Update the regulatory program of a bundle.

        Args:
            bundle_id: The bundle to update.
            program:   New program identifier (e.g. 'regional_haze', 'naaqs').
        """
        with self._cur() as cur:
            cur.execute(
                "UPDATE bundles SET program = %s WHERE bundle_id = %s",
                (program, bundle_id),
            )
        self._db.commit()
        logger.info("Updated bundle %s program to %r", bundle_id, program)

    def remove_document_from_bundle(self, document_id: str, bundle_id: str | None = None) -> None:
        """
        Remove a document from one or all bundles.

        If bundle_id is provided, removes only the membership for that specific
        bundle (the document may still belong to other bundles). If bundle_id is
        None, removes ALL bundle memberships for the document (makes it standalone).

        Raises:
            KeyError: document_id not registered.
        """
        with self._cur() as cur:
            cur.execute(
                "SELECT document_id FROM documents WHERE document_id = %s", (document_id,)
            )
            if cur.fetchone() is None:
                raise KeyError(f"Document {document_id!r} not registered")

            if bundle_id is not None:
                cur.execute(
                    "DELETE FROM bundle_documents WHERE document_id = %s AND bundle_id = %s",
                    (document_id, bundle_id),
                )
            else:
                cur.execute(
                    "DELETE FROM bundle_documents WHERE document_id = %s",
                    (document_id,),
                )
        self._db.commit()
        if bundle_id:
            logger.info("Removed document %s from bundle %s", document_id, bundle_id)
        else:
            logger.info("Removed document %s from all bundles (now standalone)", document_id)

    # ── Read Operations ────────────────────────────────────────────────────────

    def query(
        self,
        query_embedding: list[float],
        n_results: int = 10,
        document_id: str | None = None,
        document_ids: list[str] | None = None,
    ) -> list[DocumentChunk]:
        """
        Find the most semantically similar chunks for a query embedding.

        Uses pgvector's <=> cosine-distance operator (lower = more similar).

        Args:
            query_embedding: Dense embedding vector for the user's query.
            n_results:       Maximum number of chunks to return.
            document_id:     Restrict search to this single document.
            document_ids:    Restrict search to this set of documents (bundle scope).
                             Mutually exclusive with document_id.

        Returns:
            Chunks ordered by cosine similarity (most similar first).
        """
        vec = _vec_str(query_embedding)
        conditions: list[str] = []
        params: list = []

        if document_id is not None:
            conditions.append("document_id = %s")
            params.append(document_id)
        elif document_ids is not None:
            if not document_ids:
                return []
            conditions.append("document_id = ANY(%s)")
            params.append(document_ids)

        where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
        # Append vec + limit after the WHERE params
        params.extend([vec, n_results])

        sql = f"""
            SELECT chunk_id, document_id, document_name, text,
                   page_numbers, doc_page_numbers, section_title,
                   chunk_type, token_count, page_bboxes,
                   has_figure, figure_caption, entity_mentions, file_format
            FROM chunks
            {where}
            ORDER BY embedding <=> %s::vector
            LIMIT %s
        """
        with self._cur() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()

        return [_row_to_chunk(dict(row)) for row in rows]

    def get_document_chunks(self, document_id: str) -> list[DocumentChunk]:
        """
        Retrieve all chunks for a document (no similarity ranking).

        Used to reconstruct a document for evaluation, BM25 rebuilds, or debugging.
        """
        with self._cur() as cur:
            cur.execute(
                """
                SELECT chunk_id, document_id, document_name, text,
                       page_numbers, doc_page_numbers, section_title,
                       chunk_type, token_count, page_bboxes,
                       has_figure, figure_caption, entity_mentions, file_format
                FROM chunks
                WHERE document_id = %s
                """,
                (document_id,),
            )
            rows = cur.fetchall()
        return [_row_to_chunk(dict(row)) for row in rows]

    def fts_search(
        self,
        query: str,
        n_results: int = 10,
        document_id: str | None = None,
        document_ids: list[str] | None = None,
    ) -> list[DocumentChunk]:
        """
        Full-text keyword search using PostgreSQL tsvector + ts_rank_cd.

        Replaces the in-memory BM25 pickle index. Results are always in sync with
        the chunks table — no startup rebuild, no stale index after ingestion.

        Scoring uses ts_rank_cd (cover density) with normalization flag 1
        (divide by 1 + log(document length)), which approximates BM25's length
        normalization. Cover density rewards chunks where query terms appear
        close together — important for legal phrase queries like "BART determination".

        Uses OR logic between query terms: plainto_tsquery builds a safe stemmed
        tsquery from the input, then all ' & ' (AND) operators are replaced with
        ' | ' (OR) so any chunk containing at least one query term is eligible.
        ts_rank_cd still scores by term density and proximity, so chunks matching
        more terms rank higher — OR only widens the candidate set, not the ranking.

        Args:
            query:        The user's natural-language query string.
            n_results:    Maximum number of chunks to return.
            document_id:  Restrict search to a single document.
            document_ids: Restrict search to this set of documents (bundle scope).
                          Mutually exclusive with document_id.

        Returns:
            DocumentChunk list ordered by ts_rank_cd score descending.
            Chunks with no matching tokens are excluded (WHERE @@ filters them out).
        """
        if not query.strip():
            return []

        # Build WHERE clause and params dynamically.
        # Parameter ordering must match the order of %s placeholders in the SQL:
        #   1. ts_rank_cd tsquery (SELECT clause)
        #   2. fts_vector @@ tsquery (WHERE clause)
        #   3. optional document_id / document_ids filter
        #   4. LIMIT
        # OR-based tsquery: convert plainto_tsquery AND terms to OR so any
        # matching term makes a chunk eligible. ts_rank_cd still scores by
        # term density, so chunks with more matches rank higher.
        conditions: list[str] = [
            "fts_vector @@ to_tsquery('english', "
            "regexp_replace(plainto_tsquery('english', %s)::text, ' & ', ' | ', 'g'))"
        ]
        # where_params[0] is for the @@ condition; will be prepended with the
        # SELECT ts_rank_cd param below to get final ordered params list.
        where_params: list = [query]

        if document_id is not None:
            conditions.append("document_id = %s")
            where_params.append(document_id)
        elif document_ids is not None:
            if not document_ids:
                return []
            conditions.append("document_id = ANY(%s)")
            where_params.append(document_ids)

        where = "WHERE " + " AND ".join(conditions)
        # Full param list: [select_query, where_query, ...filters..., n_results]
        params: list = [query] + where_params + [n_results]

        sql = f"""
            SELECT chunk_id, document_id, document_name, text,
                   page_numbers, doc_page_numbers, section_title,
                   chunk_type, token_count, page_bboxes,
                   has_figure, figure_caption, entity_mentions, file_format,
                   ts_rank_cd(fts_vector, to_tsquery('english', regexp_replace(plainto_tsquery('english', %s)::text, ' & ', ' | ', 'g')), 1) AS score
            FROM chunks
            {where}
            ORDER BY score DESC
            LIMIT %s
        """
        with self._cur() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()

        logger.debug("fts_search: query=%r returned %d chunks", query[:60], len(rows))
        return [_row_to_chunk({k: v for k, v in dict(row).items() if k != "score"}) for row in rows]

    def get_all_chunks(self) -> list[DocumentChunk]:
        """
        Retrieve every chunk in the database (all documents, all chunk types).

        Embeddings are excluded — only text and metadata are needed.
        """
        with self._cur() as cur:
            cur.execute(
                """
                SELECT chunk_id, document_id, document_name, text,
                       page_numbers, doc_page_numbers, section_title,
                       chunk_type, token_count, page_bboxes,
                       has_figure, figure_caption, entity_mentions, file_format
                FROM chunks
                """
            )
            rows = cur.fetchall()
        chunks = [_row_to_chunk(dict(row)) for row in rows]
        logger.debug("get_all_chunks: returned %d chunks", len(chunks))
        return chunks

    def get_chunks_by_ids(self, chunk_ids: list[str]) -> list[DocumentChunk]:
        """
        Retrieve specific chunks by their IDs.

        Used by the retriever to fetch full DocumentChunk objects by ID for
        post-retrieval processing (e.g. reranking, deduplication).
        """
        if not chunk_ids:
            return []
        with self._cur() as cur:
            cur.execute(
                """
                SELECT chunk_id, document_id, document_name, text,
                       page_numbers, doc_page_numbers, section_title,
                       chunk_type, token_count, page_bboxes,
                       has_figure, figure_caption, entity_mentions, file_format
                FROM chunks
                WHERE chunk_id = ANY(%s)
                """,
                (chunk_ids,),
            )
            rows = cur.fetchall()

        # Return in the same order as chunk_ids (input order matters for RRF)
        row_map = {row["chunk_id"]: row for row in rows}
        return [
            _row_to_chunk(dict(row_map[cid]))
            for cid in chunk_ids
            if cid in row_map
        ]

    def get_chunks_by_page(self, document_id: str, page_number: int) -> list[DocumentChunk]:
        """
        Return all chunks that cover a specific PDF page number.

        Uses PostgreSQL's ANY operator to match against the page_numbers array column.
        Results are ordered by first page then chunk_id to preserve reading order.

        Args:
            document_id:  The document to search within.
            page_number:  The PDF page number (1-based).

        Returns:
            Chunks whose page_numbers array contains the requested page, in reading order.
        """
        with self._cur() as cur:
            cur.execute(
                """
                SELECT chunk_id, document_id, document_name, text,
                       page_numbers, doc_page_numbers, section_title,
                       chunk_type, token_count, page_bboxes,
                       has_figure, figure_caption, entity_mentions, file_format
                FROM chunks
                WHERE document_id = %s AND %s = ANY(page_numbers)
                ORDER BY page_numbers[1] ASC, chunk_id ASC
                """,
                (document_id, page_number),
            )
            rows = cur.fetchall()
        return [_row_to_chunk(dict(row)) for row in rows]

    def get_chunks_by_doc_page(self, document_id: str, doc_page: str) -> list[DocumentChunk]:
        """
        Return all chunks whose printed document page number matches doc_page.

        This looks up by the page number printed in the document footer (e.g. "43",
        "A-1"), which is what lawyers cite and what in-document cross-references
        like "see page 43" refer to. Distinct from the PDF page index.

        Args:
            document_id:  The document to search within.
            doc_page:     The printed page number string (e.g. "43", "A-1").

        Returns:
            Chunks whose doc_page_numbers array contains doc_page, in reading order.
        """
        with self._cur() as cur:
            cur.execute(
                """
                SELECT chunk_id, document_id, document_name, text,
                       page_numbers, doc_page_numbers, section_title,
                       chunk_type, token_count, page_bboxes,
                       has_figure, figure_caption, entity_mentions, file_format
                FROM chunks
                WHERE document_id = %s AND %s = ANY(doc_page_numbers)
                ORDER BY page_numbers[1] ASC, chunk_id ASC
                """,
                (document_id, doc_page),
            )
            rows = cur.fetchall()
        return [_row_to_chunk(dict(row)) for row in rows]

    def get_chunks_for_document(
        self, document_id: str, limit: int = 3
    ) -> list[DocumentChunk]:
        """
        Return the first `limit` chunks for a document, ordered by page number.

        Returns all chunk types (including figure_description) so callers can
        apply their own filtering. Used by the summary generation backfill script.
        """
        with self._cur() as cur:
            cur.execute(
                """
                SELECT chunk_id, document_id, document_name, text,
                       page_numbers, doc_page_numbers, section_title,
                       chunk_type, token_count, page_bboxes,
                       has_figure, figure_caption, entity_mentions, file_format
                FROM chunks
                WHERE document_id = %s
                ORDER BY page_numbers[1] ASC NULLS LAST
                LIMIT %s
                """,
                (document_id, limit),
            )
            rows = cur.fetchall()
        return [_row_to_chunk(dict(row)) for row in rows]

    def list_documents(self) -> list[DocumentRecord]:
        """
        Return a summary record for every indexed document.

        Reads directly from the documents table so the query service always
        reflects documents written by the Celery ingestion worker after startup
        (no in-memory cache that could be stale across processes).

        Bundle membership (which bundles a document belongs to) is available
        via list_bundles() / get_bundle() — not on DocumentRecord directly,
        since a document can now belong to multiple bundles.
        """
        with self._cur() as cur:
            cur.execute(
                """
                SELECT document_id, filename, document_name, description, page_count,
                       chunk_count,
                       has_toc, table_count, avg_chars_per_chunk,
                       section_title_coverage, vision_chunk_count,
                       figure_extraction_error_count, entity_count,
                       quality_notes, citation_metadata
                FROM documents
                ORDER BY document_id
                """
            )
            rows = cur.fetchall()
        return [
            DocumentRecord(
                document_id=row["document_id"],
                filename=row["filename"],
                document_name=row["document_name"],
                description=row["description"],
                page_count=row["page_count"],
                chunk_count=row["chunk_count"],
                has_toc=row["has_toc"],
                table_count=row["table_count"],
                avg_chars_per_chunk=row["avg_chars_per_chunk"],
                section_title_coverage=row["section_title_coverage"],
                vision_chunk_count=row["vision_chunk_count"],
                figure_extraction_error_count=row["figure_extraction_error_count"],
                entity_count=row["entity_count"],
                quality_notes=row["quality_notes"] or {},
                citation_metadata=CitationMetadata(**row["citation_metadata"]) if row.get("citation_metadata") else None,
            )
            for row in rows
        ]

    def list_bundles(
        self,
        include_superseded: bool = False,
        include_drafts: bool = False,
    ) -> list[BundleRecord]:
        """
        Return bundles, each hydrated with their member documents.

        Args:
            include_superseded: When False (default), only active bundles are
                returned (superseded_at IS NULL). The bundle picker and new-
                conversation flow should always use the default so users are
                naturally routed to the latest version. Pass True to show the
                archived view in the ingestion UI.
            include_drafts: When True, draft bundles (is_draft = true) are
                included. Should only be True in the ingestion UI — the query
                app must never expose drafts to lawyers.
        """
        conditions = []
        if not include_superseded:
            conditions.append("superseded_at IS NULL")
        if not include_drafts:
            conditions.append("is_draft = false")
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        with self._cur() as cur:
            cur.execute(f"SELECT bundle_id FROM bundles {where} ORDER BY bundle_id")
            bundle_ids = [row["bundle_id"] for row in cur.fetchall()]
        return [self._build_bundle_record(bid) for bid in bundle_ids]

    def get_bundle(self, bundle_id: str) -> BundleRecord | None:
        """Return a single bundle by ID, or None if not found."""
        with self._cur() as cur:
            cur.execute(
                "SELECT bundle_id FROM bundles WHERE bundle_id = %s", (bundle_id,)
            )
            if cur.fetchone() is None:
                return None
        return self._build_bundle_record(bundle_id)

    def get_bundle_document_ids(self, bundle_id: str) -> list[str]:
        """
        Return all document IDs that belong to a bundle.

        Used by the retriever to translate a bundle_id into a list of document IDs
        for filtering both the vector search and FTS.
        """
        with self._cur() as cur:
            cur.execute(
                "SELECT document_id FROM bundle_documents WHERE bundle_id = %s",
                (bundle_id,),
            )
            return [row["document_id"] for row in cur.fetchall()]

    def get_bundle_master_document_id(self, bundle_id: str) -> str | None:
        """
        Return the document_id of the master document for a bundle, or None.

        The master document is the authoritative source of abbreviations for
        the whole bundle. There is exactly one master per bundle.
        """
        with self._cur() as cur:
            cur.execute(
                """
                SELECT document_id FROM bundle_documents
                WHERE bundle_id = %s AND bundle_role = 'master'
                """,
                (bundle_id,),
            )
            row = cur.fetchone()
        return row["document_id"] if row else None

    def get_document_bundle_id(self, document_id: str) -> str | None:
        """
        Return one bundle_id the document belongs to, or None if standalone.

        When a document belongs to multiple bundles (partial re-ingest), returns
        the most recently created bundle. Used by the query service to inherit
        abbreviations from the bundle master when a single-document query is made.
        """
        with self._cur() as cur:
            cur.execute(
                """
                SELECT bd.bundle_id
                FROM bundle_documents bd
                JOIN bundles b ON b.bundle_id = bd.bundle_id
                WHERE bd.document_id = %s
                  AND b.superseded_at IS NULL
                ORDER BY b.created_at DESC
                LIMIT 1
                """,
                (document_id,),
            )
            row = cur.fetchone()
        if row is None:
            return None
        return row["bundle_id"]

    def get_bundle_membership_for_documents(
        self, document_ids: list[str]
    ) -> dict[str, tuple[str, str, str | None]]:
        """
        Return bundle membership info for a batch of documents in one query.

        Returns a dict keyed by document_id. Each value is a tuple of
        (bundle_id, bundle_role, role) drawn from the most recently created
        non-superseded bundle the document belongs to.

        Documents that belong to no active bundle are omitted from the result.

        Args:
            document_ids: List of document IDs to look up.
        """
        if not document_ids:
            return {}
        with self._cur() as cur:
            cur.execute(
                """
                SELECT DISTINCT ON (bd.document_id)
                    bd.document_id,
                    bd.bundle_id,
                    bd.bundle_role,
                    bd.role
                FROM bundle_documents bd
                JOIN bundles b ON b.bundle_id = bd.bundle_id
                WHERE bd.document_id = ANY(%s)
                  AND b.superseded_at IS NULL
                ORDER BY bd.document_id, b.created_at DESC
                """,
                (document_ids,),
            )
            return {
                row["document_id"]: (row["bundle_id"], row["bundle_role"], row["role"])
                for row in cur.fetchall()
            }

    def get_document_all_bundle_ids(self, document_id: str) -> list[str]:
        """
        Return all bundle_ids a document belongs to.

        Used by delete_bundle to detect whether a document is shared across
        multiple bundles (in which case it should not be deleted, only its
        membership in the target bundle).
        """
        with self._cur() as cur:
            cur.execute(
                "SELECT bundle_id FROM bundle_documents WHERE document_id = %s",
                (document_id,),
            )
            return [row["bundle_id"] for row in cur.fetchall()]

    def supersede_bundle(self, old_bundle_id: str, new_bundle_id: str) -> None:
        """
        Mark old_bundle_id as superseded by new_bundle_id and increment the
        new bundle's version to old.version + 1.

        Both bundles must exist. Idempotent: if old_bundle_id is already
        superseded by new_bundle_id, this is a no-op.

        Raises:
            ValueError: old_bundle_id == new_bundle_id.
            ValueError: old_bundle_id already superseded by a different bundle.
            KeyError:   either bundle does not exist.
        """
        if old_bundle_id == new_bundle_id:
            raise ValueError("A bundle cannot supersede itself.")

        with self._cur() as cur:
            cur.execute(
                "SELECT bundle_id, version, superseded_at, superseded_by FROM bundles WHERE bundle_id = %s",
                (old_bundle_id,),
            )
            old_row = cur.fetchone()
            if old_row is None:
                raise KeyError(f"Bundle {old_bundle_id!r} not found.")

            cur.execute(
                "SELECT bundle_id, version FROM bundles WHERE bundle_id = %s",
                (new_bundle_id,),
            )
            new_row = cur.fetchone()
            if new_row is None:
                raise KeyError(f"Bundle {new_bundle_id!r} not found.")

        # Idempotency: already superseded by the same target — nothing to do.
        if old_row["superseded_at"] is not None:
            if old_row["superseded_by"] == new_bundle_id:
                return
            raise ValueError(
                f"Bundle {old_bundle_id!r} is already superseded by {old_row['superseded_by']!r}, "
                f"not {new_bundle_id!r}."
            )

        new_version = old_row["version"] + 1
        with self._cur() as cur:
            cur.execute(
                """
                UPDATE bundles
                   SET superseded_at = now(),
                       superseded_by = %s
                 WHERE bundle_id = %s
                """,
                (new_bundle_id, old_bundle_id),
            )
            cur.execute(
                "UPDATE bundles SET version = %s WHERE bundle_id = %s",
                (new_version, new_bundle_id),
            )
        self._db.commit()
        logger.info(
            "Bundle %s superseded by %s (new version %d)",
            old_bundle_id, new_bundle_id, new_version,
        )

    def promote_bundle(self, draft_bundle_id: str) -> BundleRecord:
        """
        Promote a draft bundle to live status.

        - Clears is_draft on the draft bundle.
        - If predecessor_bundle_id is set, calls supersede_bundle() so the
          predecessor is archived and the new bundle's version is incremented.

        Raises:
            KeyError:   draft bundle not found.
            ValueError: bundle is not a draft.
        """
        with self._cur() as cur:
            cur.execute(
                "SELECT is_draft, predecessor_bundle_id FROM bundles WHERE bundle_id = %s",
                (draft_bundle_id,),
            )
            row = cur.fetchone()
            if row is None:
                raise KeyError(f"Bundle {draft_bundle_id!r} not found.")
            if not row["is_draft"]:
                raise ValueError(f"Bundle {draft_bundle_id!r} is not a draft.")
            predecessor_id = row["predecessor_bundle_id"]

            cur.execute(
                "UPDATE bundles SET is_draft = false WHERE bundle_id = %s",
                (draft_bundle_id,),
            )
        self._db.commit()

        if predecessor_id:
            self.supersede_bundle(predecessor_id, draft_bundle_id)

        logger.info("Promoted draft bundle %s (predecessor=%s)", draft_bundle_id, predecessor_id)
        return self._build_bundle_record(draft_bundle_id)

    def list_expired_bundles(self, cutoff: datetime) -> list[str]:
        """
        Return bundle_ids of superseded bundles whose retention period has elapsed.

        Used by the nightly cleanup job to find bundles ready for deletion.

        Args:
            cutoff: Delete bundles superseded before this UTC datetime.
        """
        with self._cur() as cur:
            cur.execute(
                """
                SELECT bundle_id FROM bundles
                WHERE superseded_at IS NOT NULL
                  AND superseded_at < %s
                """,
                (cutoff,),
            )
            return [row["bundle_id"] for row in cur.fetchall()]

    @staticmethod
    def _clean_section_title(raw: str) -> str:
        """
        Normalize a section title for display.

        - Replace Unicode replacement characters (U+FFFD) with § — PDF parsers
          sometimes corrupt the § glyph when the font encoding is non-standard.
        - Collapse runs of whitespace (catches mid-word spaces like "a nd").
        - Truncate to 120 characters so a single long title doesn't blow up the UI.
        """
        title = raw.replace("\uFFFD", "§")
        title = " ".join(title.split())
        if len(title) > 120:
            title = title[:117] + "…"
        return title

    def get_document_sections(self, document_id: str) -> list[dict]:
        """
        Return the section outline for a document.

        When a structured TOC was stored at ingestion time (or backfilled via
        extract_toc.py), return those entries directly — they include level info
        for hierarchical display. Each entry has:
            section_title, start_page, end_page, start_doc_page, end_doc_page, level

        Falls back to reconstructing sections from chunk metadata when no stored
        TOC is available (has_toc=False or legacy documents). Fallback entries
        have level=None.

        Used by the agent's get_document_sections tool and the TOC viewer in
        both frontends.
        """
        stored_toc = self.get_document_toc(document_id)
        if stored_toc:
            return self._sections_from_stored_toc(stored_toc, document_id)
        return self._sections_from_chunks(document_id)

    def _sections_from_stored_toc(
        self, toc: list[dict], document_id: str
    ) -> list[dict]:
        """
        Build the section list from a stored TOC (with level info).

        end_page for each section is the page before the next section starts,
        or the document's page_count for the last section.
        doc_page info is not available from the stored TOC, so it's null.
        """
        # Get page_count to compute end_page for the last entry
        with self._cur() as cur:
            cur.execute(
                "SELECT page_count FROM documents WHERE document_id = %s",
                (document_id,),
            )
            row = cur.fetchone()
        page_count = row["page_count"] if row else 0

        sorted_toc = sorted(toc, key=lambda e: e["page"])
        result = []
        for i, entry in enumerate(sorted_toc):
            title = self._clean_section_title(entry["title"])
            start = entry["page"]
            end = sorted_toc[i + 1]["page"] - 1 if i + 1 < len(sorted_toc) else page_count
            result.append({
                "section_title": title,
                "start_page": start,
                "end_page": max(start, end),
                "start_doc_page": None,
                "end_doc_page": None,
                "level": entry.get("level", 1),
            })
        return result

    def _sections_from_chunks(self, document_id: str) -> list[dict]:
        """
        Reconstruct the section outline from chunk section_title metadata.

        Used as fallback when no stored TOC is available. Level is always None
        since chunk metadata doesn't carry hierarchy depth.
        """
        chunks = self.get_document_chunks(document_id)
        if not chunks:
            return []

        sections: dict[str, dict] = {}
        for chunk in chunks:
            raw_title = chunk.metadata.section_title or "Unnumbered / Preamble"
            title = self._clean_section_title(raw_title)
            page_nums = chunk.metadata.page_numbers
            doc_pages = chunk.metadata.doc_page_numbers or []

            if title not in sections:
                sections[title] = {
                    "section_title": title,
                    "start_page": min(page_nums) if page_nums else 0,
                    "end_page": max(page_nums) if page_nums else 0,
                    "start_doc_page": doc_pages[0] if doc_pages else None,
                    "end_doc_page": doc_pages[-1] if doc_pages else None,
                    "level": None,
                }
            else:
                sec = sections[title]
                if page_nums:
                    sec["start_page"] = min(sec["start_page"], min(page_nums))
                    sec["end_page"] = max(sec["end_page"], max(page_nums))
                if doc_pages:
                    if sec["start_doc_page"] is None or _doc_page_lt(doc_pages[0], sec["start_doc_page"]):
                        sec["start_doc_page"] = doc_pages[0]
                    if sec["end_doc_page"] is None or _doc_page_lt(sec["end_doc_page"], doc_pages[-1]):
                        sec["end_doc_page"] = doc_pages[-1]

        return sorted(sections.values(), key=lambda s: s["start_page"])

    def get_document_abbreviations(self, document_id: str) -> dict[str, str]:
        """
        Return the document-specific abbreviations stored at ingestion time.

        Used by the query pipeline to inject document-scoped abbreviation definitions
        into prompts alongside the global glossary.
        """
        with self._cur() as cur:
            cur.execute(
                "SELECT abbreviations FROM documents WHERE document_id = %s",
                (document_id,),
            )
            row = cur.fetchone()
        if row is None:
            return {}
        return row["abbreviations"] or {}

    def get_documents_abbreviations(self, document_ids: list[str]) -> dict[str, str]:
        """
        Merge abbreviations from multiple documents into a single dict.

        Used for bundle-scoped queries. Conflict handling: last definition wins;
        a warning is logged when the same abbreviation is defined differently.
        """
        merged: dict[str, str] = {}
        for doc_id in document_ids:
            doc_abbrevs = self.get_document_abbreviations(doc_id)
            for abbrev, definition in doc_abbrevs.items():
                if abbrev in merged and merged[abbrev] != definition:
                    logger.warning(
                        "Abbreviation conflict for %r in document %s: %r → %r (overriding)",
                        abbrev, doc_id, merged[abbrev], definition,
                    )
                merged[abbrev] = definition
        return merged

    def get_chunk_count(self, document_id: str) -> int:
        """Return the number of chunks stored for a specific document."""
        with self._cur() as cur:
            cur.execute(
                "SELECT COUNT(*) AS n FROM chunks WHERE document_id = %s",
                (document_id,),
            )
            row = cur.fetchone()
        return int(row["n"]) if row else 0

    # ── Delete Operations ──────────────────────────────────────────────────────

    def delete_document_chunks(self, document_id: str) -> int:
        """
        Delete all chunks for a document without touching the document row.

        Called at the start of ingest_document() so that a retry or re-ingest
        always starts from a clean slate — prevents orphaned chunks when the
        chunk_id generation logic changes between deployments.

        Returns the number of chunks deleted.
        """
        with self._cur() as cur:
            cur.execute(
                "DELETE FROM chunks WHERE document_id = %s",
                (document_id,),
            )
            deleted = cur.rowcount
        self._db.commit()
        if deleted:
            logger.info("Deleted %d stale chunks for document %s", deleted, document_id)
        return deleted

    def delete_document(self, document_id: str) -> None:
        """
        Remove all chunks and the documents row for a document.

        Called by IngestionService.delete_document(), which also removes
        the document from the BM25 index.
        """
        with self._cur() as cur:
            cur.execute("DELETE FROM chunks WHERE document_id = %s", (document_id,))
            cur.execute("DELETE FROM documents WHERE document_id = %s", (document_id,))
        self._db.commit()
        logger.info("Deleted document %s from vector store", document_id)

    # ── Entity Index ───────────────────────────────────────────────────────────

    def store_entity_index(self, index: DocumentEntityIndex) -> None:
        """
        Persist the entity index for a document in the documents table.

        Stored in the documents table (not a separate table) so entity indexes
        can be built or rebuilt independently — no re-embedding required.
        Subsequent calls overwrite the previous index for the same document.

        Raises:
            KeyError: If the document is not registered.
        """
        entity_data = {
            "document_id": index.document_id,
            "entities": [
                {
                    "name": e.name,
                    "entity_type": e.entity_type,
                    "mention_count": e.mention_count,
                    "pages": e.pages,
                }
                for e in index.entities
            ],
            "extracted_at": index.extracted_at,
        }
        with self._cur() as cur:
            cur.execute(
                """
                UPDATE documents SET entity_index = %s WHERE document_id = %s
                """,
                (psycopg2.extras.Json(entity_data), index.document_id),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Document {index.document_id!r} not registered")
        self._db.commit()
        logger.info(
            "Stored entity index for document %s (%d entries)",
            index.document_id, len(index.entities),
        )

    def get_entity_index(self, document_id: str) -> DocumentEntityIndex | None:
        """
        Return the entity index for a document, or None if not yet extracted.

        None means "never run"; a DocumentEntityIndex with an empty entities list
        means "ran, found nothing".
        """
        with self._cur() as cur:
            cur.execute(
                "SELECT entity_index FROM documents WHERE document_id = %s",
                (document_id,),
            )
            row = cur.fetchone()

        if row is None or row["entity_index"] is None:
            return None

        data = row["entity_index"]
        return DocumentEntityIndex(
            document_id=data["document_id"],
            entities=[
                EntityIndexEntry(
                    name=e["name"],
                    entity_type=e["entity_type"],
                    mention_count=e["mention_count"],
                    pages=e["pages"],
                )
                for e in data["entities"]
            ],
            extracted_at=data["extracted_at"],
        )

    def list_entities(
        self,
        document_id: str | None = None,
        bundle_id: str | None = None,
        entity_type: str | None = None,
    ) -> list[EntityIndexEntry]:
        """
        List entities across one document, one bundle, or all documents.

        Reads entity indexes from the documents table, merges across documents,
        and optionally filters by entity_type. Results are deduplicated by
        (entity_type, name) with mention counts and pages unioned across documents.

        Scoping (mutually exclusive, evaluated in order):
          - document_id: restrict to this document
          - bundle_id:   restrict to all documents in this bundle
          - (neither):   all registered documents
        """
        if document_id is not None:
            doc_ids = [document_id]
        elif bundle_id is not None:
            doc_ids = self.get_bundle_document_ids(bundle_id)
        else:
            with self._cur() as cur:
                cur.execute("SELECT document_id FROM documents")
                doc_ids = [row["document_id"] for row in cur.fetchall()]

        # (entity_type, name) → [mention_count, set[page_str]]
        groups: dict[tuple[str, str], list] = defaultdict(lambda: [0, set()])

        for did in doc_ids:
            index = self.get_entity_index(did)
            if index is None:
                continue
            for entry in index.entities:
                if entity_type is not None and entry.entity_type != entity_type:
                    continue
                key = (entry.entity_type, entry.name)
                groups[key][0] += entry.mention_count
                groups[key][1].update(entry.pages)

        entries = [
            EntityIndexEntry(
                name=name,
                entity_type=etype,
                mention_count=count,
                pages=sorted(page_set),
            )
            for (etype, name), (count, page_set) in groups.items()
        ]
        entries.sort(key=lambda e: (e.entity_type, -e.mention_count))
        return entries

    # ── Internal Helpers ───────────────────────────────────────────────────────

    def _build_bundle_record(self, bundle_id: str) -> BundleRecord:
        """
        Build a BundleRecord by joining bundles + bundle_documents + documents.
        """
        with self._cur() as cur:
            cur.execute(
                """
                SELECT title, created_at, program, version, superseded_at, superseded_by,
                       is_draft, predecessor_bundle_id
                FROM bundles WHERE bundle_id = %s
                """,
                (bundle_id,),
            )
            bundle_row = cur.fetchone()
            if bundle_row is None:
                raise KeyError(f"Bundle {bundle_id!r} not found")

            cur.execute(
                """
                SELECT bd.document_id, d.filename, bd.bundle_role, bd.role,
                       COALESCE(bd.description, d.description) AS description
                FROM bundle_documents bd
                JOIN documents d ON d.document_id = bd.document_id
                WHERE bd.bundle_id = %s
                """,
                (bundle_id,),
            )
            doc_rows = cur.fetchall()

        docs: list[BundleDocumentEntry] = []
        master_doc_id: str | None = None

        for row in doc_rows:
            if row["bundle_role"] == "master":
                master_doc_id = row["document_id"]
            docs.append(BundleDocumentEntry(
                document_id=row["document_id"],
                filename=row["filename"],
                bundle_role=row["bundle_role"],
                role=row["role"],
                description=row["description"],
            ))

        superseded_at = bundle_row["superseded_at"]
        return BundleRecord(
            bundle_id=bundle_id,
            title=bundle_row["title"],
            created_at=bundle_row["created_at"],
            master_document_id=master_doc_id,
            documents=docs,
            program=bundle_row["program"],
            version=bundle_row["version"],
            superseded_at=superseded_at.isoformat() if superseded_at else None,
            superseded_by=bundle_row["superseded_by"],
            is_draft=bundle_row["is_draft"],
            predecessor_bundle_id=bundle_row["predecessor_bundle_id"],
        )


