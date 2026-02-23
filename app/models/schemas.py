"""
Pydantic schemas for the SIP Document Analyzer.

These are pure data structures — no business logic here.
Used for:
  - Internal data passing between pipeline stages (parsing → chunking → embedding → storage)
  - API request/response contracts
  - Type safety throughout the codebase

Data flow:
  PDF file
    → PDFParser → list[ParsedBlock]
    → Chunker   → list[DocumentChunk]
    → Embedder  → list[EmbeddedChunk]
    → VectorStore (stored, not returned as a schema)
"""

from enum import Enum

from pydantic import BaseModel, Field


# ── Enums ─────────────────────────────────────────────────────────────────────

class DocumentType(str, Enum):
    """
    Classification of SIP-related document types.
    Used to tag uploaded documents and potentially adjust parsing or prompting behavior.
    """
    REGIONAL_HAZE_SIP = "regional_haze_sip"
    EPA_PROPOSAL = "epa_proposal"
    EPA_FINAL_RULE = "epa_final_rule"
    RTC = "rtc"                  # Response to Comments
    UNKNOWN = "unknown"


class ChunkType(str, Enum):
    """
    What kind of content a chunk contains.
    Tables and figure descriptions are handled differently from regular text
    during chunking (kept as complete units) and may need different prompting.
    """
    TEXT = "text"
    TABLE = "table"
    FIGURE_DESCRIPTION = "figure_description"  # Phase 4: vision-generated descriptions


# ── PDF Parsing Schemas ───────────────────────────────────────────────────────

class ParsedBlock(BaseModel):
    """
    A single content block extracted from a PDF page.

    PyMuPDF identifies content as a sequence of blocks — each block is either
    text or an image. This schema captures one such block along with the
    structural context we need for chunking and citation.
    """
    text: str
    page_number: int                        # 1-indexed PDF page (for PDF.js navigation)
    block_type: str                         # "text", "table", or "image"
    section_title: str | None = None        # Nearest preceding section header, if detected
    bbox: tuple[float, float, float, float] | None = None  # (x0, y0, x1, y1) bounding box

    # Printed page number as it appears in the document footer (e.g. "1", "23").
    # None for unnumbered pages (cover page, table of contents).
    # This is what the lawyer cites in briefs — distinct from page_number (PDF position).
    doc_page_number: str | None = None

    # Figure metadata — populated when block_type == "image"
    has_figure: bool = False
    figure_caption: str | None = None       # Text block immediately following the image


class ParsedDocument(BaseModel):
    """
    The full output of PDFParser for a single document.
    Passed to the Chunker as input.
    """
    document_id: str
    filename: str
    document_name: str                      # Human-readable name used in citations
    page_count: int
    document_type: DocumentType = DocumentType.UNKNOWN
    blocks: list[ParsedBlock]


# ── Chunking Schemas ──────────────────────────────────────────────────────────

class ChunkMetadata(BaseModel):
    """
    Metadata attached to every chunk stored in the vector database.

    This is what gets stored alongside the embedding in ChromaDB and returned
    with retrieval results. The citation system relies entirely on this metadata —
    every answer Claude gives must reference document_name + page_numbers.

    SIP documents are uploaded individually (main SIP + each appendix as separate
    files), so document_name drives the citation format: "Appendix C, Page 3"
    rather than a page number within a merged file.
    """
    document_id: str
    document_name: str                      # Human-readable name for citations, e.g. "Appendix C"
    chunk_id: str                           # Unique ID: "{document_id}_{index:04d}"
    page_numbers: list[int]                 # PDF page numbers spanned (for PDF.js navigation)
    # Printed document page numbers (e.g. ["1", "2"]) — what the lawyer cites.
    # None when all source blocks were from unnumbered pages (front matter).
    doc_page_numbers: list[str] | None = None
    section_title: str | None = None        # Section this chunk belongs to
    chunk_type: ChunkType = ChunkType.TEXT
    token_count: int = 0

    # Per-page bounding boxes for UI highlight/scroll-to support.
    # Keys are page numbers as strings (JSON requires string keys); values are
    # (x0, y0, x1, y1) in PDF points — the union of all block bboxes on that page
    # that contributed to this chunk. PDF.js uses this coordinate system directly,
    # so the frontend can highlight the exact passage without any conversion.
    # None when bbox data was unavailable (e.g. legacy ingestion without bbox tracking).
    page_bboxes: dict[str, tuple[float, float, float, float]] | None = None

    # Figure metadata — carried through from ParsedBlock when relevant
    has_figure: bool = False
    figure_caption: str | None = None


class DocumentChunk(BaseModel):
    """
    A single chunk ready for embedding and storage.
    Output of the Chunker, input to the Embedder and VectorStore.
    """
    text: str
    metadata: ChunkMetadata


# ── Embedding Schemas ─────────────────────────────────────────────────────────

class EmbeddedChunk(BaseModel):
    """
    A chunk paired with its dense embedding vector.
    Output of the Embedder, input to the VectorStore.
    """
    chunk: DocumentChunk
    embedding: list[float]


# ── API Schemas ───────────────────────────────────────────────────────────────

class DocumentUploadResponse(BaseModel):
    """Response returned after a successful document upload and ingestion."""
    document_id: str
    filename: str
    document_name: str                      # The name used in citations
    page_count: int
    chunk_count: int
    status: str = "ingested"


class DocumentRecord(BaseModel):
    """
    Summary record for a stored document.
    Returned by the document listing endpoint.
    """
    document_id: str
    filename: str
    document_type: DocumentType
    page_count: int
    chunk_count: int


class ErrorResponse(BaseModel):
    """Standard error response shape for API errors."""
    error: str
    detail: str | None = None


# ── Query Schemas ─────────────────────────────────────────────────────────────

class SourceChunk(BaseModel):
    """
    A retrieved chunk returned alongside the answer for citation verification.

    Lawyers need to verify every assertion Claude makes, so we return the full
    source passage and its precise location (page numbers, section title).
    """
    chunk_id: str
    document_id: str
    document_name: str
    page_numbers: list[int]
    doc_page_numbers: list[str] | None
    section_title: str | None
    text: str
    chunk_type: ChunkType


class QueryRequest(BaseModel):
    """Incoming query from the user."""
    query: str
    document_id: str | None = None      # None = search across all documents
    template_key: str | None = None     # Optional pre-built template name
    n_results: int = Field(default=10, ge=1, le=50)


class QueryResponse(BaseModel):
    """Full answer + source chunks returned to the client."""
    answer: str
    sources: list[SourceChunk]
    model: str
    query: str
    document_id: str | None
