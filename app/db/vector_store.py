"""
ChromaDB vector store repository.

This module is the *only* place in the codebase that touches ChromaDB directly.
Services and API handlers go through this class — never call ChromaDB from anywhere else.

Design:
  - One ChromaDB collection ("sip_chunks") holds all chunks for all documents.
    Per-document filtering is done via ChromaDB's `where` clause on `document_id`.
  - A separate JSON file ("document_registry.json") stores one lightweight record
    per document for fast listing without scanning the chunk collection.
  - Metadata must be serialized to ChromaDB-compatible flat types (str/int/float/bool).
    Helpers _metadata_to_chroma() / _chroma_to_metadata() handle conversion.

Why a separate registry file instead of a second ChromaDB collection?
  ChromaDB is a vector database — it's designed for similarity search, not
  relational lookups. For the simple task of listing documents (no embeddings
  involved), a JSON file is faster, simpler, and requires no ChromaDB overhead.
"""

import json
import logging
import os
from pathlib import Path

import chromadb

from app.config import settings
from app.models.schemas import (
    ChunkMetadata,
    ChunkType,
    DocumentChunk,
    DocumentRecord,
    DocumentType,
    EmbeddedChunk,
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

def _metadata_to_chroma(metadata: ChunkMetadata) -> dict:
    """
    Serialize a ChunkMetadata object to a flat ChromaDB-compatible dict.

    All values must be str, int, float, or bool — no nested structures.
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
    }


def _chroma_to_metadata(chroma_meta: dict) -> ChunkMetadata:
    """
    Deserialize a ChromaDB metadata dict back to a ChunkMetadata object.

    Handles the reverse of every serialization step in _metadata_to_chroma().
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
        else:
            # Production: persist everything to disk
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
        logger.info(
            "ChromaVectorStore initialized (collection=%s, %d chunks, %d documents)",
            self.COLLECTION_NAME,
            self._collection.count(),
            len(self._registry),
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

    # ── Write Operations ───────────────────────────────────────────────────────

    def add_chunks(self, embedded_chunks: list[EmbeddedChunk]) -> None:
        """
        Store a batch of embedded chunks in ChromaDB.

        Each chunk is stored with:
          - its embedding vector (for similarity search)
          - its text (returned with search results so Claude gets the passage)
          - its serialized metadata (for filtering and citation reconstruction)

        Args:
            embedded_chunks: Output of the Embedder — chunks paired with their vectors.
        """
        if not embedded_chunks:
            return

        ids = [ec.chunk.metadata.chunk_id for ec in embedded_chunks]
        embeddings = [ec.embedding for ec in embedded_chunks]
        documents = [ec.chunk.text for ec in embedded_chunks]
        metadatas = [_metadata_to_chroma(ec.chunk.metadata) for ec in embedded_chunks]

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
        """
        self._registry[document_id] = {
            "document_id":   document_id,
            "filename":      filename,
            "document_name": document_name,
            "document_type": document_type,
            "page_count":    page_count,
            "chunk_count":   chunk_count,
            "abbreviations": abbreviations or {},
        }
        self._save_registry()
        logger.info(
            "Registered document %s (%s, %d pages, %d chunks, %d abbreviations)",
            document_id, filename, page_count, chunk_count,
            len(abbreviations or {}),
        )

    # ── Read Operations ────────────────────────────────────────────────────────

    def query(
        self,
        query_embedding: list[float],
        n_results: int = 10,
        document_id: str | None = None,
    ) -> list[DocumentChunk]:
        """
        Find the most semantically similar chunks for a query embedding.

        Used by the retriever (Phase 2) as the vector half of hybrid search.

        Args:
            query_embedding: Dense embedding vector for the user's query.
            n_results:       Maximum number of chunks to return.
            document_id:     If provided, restrict search to this document only.
                             If None, search across all documents.

        Returns:
            List of DocumentChunk objects sorted by cosine similarity (most similar first).
        """
        # Guard: ChromaDB raises if n_results > total chunks in the collection.
        # This is most likely to happen in tests or when a collection is nearly empty.
        total = self._collection.count()
        if total == 0:
            return []
        actual_n = min(n_results, total)

        where = {"document_id": document_id} if document_id else None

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

    def list_documents(self) -> list[DocumentRecord]:
        """
        Return a summary record for every indexed document.

        Reads from the in-memory registry (loaded from JSON at startup),
        so this is O(1) regardless of chunk count.

        Returns:
            One DocumentRecord per document, in insertion order.
        """
        return [
            DocumentRecord(
                document_id=rec["document_id"],
                filename=rec["filename"],
                document_type=DocumentType(rec["document_type"]),
                page_count=rec["page_count"],
                chunk_count=rec["chunk_count"],
            )
            for rec in self._registry.values()
        ]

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
