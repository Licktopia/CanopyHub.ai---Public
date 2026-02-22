"""
Ingestion service — orchestrates the full document processing pipeline.

This is the service layer: it coordinates the repository layer (VectorStore,
BM25Index) with the processing modules (PDFParser, Chunker, Embedder) to
ingest a PDF from upload to searchable storage.

Pipeline:
  PDF file
    → PDFParser  → ParsedDocument (list of ParsedBlocks with metadata)
    → Chunker    → list[DocumentChunk] (section-aware, token-counted chunks)
    → Embedder   → list[EmbeddedChunk] (each chunk paired with its dense vector)
    → VectorStore.add_chunks()   (stores vectors + text + metadata in ChromaDB)
    → BM25Index.add_chunks()     (adds tokenized text to keyword index)
    → BM25Index.save()           (persists to disk so restarts don't lose the index)

Architecture note:
  The ingestion pipeline is CPU/GPU-bound (especially the embedding step which
  runs neural inference). FastAPI endpoints should call ingest_document() inside
  asyncio.to_thread() to avoid blocking the event loop.
"""

import logging
import uuid
from pathlib import Path

from app.db.bm25_index import BM25Index
from app.db.vector_store import ChromaVectorStore
from app.ingestion.chunker import Chunker
from app.ingestion.embedder import BaseEmbedder
from app.ingestion.pdf_parser import PDFParser
from app.models.schemas import DocumentRecord, DocumentType, DocumentUploadResponse

logger = logging.getLogger(__name__)


class IngestionService:
    """
    Orchestrates the full PDF-to-searchable-storage pipeline.

    This class has no business logic of its own — it sequences the four
    processing steps (parse, chunk, embed, store) and handles document-level
    lifecycle (delete, list).

    Injecting the stores and embedder via the constructor (dependency injection)
    rather than importing singletons makes this class easy to test: tests can
    pass mocked versions without touching the filesystem or loading GPU models.
    """

    def __init__(
        self,
        vector_store: ChromaVectorStore,
        bm25_index: BM25Index,
        embedder: BaseEmbedder,
    ) -> None:
        """
        Args:
            vector_store: ChromaDB repository for vector similarity search.
            bm25_index:   BM25 keyword index for exact-term search.
            embedder:     Embedding model (local GPU or Voyage API).
        """
        self._vector_store = vector_store
        self._bm25_index = bm25_index
        self._embedder = embedder
        self._parser = PDFParser()
        self._chunker = Chunker()

    def ingest_document(
        self,
        file_path: str | Path,
        document_name: str | None = None,
        document_type: DocumentType = DocumentType.UNKNOWN,
    ) -> DocumentUploadResponse:
        """
        Ingest a PDF document through the full pipeline and store it for retrieval.

        This is a synchronous, blocking operation — the embedding step performs
        GPU inference which may take several seconds for a large document.
        Callers from async contexts should use asyncio.to_thread().

        Args:
            file_path:     Path to the PDF file on disk.
            document_name: Human-readable citation name (e.g. "Hawaii SIP Appendix C").
                           Used in every citation: "Page 12 of Hawaii SIP Appendix C".
                           Defaults to the filename stem if not provided.
            document_type: Classification of the document for metadata tagging.

        Returns:
            DocumentUploadResponse with the assigned document_id, page count,
            chunk count, and ingestion status.

        Raises:
            FileNotFoundError: If file_path does not exist.
            ValueError:        If the PDF cannot be parsed (e.g. encrypted PDF).
        """
        file_path = Path(file_path)
        if not file_path.exists():
            raise FileNotFoundError(f"PDF file not found: {file_path}")

        document_id = str(uuid.uuid4())
        filename = file_path.name

        if document_name is None:
            document_name = file_path.stem

        logger.info(
            "Starting ingestion: %s (id=%s, type=%s)",
            filename, document_id, document_type.value,
        )

        # ── Step 1: Parse ──────────────────────────────────────────────────────
        # PDFParser extracts text, tables, and images block by block, preserving
        # page numbers, section headers (from TOC), and bounding boxes.
        logger.info("[1/4] Parsing PDF: %s", filename)
        parsed_doc = self._parser.parse(
            pdf_path=file_path,
            document_id=document_id,
            document_name=document_name,
            document_type=document_type,
        )
        logger.info(
            "[1/4] Parsed %d blocks from %d pages",
            len(parsed_doc.blocks), parsed_doc.page_count,
        )

        # ── Step 2: Chunk ──────────────────────────────────────────────────────
        # Chunker groups blocks into chunks of ~500-800 tokens, respecting section
        # boundaries and keeping tables as single units. Each chunk carries full
        # citation metadata (page numbers, section title, bounding boxes).
        logger.info("[2/4] Chunking document")
        chunks = self._chunker.chunk(parsed_doc)
        logger.info("[2/4] Created %d chunks", len(chunks))

        # ── Step 3: Embed ──────────────────────────────────────────────────────
        # Embedder runs neural inference to produce a dense 1024-dim vector for
        # each chunk. These vectors capture semantic meaning so similarity search
        # can find relevant passages even when query terms don't match exactly.
        logger.info("[3/4] Embedding %d chunks", len(chunks))
        embedded_chunks = self._embedder.embed_chunks(chunks)

        # ── Step 4: Store ──────────────────────────────────────────────────────
        # Store in both retrieval systems:
        #   - ChromaDB: enables fast approximate nearest-neighbor vector search
        #   - BM25: enables exact keyword matching for regulatory terms of art
        logger.info("[4/4] Storing in vector DB and BM25 index")

        self._vector_store.add_chunks(embedded_chunks)
        self._vector_store.register_document(
            document_id=document_id,
            filename=filename,
            document_name=document_name,
            document_type=document_type.value,
            page_count=parsed_doc.page_count,
            chunk_count=len(chunks),
        )

        self._bm25_index.add_chunks(chunks)
        self._bm25_index.save()

        logger.info(
            "Ingestion complete: %s — %d pages, %d chunks stored",
            filename, parsed_doc.page_count, len(chunks),
        )

        return DocumentUploadResponse(
            document_id=document_id,
            filename=filename,
            document_name=document_name,
            page_count=parsed_doc.page_count,
            chunk_count=len(chunks),
            status="ingested",
        )

    def delete_document(self, document_id: str) -> None:
        """
        Remove a document from all retrieval stores.

        Deletes chunks from both ChromaDB (vector store) and the BM25 index,
        and removes the document's entry from the document registry.

        Args:
            document_id: The UUID of the document to remove.
        """
        logger.info("Deleting document %s from all stores", document_id)
        self._vector_store.delete_document(document_id)
        self._bm25_index.delete_document(document_id)
        self._bm25_index.save()

    def list_documents(self) -> list[DocumentRecord]:
        """
        Return a summary record for every indexed document.

        Delegates to the vector store's document registry (a fast JSON lookup,
        not a ChromaDB scan).

        Returns:
            One DocumentRecord per document, in insertion order.
        """
        return self._vector_store.list_documents()
