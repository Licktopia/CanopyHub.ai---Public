"""
ChromaDB vector store repository.

This module is the *only* place in the codebase that touches ChromaDB directly.
Services and API handlers go through this class — never call ChromaDB from anywhere else.

Design:
  - One ChromaDB collection ("sip_chunks") holds all chunks for all documents.
    Per-document filtering is done via ChromaDB's `where` clause on `document_id`.
  - A separate JSON file ("document_registry.json") stores one lightweight record
    per document for fast listing without scanning the chunk collection.
  - A second JSON file ("bundle_registry.json") stores bundle-level metadata
    (bundle_id, title, created_at). Document membership is tracked in the document
    registry via bundle_id / bundle_role fields.
  - Metadata must be serialized to ChromaDB-compatible flat types (str/int/float/bool).
    Helpers _metadata_to_chroma() / _chroma_to_metadata() handle conversion.

Why a separate registry file instead of a second ChromaDB collection?
  ChromaDB is a vector database — it's designed for similarity search, not
  relational lookups. For the simple task of listing documents (no embeddings
  involved), a JSON file is faster, simpler, and requires no ChromaDB overhead.

Bundle design:
  - bundle_id is stored in every chunk's ChromaDB metadata (empty string when
    the document is not in a bundle). This allows in-place updates when a document
    is assigned or removed from a bundle without re-embedding.
  - Bundle-scoped queries filter ChromaDB and BM25 by doc_id list (retrieved from
    the document registry), not by bundle_id directly — keeps BM25 consistent.
"""

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

import chromadb

from shared.config import settings
from shared.models.schemas import (
    BundleDocumentEntry,
    BundleRecord,
    BundleRole,
    ChunkMetadata,
    ChunkType,
    DocumentChunk,
    DocumentEntityIndex,
    DocumentRecord,
    DocumentType,
    EmbeddedChunk,
    EntityIndexEntry,
)

logger = logging.getLogger(__name__)


# ── Metadata Serialization Helpers ────────────────────────────────────────────
#
# ChromaDB metadata values must be scalar: str, int, float, or bool.
# Lists, dicts, tuples, and None are not accepted. We convert:
#   list[int]  → "|"-delimited string  (e.g. "1|2|3")
#   list[str]  → "|"-delimited string  (e.g. "1|23")
#   dict       → JSON string
#   None       → empty string ""  (we use "" as the "not set" sentinel)
#   ChunkType  → str (it's already a StrEnum)

def _metadata_to_chroma(metadata: ChunkMetadata, bundle_id: str = "") -> dict:
    """
    Serialize a ChunkMetadata object to a flat ChromaDB-compatible dict.

    All values must be str, int, float, or bool — no nested structures.

    Args:
        metadata:  The chunk metadata to serialize.
        bundle_id: The bundle this document belongs to ("" when unassigned).
                   Stored so bundle-scoped queries can filter at the DB level
                   and so assign/remove operations can update in-place.
    """
    return {
        "document_id":    metadata.document_id,
        "document_name":  metadata.document_name,
        "chunk_id":       metadata.chunk_id,
        # page_numbers: list[int] → "|"-joined string; empty list becomes ""
        "page_numbers":   "|".join(str(p) for p in metadata.page_numbers),
        # doc_page_numbers: list[str] | None → "|"-joined string, "" when None
        "doc_page_numbers": (
            "|".join(metadata.doc_page_numbers)
            if metadata.doc_page_numbers is not None
            else ""
        ),
        # section_title: str | None → "" when None
        "section_title":  metadata.section_title or "",
        # chunk_type: ChunkType (StrEnum) → its string value
        "chunk_type":     metadata.chunk_type.value,
        "token_count":    metadata.token_count,
        # page_bboxes: dict[str, tuple] | None → JSON string, "" when None
        "page_bboxes":    json.dumps(metadata.page_bboxes) if metadata.page_bboxes else "",
        "has_figure":     metadata.has_figure,
        # figure_caption: str | None → "" when None
        "figure_caption": metadata.figure_caption or "",
        # entity_mentions: dict[str, list[str]] | None → JSON string, "" when None
        # None means "extraction not run"; {} means "ran, found nothing".
        "entity_mentions": (
            json.dumps(metadata.entity_mentions)
            if metadata.entity_mentions is not None
            else ""
        ),
        # bundle_id: "" when unassigned, bundle UUID when part of a bundle.
        # Stored here so assign/remove can update it in-place without re-embedding.
        "bundle_id":      bundle_id,
    }


def _chroma_to_metadata(chroma_meta: dict) -> ChunkMetadata:
    """
    Deserialize a ChromaDB metadata dict back to a ChunkMetadata object.

    Handles the reverse of every serialization step in _metadata_to_chroma().
    The bundle_id field is intentionally not included in ChunkMetadata — it lives
    only in ChromaDB for filtering and is tracked at the document registry level.
    """
    # page_numbers: "|"-joined string → list[int]
    page_numbers_raw = chroma_meta.get("page_numbers", "")
    page_numbers = [int(p) for p in page_numbers_raw.split("|") if p] if page_numbers_raw else []

    # doc_page_numbers: "|"-joined string → list[str] | None
    # "" means "was None" (front-matter pages without a printed page number)
    doc_page_numbers_raw = chroma_meta.get("doc_page_numbers", "")
    doc_page_numbers: list[str] | None = (
        doc_page_numbers_raw.split("|") if doc_page_numbers_raw else None
    )

    # page_bboxes: JSON string → dict[str, tuple[float,...]] | None
    page_bboxes_raw = chroma_meta.get("page_bboxes", "")
    page_bboxes: dict[str, tuple[float, float, float, float]] | None = None
    if page_bboxes_raw:
        raw_dict = json.loads(page_bboxes_raw)
        # json.loads produces lists, not tuples — convert values back to tuples
        page_bboxes = {k: tuple(v) for k, v in raw_dict.items()}  # type: ignore[assignment]

    # entity_mentions: JSON string → dict[str, list[str]] | None
    # "" means "extraction not run" (None); non-empty JSON may be "{}" (ran, found nothing).
    entity_mentions_raw = chroma_meta.get("entity_mentions", "")
    entity_mentions: dict[str, list[str]] | None = (
        json.loads(entity_mentions_raw) if entity_mentions_raw else None
    )

    return ChunkMetadata(
        document_id=chroma_meta["document_id"],
        document_name=chroma_meta["document_name"],
        chunk_id=chroma_meta["chunk_id"],
        page_numbers=page_numbers,
        doc_page_numbers=doc_page_numbers,
        # "" sentinel → None for optional string fields
        section_title=chroma_meta.get("section_title") or None,
        chunk_type=ChunkType(chroma_meta.get("chunk_type", ChunkType.TEXT.value)),
        token_count=int(chroma_meta.get("token_count", 0)),
        page_bboxes=page_bboxes,
        has_figure=bool(chroma_meta.get("has_figure", False)),
        figure_caption=chroma_meta.get("figure_caption") or None,
        entity_mentions=entity_mentions,
    )


# ── ChromaVectorStore ──────────────────────────────────────────────────────────

class ChromaVectorStore:
    """
    Repository layer for storing and retrieving document chunks via ChromaDB.

    The calling pattern throughout the project:
      1. IngestionService calls add_chunks() after embedding
      2. IngestionService calls register_document() to record document-level info
      3. Retriever (Phase 2) calls query() to find relevant chunks
      4. API endpoints call list_documents() / delete_document()

    All ChromaDB interaction is encapsulated here. No other module imports chromadb.
    """

    COLLECTION_NAME = "sip_chunks"
    REGISTRY_FILE = "document_registry.json"
    BUNDLE_REGISTRY_FILE = "bundle_registry.json"

    def __init__(
        self,
        persist_dir: str = settings.chroma_persist_dir,
        client: chromadb.ClientAPI | None = None,
        collection_name: str | None = None,
    ) -> None:
        """
        Initialize the vector store.

        Args:
            persist_dir:     Directory for ChromaDB data and the document registry JSON.
                             Created automatically if it doesn't exist.
            client:          Optional pre-built ChromaDB client (used in tests to inject
                             an EphemeralClient so no filesystem I/O happens during tests).
                             When None (production), a PersistentClient is created.
            collection_name: Override the ChromaDB collection name. Tests pass a unique
                             name per fixture instance to ensure isolation when multiple
                             tests share the same EphemeralClient process.
        """
        self._persist_dir = Path(persist_dir)
        self._persist_dir.mkdir(parents=True, exist_ok=True)

        if client is not None:
            # Test mode: caller supplies an in-memory client
            self._client = client
            self._persist_registry = False  # don't write JSON during tests
        elif settings.chroma_host:
            # Docker / cloud: ChromaDB running as a standalone networked server.
            # CHROMA_HOST points to the container/host name; CHROMA_PORT defaults to 8001.
            self._client = chromadb.HttpClient(
                host=settings.chroma_host,
                port=settings.chroma_port,
            )
            self._persist_registry = True
        else:
            # Local dev (no Docker): file-based persistence, no separate process needed.
            self._client = chromadb.PersistentClient(path=str(self._persist_dir))
            self._persist_registry = True

        _collection_name = collection_name or self.COLLECTION_NAME

        # Collection uses cosine distance, which is correct for L2-normalized embeddings.
        # Our LocalEmbedder sets normalize_embeddings=True, so dot product == cosine.
        self._collection = self._client.get_or_create_collection(
            name=_collection_name,
            metadata={"hnsw:space": "cosine"},
        )

        self._registry: dict[str, dict] = self._load_registry()
        self._bundle_registry: dict[str, dict] = self._load_bundle_registry()
        logger.info(
            "ChromaVectorStore initialized (collection=%s, %d chunks, %d documents, %d bundles)",
            self.COLLECTION_NAME,
            self._collection.count(),
            len(self._registry),
            len(self._bundle_registry),
        )

    # ── Registry (document-level metadata) ────────────────────────────────────

    def _registry_path(self) -> Path:
        return self._persist_dir / self.REGISTRY_FILE

    def _load_registry(self) -> dict[str, dict]:
        """Load the document registry from disk (returns empty dict if missing)."""
        path = self._registry_path()
        if path.exists():
            try:
                with open(path) as f:
                    return json.load(f)
            except (json.JSONDecodeError, OSError) as exc:
                logger.warning("Could not load document registry: %s", exc)
        return {}

    def _save_registry(self) -> None:
        """Persist the document registry to disk atomically."""
        if not self._persist_registry:
            return
        path = self._registry_path()
        tmp_path = path.with_suffix(".json.tmp")
        with open(tmp_path, "w") as f:
            json.dump(self._registry, f, indent=2)
        os.replace(tmp_path, path)

    # ── Bundle Registry ────────────────────────────────────────────────────────

    def _bundle_registry_path(self) -> Path:
        return self._persist_dir / self.BUNDLE_REGISTRY_FILE

    def _load_bundle_registry(self) -> dict[str, dict]:
        """Load the bundle registry from disk (returns empty dict if missing)."""
        path = self._bundle_registry_path()
        if path.exists():
            try:
                with open(path) as f:
                    return json.load(f)
            except (json.JSONDecodeError, OSError) as exc:
                logger.warning("Could not load bundle registry: %s", exc)
        return {}

    def _save_bundle_registry(self) -> None:
        """Persist the bundle registry to disk atomically."""
        if not self._persist_registry:
            return
        path = self._bundle_registry_path()
        tmp_path = path.with_suffix(".json.tmp")
        with open(tmp_path, "w") as f:
            json.dump(self._bundle_registry, f, indent=2)
        os.replace(tmp_path, path)

    def _build_bundle_record(self, bundle_id: str) -> BundleRecord:
        """
        Build a BundleRecord by joining the bundle registry with the document registry.

        Called internally whenever we need to return a hydrated BundleRecord.
        """
        bundle_data = self._bundle_registry[bundle_id]
        docs: list[BundleDocumentEntry] = []
        master_doc_id: str | None = None

        for rec in self._registry.values():
            if rec.get("bundle_id") == bundle_id:
                role = rec.get("bundle_role")
                if role == "master":
                    master_doc_id = rec["document_id"]
                docs.append(BundleDocumentEntry(
                    document_id=rec["document_id"],
                    filename=rec["filename"],
                    bundle_role=rec["bundle_role"],
                    role=rec.get("role"),
                    description=rec.get("description"),
                ))

        return BundleRecord(
            bundle_id=bundle_id,
            title=bundle_data["title"],
            created_at=bundle_data["created_at"],
            master_document_id=master_doc_id,
            documents=docs,
        )

    # ── Write Operations ───────────────────────────────────────────────────────

    def add_chunks(self, embedded_chunks: list[EmbeddedChunk], bundle_id: str = "") -> None:
        """
        Store a batch of embedded chunks in ChromaDB.

        Each chunk is stored with:
          - its embedding vector (for similarity search)
          - its text (returned with search results so Claude gets the passage)
          - its serialized metadata (for filtering and citation reconstruction)

        Args:
            embedded_chunks: Output of the Embedder — chunks paired with their vectors.
            bundle_id:       The bundle this document belongs to (injected into every
                             chunk's metadata). Pass "" for standalone documents; pass
                             the bundle UUID when ingesting directly into a bundle.
                             Can be updated later via assign_document_to_bundle().
        """
        if not embedded_chunks:
            return

        ids = [ec.chunk.metadata.chunk_id for ec in embedded_chunks]
        embeddings = [ec.embedding for ec in embedded_chunks]
        documents = [ec.chunk.text for ec in embedded_chunks]
        metadatas = [_metadata_to_chroma(ec.chunk.metadata, bundle_id) for ec in embedded_chunks]

        self._collection.add(
            ids=ids,
            embeddings=embeddings,
            documents=documents,
            metadatas=metadatas,
        )
        logger.debug("Stored %d chunks in ChromaDB", len(embedded_chunks))

    def register_document(
        self,
        document_id: str,
        filename: str,
        document_name: str,
        document_type: str,
        page_count: int,
        chunk_count: int,
        abbreviations: dict[str, str] | None = None,
        bundle_id: str | None = None,
        bundle_role: BundleRole | None = None,
        role: str | None = None,
        description: str | None = None,
    ) -> None:
        """
        Record document-level metadata in the registry for listing purposes.

        Called by IngestionService after add_chunks() completes.
        This is a separate step because the document record (page count, chunk count)
        is only known after the full ingestion pipeline has run.

        Args:
            document_id:   UUID assigned to this document.
            filename:      Original filename (e.g. "hawaii_sip.pdf").
            document_name: Human-readable citation name (e.g. "Hawaii SIP").
            document_type: DocumentType enum value string.
            page_count:    Total pages in the PDF.
            chunk_count:   Number of chunks stored for this document.
            abbreviations: Document-specific abbreviations extracted from
                           front-matter (e.g. {"HRS": "Hawaii Revised Statutes"}).
                           Stored for injection into query prompts. Defaults to {}.
            bundle_id:     Optional bundle this document belongs to.
            bundle_role:   Structural role within the bundle ("master"/"appendix"/"supporting").
            role:          Free-text label (e.g. "Appendix A — Emissions Inventory").
            description:   Longer description for supporting documents.
        """
        self._registry[document_id] = {
            "document_id":   document_id,
            "filename":      filename,
            "document_name": document_name,
            "document_type": document_type,
            "page_count":    page_count,
            "chunk_count":   chunk_count,
            "abbreviations": abbreviations or {},
            "bundle_id":     bundle_id,
            "bundle_role":   bundle_role,
            "role":          role,
            "description":   description,
        }
        self._save_registry()
        logger.info(
            "Registered document %s (%s, %d pages, %d chunks, %d abbreviations)",
            document_id, filename, page_count, chunk_count,
            len(abbreviations or {}),
        )

    # ── Bundle Write Operations ────────────────────────────────────────────────

    def create_bundle(self, bundle_id: str, title: str) -> BundleRecord:
        """
        Create a new empty bundle.

        Args:
            bundle_id: UUID for the new bundle (caller generates it).
            title:     Human-readable name for the bundle.

        Returns:
            The newly created BundleRecord (no documents yet).
        """
        now = datetime.now(timezone.utc).isoformat()
        self._bundle_registry[bundle_id] = {
            "bundle_id":  bundle_id,
            "title":      title,
            "created_at": now,
        }
        self._save_bundle_registry()
        logger.info("Created bundle %s (%r)", bundle_id, title)
        return BundleRecord(
            bundle_id=bundle_id,
            title=title,
            created_at=now,
            master_document_id=None,
            documents=[],
        )

    def delete_bundle(self, bundle_id: str) -> None:
        """
        Remove a bundle from the registry.

        This does NOT touch member documents — they remain in the document
        registry (and ChromaDB) with their bundle_id field still set.
        The caller (IngestionService) is responsible for either:
          - Removing documents from the bundle first (standalone path), or
          - Deleting the documents entirely (delete-all path).

        Args:
            bundle_id: The bundle to remove.
        """
        self._bundle_registry.pop(bundle_id, None)
        self._save_bundle_registry()
        logger.info("Deleted bundle %s from registry", bundle_id)

    def assign_document_to_bundle(
        self,
        document_id: str,
        bundle_id: str,
        bundle_role: BundleRole,
        role: str | None,
        description: str | None,
    ) -> None:
        """
        Assign a document to a bundle and update all its ChromaDB chunk metadata.

        Updates both the document registry (fast) and every chunk's ChromaDB metadata
        (slower, but no re-embedding needed — just a metadata field update).

        Enforces the one-master-per-bundle rule: raises ValueError if the bundle
        already has a different master document.

        Args:
            document_id:  The document to assign.
            bundle_id:    The target bundle.
            bundle_role:  Structural role ("master"/"appendix"/"supporting").
            role:         Free-text label for the document's place in the filing.
            description:  Longer description (for supporting docs, injected into prompts).

        Raises:
            KeyError:   If document_id is not registered.
            ValueError: If bundle_role is "master" and a different master already exists.
        """
        rec = self._registry.get(document_id)
        if rec is None:
            raise KeyError(f"Document {document_id!r} not registered")

        # Enforce one-master constraint
        if bundle_role == "master":
            existing_master = self.get_bundle_master_document_id(bundle_id)
            if existing_master is not None and existing_master != document_id:
                raise ValueError(
                    f"Bundle {bundle_id!r} already has a master document: {existing_master!r}. "
                    "Remove or reassign it before designating a new master."
                )

        # Update document registry
        rec["bundle_id"]   = bundle_id
        rec["bundle_role"] = bundle_role
        rec["role"]        = role
        rec["description"] = description
        self._save_registry()

        # Update all chunk metadata in ChromaDB.
        # Fetch existing metadata to preserve all other fields — ChromaDB's update()
        # replaces the entire metadata dict for each item, not just specified keys.
        results = self._collection.get(
            where={"document_id": document_id},
            include=["metadatas"],
        )
        chunk_ids = results["ids"]
        if chunk_ids:
            new_metadatas = [
                {**meta, "bundle_id": bundle_id}
                for meta in results["metadatas"]
            ]
            self._collection.update(ids=chunk_ids, metadatas=new_metadatas)
            logger.info(
                "Updated bundle_id=%r on %d chunks for document %s",
                bundle_id, len(chunk_ids), document_id,
            )

    def remove_document_from_bundle(self, document_id: str) -> None:
        """
        Remove a document from its bundle, making it standalone.

        Clears all bundle fields in the document registry and sets bundle_id
        to "" in every chunk's ChromaDB metadata (the "not in a bundle" sentinel).

        Args:
            document_id: The document to make standalone.

        Raises:
            KeyError: If document_id is not registered.
        """
        rec = self._registry.get(document_id)
        if rec is None:
            raise KeyError(f"Document {document_id!r} not registered")

        rec["bundle_id"]   = None
        rec["bundle_role"] = None
        rec["role"]        = None
        rec["description"] = None
        self._save_registry()

        # Update ChromaDB chunks — set bundle_id to "" (the unassigned sentinel)
        results = self._collection.get(
            where={"document_id": document_id},
            include=["metadatas"],
        )
        chunk_ids = results["ids"]
        if chunk_ids:
            new_metadatas = [
                {**meta, "bundle_id": ""}
                for meta in results["metadatas"]
            ]
            self._collection.update(ids=chunk_ids, metadatas=new_metadatas)
            logger.info(
                "Cleared bundle_id on %d chunks for document %s (now standalone)",
                len(chunk_ids), document_id,
            )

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

        Used by the retriever (Phase 2) as the vector half of hybrid search.

        Args:
            query_embedding: Dense embedding vector for the user's query.
            n_results:       Maximum number of chunks to return.
            document_id:     If provided, restrict search to this single document.
                             Mutually exclusive with document_ids.
            document_ids:    If provided, restrict search to this set of documents
                             (used for bundle-scoped queries). Mutually exclusive
                             with document_id.

        Returns:
            List of DocumentChunk objects sorted by cosine similarity (most similar first).
        """
        # Guard: ChromaDB raises if n_results > total chunks in the collection.
        # This is most likely to happen in tests or when a collection is nearly empty.
        total = self._collection.count()
        if total == 0:
            return []
        actual_n = min(n_results, total)

        if document_id is not None:
            where = {"document_id": document_id}
        elif document_ids is not None:
            if not document_ids:
                return []  # empty bundle → no results
            where = {"document_id": {"$in": document_ids}}
        else:
            where = None

        results = self._collection.query(
            query_embeddings=[query_embedding],
            n_results=actual_n,
            where=where,
            include=["documents", "metadatas"],
        )

        chunks: list[DocumentChunk] = []
        for text, meta in zip(results["documents"][0], results["metadatas"][0]):
            chunk_meta = _chroma_to_metadata(meta)
            chunks.append(DocumentChunk(text=text, metadata=chunk_meta))

        return chunks

    def get_document_chunks(self, document_id: str) -> list[DocumentChunk]:
        """
        Retrieve all chunks for a document (no similarity ranking).

        Used to reconstruct a document for evaluation or debugging.

        Args:
            document_id: The document to retrieve chunks for.

        Returns:
            All chunks for the document, in unspecified order.
        """
        results = self._collection.get(
            where={"document_id": document_id},
            include=["documents", "metadatas"],
        )

        chunks: list[DocumentChunk] = []
        for text, meta in zip(results["documents"], results["metadatas"]):
            chunk_meta = _chroma_to_metadata(meta)
            chunks.append(DocumentChunk(text=text, metadata=chunk_meta))

        return chunks

    def get_all_chunks(self) -> list[DocumentChunk]:
        """
        Retrieve every chunk in the collection (all documents, all chunk types).

        Used by BM25Index.rebuild_from_vector_store() to reconstruct the keyword
        index from ChromaDB at query-service startup. Embeddings are excluded —
        only text and metadata are needed for BM25 tokenisation.

        Returns:
            All DocumentChunks in the collection, in unspecified order.
            Returns an empty list if the collection is empty.
        """
        results = self._collection.get(include=["documents", "metadatas"])
        chunks: list[DocumentChunk] = []
        for text, meta in zip(results["documents"], results["metadatas"]):
            chunks.append(DocumentChunk(text=text, metadata=_chroma_to_metadata(meta)))
        logger.debug("get_all_chunks: returned %d chunks", len(chunks))
        return chunks

    def list_documents(self) -> list[DocumentRecord]:
        """
        Return a summary record for every indexed document.

        Re-reads the registry from disk on every call so the query service always
        reflects documents written by the Celery ingestion worker after startup.
        The file is small (one JSON object per document), so the I/O cost is negligible.

        In test mode (_persist_registry=False) the registry is in-memory only, so
        re-reading from disk would return an empty dict — skip the reload in that case.

        Returns:
            One DocumentRecord per document, in insertion order.
        """
        if self._persist_registry:
            self._registry = self._load_registry()
        records = []
        for rec in self._registry.values():
            bundle_role = rec.get("bundle_role")
            records.append(DocumentRecord(
                document_id=rec["document_id"],
                filename=rec["filename"],
                document_type=DocumentType(rec["document_type"]),
                page_count=rec["page_count"],
                chunk_count=rec["chunk_count"],
                bundle_id=rec.get("bundle_id"),
                bundle_role=bundle_role,
                role=rec.get("role"),
                description=rec.get("description"),
            ))
        return records

    def list_bundles(self) -> list[BundleRecord]:
        """
        Return all bundles, each hydrated with their member documents.

        Joins the bundle registry with the document registry so callers
        get a complete view without separate round-trips.

        Returns:
            One BundleRecord per bundle, in insertion order.
        """
        return [
            self._build_bundle_record(bundle_id)
            for bundle_id in self._bundle_registry
        ]

    def get_bundle(self, bundle_id: str) -> BundleRecord | None:
        """
        Return a single bundle by ID, or None if not found.

        Args:
            bundle_id: The bundle to look up.
        """
        if bundle_id not in self._bundle_registry:
            return None
        return self._build_bundle_record(bundle_id)

    def get_bundle_document_ids(self, bundle_id: str) -> list[str]:
        """
        Return all document IDs that belong to a bundle.

        Used by the retriever to translate a bundle_id into a list of document IDs
        for filtering both ChromaDB and BM25.

        Args:
            bundle_id: The bundle to look up.

        Returns:
            List of document_id strings. Empty if the bundle has no members.
        """
        return [
            rec["document_id"]
            for rec in self._registry.values()
            if rec.get("bundle_id") == bundle_id
        ]

    def get_bundle_master_document_id(self, bundle_id: str) -> str | None:
        """
        Return the document_id of the master document for a bundle.

        The master document is the authoritative source of abbreviations for
        the whole bundle. There is exactly one master per bundle (or None if
        no master has been designated yet).

        Args:
            bundle_id: The bundle to look up.

        Returns:
            document_id of the master, or None if no master is designated.
        """
        for rec in self._registry.values():
            if rec.get("bundle_id") == bundle_id and rec.get("bundle_role") == "master":
                return rec["document_id"]
        return None

    def get_document_bundle_id(self, document_id: str) -> str | None:
        """
        Return the bundle_id that a document belongs to, or None if standalone.

        Used by the query service when a single-document query needs to inherit
        abbreviations from the bundle's master document.

        Args:
            document_id: The document to look up.

        Returns:
            bundle_id string, or None if the document is not in a bundle.
        """
        rec = self._registry.get(document_id)
        if rec is None:
            return None
        return rec.get("bundle_id")

    def get_chunks_by_ids(self, chunk_ids: list[str]) -> list[DocumentChunk]:
        """
        Retrieve specific chunks by their IDs.

        Used by the retriever to hydrate BM25 results into full DocumentChunk
        objects. BM25 returns (chunk_id, score) tuples; this method fetches
        the text and metadata so both retrieval paths return the same type.

        Args:
            chunk_ids: List of chunk IDs to fetch.

        Returns:
            DocumentChunk objects in the same order as chunk_ids.
            IDs that don't exist in the collection are silently skipped.
        """
        if not chunk_ids:
            return []
        results = self._collection.get(
            ids=chunk_ids,
            include=["documents", "metadatas"],
        )
        chunks: list[DocumentChunk] = []
        for text, meta in zip(results["documents"], results["metadatas"]):
            chunks.append(DocumentChunk(text=text, metadata=_chroma_to_metadata(meta)))
        return chunks

    def get_document_sections(self, document_id: str) -> list[dict]:
        """
        Return the section outline for a document.

        Fetches all chunks for the document, deduplicates by section_title, and
        computes the PDF page range (min/max of page_numbers) and document page
        range (first/last of doc_page_numbers) per section. Chunks with no
        section_title are grouped under "Unnumbered / Preamble".

        Used by the AgentService's get_document_sections tool so Claude can
        understand document structure before running targeted sub-queries.

        Args:
            document_id: The document to retrieve sections for.

        Returns:
            List of section dicts sorted by start_page:
                {section_title, start_page, end_page, start_doc_page, end_doc_page}
            Empty list if the document has no indexed chunks.
        """
        chunks = self.get_document_chunks(document_id)
        if not chunks:
            return []

        sections: dict[str, dict] = {}
        for chunk in chunks:
            title = chunk.metadata.section_title or "Unnumbered / Preamble"
            page_nums = chunk.metadata.page_numbers
            doc_pages = chunk.metadata.doc_page_numbers or []

            if title not in sections:
                sections[title] = {
                    "section_title": title,
                    "start_page": min(page_nums) if page_nums else 0,
                    "end_page": max(page_nums) if page_nums else 0,
                    "start_doc_page": doc_pages[0] if doc_pages else None,
                    "end_doc_page": doc_pages[-1] if doc_pages else None,
                }
            else:
                sec = sections[title]
                if page_nums:
                    sec["start_page"] = min(sec["start_page"], min(page_nums))
                    sec["end_page"] = max(sec["end_page"], max(page_nums))
                if doc_pages:
                    # Update doc page range — keep the outermost printed pages seen
                    if sec["start_doc_page"] is None or doc_pages[0] < sec["start_doc_page"]:
                        sec["start_doc_page"] = doc_pages[0]
                    if sec["end_doc_page"] is None or doc_pages[-1] > sec["end_doc_page"]:
                        sec["end_doc_page"] = doc_pages[-1]

        return sorted(sections.values(), key=lambda s: s["start_page"])

    def get_document_abbreviations(self, document_id: str) -> dict[str, str]:
        """
        Return the document-specific abbreviations stored at ingestion time.

        Used by the query pipeline (Phase 2 Task 3+) to inject document-scoped
        abbreviation definitions into prompts alongside the global glossary.

        Args:
            document_id: The document to look up.

        Returns:
            Dict of abbreviation → definition, or an empty dict if the document
            is not registered or has no abbreviations.
        """
        rec = self._registry.get(document_id)
        if rec is None:
            return {}
        return rec.get("abbreviations", {})

    def get_documents_abbreviations(self, document_ids: list[str]) -> dict[str, str]:
        """
        Merge abbreviations from multiple documents into a single dict.

        Used by the query pipeline when a query spans more than one document —
        most commonly a bundle query (main SIP + appendices + EPA actions).
        Each document's abbreviations are fetched from the registry and merged.

        Conflict handling: if the same abbreviation is defined differently across
        documents, the last definition in document_ids wins and a warning is logged.
        This is intentional — the caller controls priority by ordering document_ids.

        Args:
            document_ids: Ordered list of document IDs to aggregate. Pass a
                          single-element list for single-document queries.

        Returns:
            Merged dict of abbreviation → definition. Empty if none of the
            documents have registered abbreviations.
        """
        merged: dict[str, str] = {}
        for doc_id in document_ids:
            doc_abbrevs = self.get_document_abbreviations(doc_id)
            for abbrev, definition in doc_abbrevs.items():
                if abbrev in merged and merged[abbrev] != definition:
                    logger.warning(
                        "Abbreviation conflict for %r in document %s: "
                        "%r → %r (overriding with new value)",
                        abbrev, doc_id, merged[abbrev], definition,
                    )
                merged[abbrev] = definition
        return merged

    def get_chunk_count(self, document_id: str) -> int:
        """
        Return the number of chunks stored for a specific document.

        Used by IngestionService to verify storage after ingestion.

        Args:
            document_id: The document to count chunks for.

        Returns:
            Number of chunks stored, or 0 if document not found.
        """
        results = self._collection.get(
            where={"document_id": document_id},
            include=[],
        )
        return len(results["ids"])

    # ── Delete Operations ──────────────────────────────────────────────────────

    def delete_document(self, document_id: str) -> None:
        """
        Remove all chunks and registry entry for a document.

        Called by IngestionService.delete_document(), which also removes
        the document from the BM25 index.

        Args:
            document_id: The document to remove.
        """
        self._collection.delete(where={"document_id": document_id})
        self._registry.pop(document_id, None)
        self._save_registry()
        logger.info("Deleted document %s from vector store", document_id)

    # ── Entity Index ───────────────────────────────────────────────────────────

    def store_entity_index(self, index: DocumentEntityIndex) -> None:
        """
        Persist the entity index for a document in the document registry JSON.

        Stored in the document registry (not ChromaDB) so that entity indexes
        can be built or rebuilt independently — no re-embedding required.
        Subsequent calls overwrite the previous index for the same document.

        Args:
            index: The entity index produced by EntityExtractor.

        Raises:
            KeyError: If the document is not registered.
        """
        rec = self._registry.get(index.document_id)
        if rec is None:
            raise KeyError(f"Document {index.document_id!r} not registered")

        rec["entity_index"] = {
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
        self._save_registry()
        logger.info(
            "Stored entity index for document %s (%d entries)",
            index.document_id, len(index.entities),
        )

    def get_entity_index(self, document_id: str) -> DocumentEntityIndex | None:
        """
        Return the entity index for a document, or None if not yet extracted.

        None is the correct return for documents ingested before entity extraction
        was enabled — callers use this to distinguish "never run" from "ran, found
        nothing" (which would be a DocumentEntityIndex with an empty entities list).

        Args:
            document_id: The document to look up.

        Returns:
            DocumentEntityIndex, or None if not registered / not yet extracted.
        """
        rec = self._registry.get(document_id)
        if rec is None or "entity_index" not in rec:
            return None

        data = rec["entity_index"]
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

        Reads entity indexes from the document registry, merges across documents,
        and optionally filters by entity_type. Results are deduplicated by
        (entity_type, name) with mention counts and pages unioned across documents.

        Scoping (mutually exclusive, evaluated in order):
          - document_id: restrict to this document
          - bundle_id:   restrict to all documents in this bundle
          - (neither):   all registered documents

        Args:
            document_id: If provided, restrict to this document.
            bundle_id:   If provided, restrict to documents in this bundle.
            entity_type: If provided, filter to this entity type only.

        Returns:
            EntityIndexEntry list sorted by entity_type asc, mention_count desc.
            Empty if no entity indexes have been extracted for the matching documents.
        """
        from collections import defaultdict

        if document_id is not None:
            doc_ids = [document_id]
        elif bundle_id is not None:
            doc_ids = self.get_bundle_document_ids(bundle_id)
        else:
            doc_ids = list(self._registry.keys())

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
