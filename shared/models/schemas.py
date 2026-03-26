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

from datetime import date
from enum import Enum
from typing import Literal, Union

from pydantic import BaseModel, Field


# ── Enums / Literals ──────────────────────────────────────────────────────────

#: Structural position of a document within a bundle.
#: - master:     The SIP itself. Exactly one per bundle. Holds the TOC and
#:               the only abbreviation glossary that applies to the whole bundle.
#: - appendix:   Separate appendix PDFs (listed in master's TOC).
#: - supporting: EPA proposals, RTCs, technical memos — not in TOC.
BundleRole = Literal["master", "appendix", "supporting"]


class ProgramType(str, Enum):
    """
    The regulatory program a document bundle addresses.

    Controls which domain vocabulary (glossary, keyterms, entity taxonomy,
    prompt context) is loaded for queries and ingestion on this bundle.
    """
    REGIONAL_HAZE = "regional_haze"
    NAAQS = "naaqs"


class QualityTier(str, Enum):
    """
    User-selected quality/cost tier for agent queries.

    Controls how thorough (and expensive) the agent's research loop is:
      - deep:       Exhaustive research — more turns, full context, Sonnet synthesis.
      - analytical: Thorough research with condensed context — Sonnet synthesis.
      - focused:    Brief multi-turn research — Haiku synthesis. Good follow-up support.
      - quick:      Fast lookups — single retrieval + Haiku synthesis.
    """
    DEEP = "deep"
    ANALYTICAL = "analytical"
    FOCUSED = "focused"
    QUICK = "quick"



class IngestionJobStatus(str, Enum):
    """Lifecycle states for a background ingestion job."""
    QUEUED              = "queued"
    PARSING             = "parsing"
    CHUNKING            = "chunking"
    EXTRACTING_FIGURES   = "extracting_figures"
    EXTRACTING_TABLES    = "extracting_tables"
    EXTRACTING_ENTITIES  = "extracting_entities"
    EMBEDDING            = "embedding"
    STORING             = "storing"
    COMPLETE            = "complete"
    ERROR               = "error"


class CitationType(str, Enum):
    """
    Document type for Bluebook legal citation formatting.

    Determines which citation template is used when the lawyer copies a citation
    from a source card. Only SIP-related document types are supported.
    """
    FEDERAL_REGISTER = "federal_register"
    CFR = "cfr"
    STATE_SIP = "state_sip"
    REPORT = "report"
    UNKNOWN = "unknown"


# ── Citation Models ──────────────────────────────────────────────────────────

class FederalRegisterCitation(BaseModel):
    """
    Citation fields for a Federal Register notice.

    Bluebook format: {volume} Fed. Reg. {start_page}, {pinpoint} ({date})
    Example: 88 Fed. Reg. 36,654, 36,658 (June 5, 2023)
    """
    volume: int
    start_page: int
    end_page: int | None = None
    date: date
    title: str
    # Offset to convert PDF page → FR page: fr_page = start_page + (pdf_page - anchor_page).
    # anchor_page is the PDF page that corresponds to start_page (detected by Haiku).
    fr_page_offset: int | None = None


class CFRCitation(BaseModel):
    """
    Citation fields for a Code of Federal Regulations section.

    Bluebook format: {title_number} C.F.R. § {part}.{section} ({year})
    Example: 40 C.F.R. § 51.308(d)(2) (2023)
    """
    title_number: int
    part: str
    section: str | None = None
    year: int


class StateSIPCitation(BaseModel):
    """
    Citation fields for a State Implementation Plan.

    Bluebook format: {agency}, {title} ({date})
    Example: Haw. Dep't of Health, Hawaii Regional Haze SIP (Jan. 2023)
    """
    state: str
    agency: str
    title: str
    date: date
    fr_approval_cite: str | None = None


class ReportCitation(BaseModel):
    """
    Citation fields for a technical report or agency guidance document.

    Bluebook format: {author}, {title} ({date})
    Example: U.S. EPA, Technical Support Document for Regional Haze (2022)
    """
    author: str
    title: str
    date: date
    url: str | None = None


class CitationMetadata(BaseModel):
    """
    Extracted citation metadata for a document, stored as JSONB on the documents table.

    Populated at ingestion time by CitationExtractor (Haiku-based classification),
    then optionally reviewed and corrected by a lawyer via the ingestion UI.
    Used by the query frontend to format on-demand Bluebook citations.
    """
    citation_type: CitationType
    federal_register: FederalRegisterCitation | None = None
    cfr: CFRCitation | None = None
    state_sip: StateSIPCitation | None = None
    report: ReportCitation | None = None
    verified: bool = False
    """True after a lawyer has reviewed and confirmed the extracted metadata."""
    page_offset: int | None = None
    """Generic offset to derive printed page from PDF page: printed = pdf_page - page_offset.
    Computed from the first parsed block that has a numeric doc_page_number.
    None when no printed page numbers were detected anywhere in the document.
    For FR docs, fr_page_offset on FederalRegisterCitation is more precise."""


class ChunkType(str, Enum):
    """
    What kind of content a chunk contains.
    Tables and figure descriptions are handled differently from regular text
    during chunking (kept as complete units) and may need different prompting.
    """
    TEXT = "text"
    TABLE = "table"
    FIGURE_DESCRIPTION = "figure_description"   # Phase 4: vision-generated figure descriptions
    TABLE_DESCRIPTION  = "table_description"    # Phase 4: vision-generated descriptions for complex tables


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

    # Set to True for table blocks whose structure pdfplumber cannot represent as clean
    # markdown — merged/spanned cells (None values in pdfplumber output), row-spanning
    # labels, or excessively wide tables. These are excluded from the Chunker and instead
    # handled by the vision pipeline in FigureExtractor.extract_complex_tables().
    is_complex_table: bool = False


class ParsedDocument(BaseModel):
    """
    The full output of PDFParser for a single document.
    Passed to the Chunker as input.
    """
    document_id: str
    filename: str
    document_name: str                      # Human-readable name used in citations
    page_count: int
    blocks: list[ParsedBlock]
    abbreviations: dict[str, str] = Field(default_factory=dict)
    # Document-specific abbreviations extracted from the front-matter
    # abbreviation/acronym section. Stored in document registry for
    # injection into query prompts. Empty dict if no section found.
    # ── Quality signal fields (populated by the parser) ───────────────────────
    has_toc: bool = False       # fitz TOC was non-empty → section-aware chunking active
    table_count: int = 0        # number of table blocks found in the PDF
    # Full TOC extracted at parse time — list of {level, title, page} dicts.
    # level=1 is top-level, level=2 subsection, etc. page is 1-based PDF page.
    # Empty list when no TOC was found (has_toc=False).
    toc: list[dict] = Field(default_factory=list)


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

    # Entity mentions extracted at ingestion time (see EntityExtractor).
    # Keys are entity_type ids from entity_taxonomy.yaml (e.g. "facilities").
    # Values are the extracted entity names found in this chunk's text.
    # None when entity extraction was not run during ingestion.
    # Serialised as a JSON string in ChromaDB metadata.
    entity_mentions: dict[str, list[str]] | None = None

    # Source file format — 'pdf' for PDF documents, 'excel' for spreadsheets.
    # Propagated to SourceChunk so the frontend can render the correct viewer.
    file_format: str = "pdf"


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


class QualitySignalDismissal(BaseModel):
    """A user's acknowledgement that a specific quality signal is expected / OK."""
    dismissed: bool
    note: str = ""


class QualityNotesUpdate(BaseModel):
    """
    Request body for PATCH /api/documents/{id}/quality.

    Merges the provided signals into the existing quality_notes jsonb — only
    the keys present in this payload are touched; others are left unchanged.
    """
    signals: dict[str, QualitySignalDismissal]


class DocumentRecord(BaseModel):
    """
    Summary record for a stored document.
    Returned by the document listing endpoint.

    Bundle membership fields (bundle_id, bundle_role, role, description) have
    been moved to BundleDocumentEntry — a document can now belong to multiple
    bundles simultaneously (e.g., an unchanged document shared between v1 and
    v2 of a bundle). Query bundle membership via BundleRecord.documents.
    """
    document_id: str
    filename: str
    document_name: str
    description: str | None = None
    page_count: int
    chunk_count: int
    # ── Ingestion quality signal columns ─────────────────────────────────────
    # All optional (None = not yet computed, e.g. document ingested before
    # this feature was added).
    has_toc: bool | None = None
    table_count: int | None = None
    avg_chars_per_chunk: int | None = None
    section_title_coverage: float | None = None
    vision_chunk_count: int | None = None
    figure_extraction_error_count: int | None = None
    entity_count: int | None = None
    # Per-signal dismissals — empty dict means no warnings dismissed yet.
    quality_notes: dict[str, QualitySignalDismissal] = {}
    # Bluebook citation metadata extracted at ingestion (None = not yet extracted).
    citation_metadata: CitationMetadata | None = None


class ErrorResponse(BaseModel):
    """Standard error response shape for API errors."""
    error: str
    detail: str | None = None


class UploadAcceptedResponse(BaseModel):
    """
    202 response returned immediately when a PDF is uploaded.

    Ingestion runs in the background — poll GET /api/documents/jobs/{job_id}
    to track progress and learn when the document is ready for querying.
    """
    job_id: str
    document_id: str
    filename: str


class IngestionJobResponse(BaseModel):
    """
    Current state of a background ingestion job.

    Returned by GET /api/documents/jobs/{job_id}.
    Poll this endpoint every 2–5 seconds while status is not 'complete' or 'error'.

    progress / total are 0 when unknown (e.g. before the first page is parsed).
    When both are non-zero a percentage bar can be displayed.
    """
    job_id: str
    document_id: str
    filename: str
    status: IngestionJobStatus
    stage_label: str
    progress: int = 0       # current step (page number or batch number)
    total: int = 0          # total steps (page count or batch count)
    elapsed_seconds: float = 0.0
    error: str | None = None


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
    # 'pdf' for PDF documents, 'excel' for spreadsheets.
    # Tells the frontend which viewer to open when the citation is clicked.
    file_format: str = "pdf"
    # Per-page bounding boxes for UI overlay support on tables/figures.
    # Keys are page numbers as strings; values are (x0, y0, x1, y1) in PDF points.
    # None when bbox data is unavailable (e.g. legacy ingestion).
    page_bboxes: dict[str, tuple[float, float, float, float]] | None = None
    # Verbatim quote extracted from the LLM's <citations> block — the 1–3
    # sentences from this chunk that directly support the cited claim.
    quoted_text: str | None = None
    # Bluebook citation metadata for the parent document (None = not yet extracted).
    # Included so the frontend can format on-demand Bluebook citations without
    # a separate API call. Populated from the documents table at query time.
    citation_metadata: CitationMetadata | None = None


class QueryRequest(BaseModel):
    """Incoming query from the user."""
    query: str
    document_id: str | None = None      # None = search across all documents
    bundle_id: str | None = None        # Scope query to a bundle (mutually exclusive with document_id)
    n_results: int = Field(default=10, ge=1, le=50)


class UsageInfo(BaseModel):
    """Token usage and cost for a query request. Always emitted after each agent response."""
    cost_usd: float
    prompt_tokens: int
    completion_tokens: int
    cache_read_tokens: int
    cache_write_1h_tokens: int
    cache_write_5m_tokens: int
    model: str | None = None


class QueryResponse(BaseModel):
    """Full answer + source chunks returned to the client."""
    answer: str
    sources: list[SourceChunk]
    model: str
    query: str
    document_id: str | None
    bundle_id: str | None = None
    usage: UsageInfo | None = None


# ── Agent Schemas ─────────────────────────────────────────────────────────────

class ContinuationContext(BaseModel):
    """
    Context for resuming an interrupted agent research loop.

    Passed from the frontend when the user clicks "Continue Researching" after
    hitting max_turns. Contains the prior run's accumulated state so the agent
    loop can resume exactly where it left off.

    Two modes:
      - Full-state (agent_messages present): restores the exact LLM conversation
        and resumes the loop. No preamble, no reconstruction.
      - Synthesize-only (synthesize_only=True on AgentRequest): uses
        prior_source_chunk_ids to re-fetch chunks and go straight to synthesis.
    """
    prior_source_chunk_ids: list[str] = []  # chunk_ids for synthesize_only path
    queries_run: list[str] = []             # Query strings already executed
    turns_used_prior: int = 0               # Cumulative turns across continuations
    agent_messages: list[dict] | None = None       # Full LLM messages array for seamless resume
    all_sources_json: list[dict] | None = None     # SourceChunk.model_dump() list
    trace_id: str | None = None             # Langfuse trace ID for unified tracing across rounds


class AgentRequest(BaseModel):
    """Incoming request for the agentic query pipeline."""
    query: str
    document_id: str | None = None      # None = search across all documents
    bundle_id: str | None = None        # Scope query to a bundle
    # Explicit list of document IDs — used when the user selects a subset of
    # bundle documents in the UI (the "documents" scope type). Mutually exclusive
    # with bundle_id when set; document_id still takes priority for single-doc
    # tool-call overrides.
    document_ids: list[str] | None = None
    # Document IDs that the user explicitly @-mentioned in the query text.
    # Used to inject a targeted retrieval hint into the agent scope context,
    # short-circuiting any ambiguity in natural-language document references.
    mentioned_document_ids: list[str] | None = None
    max_turns: int | None = None        # Overrides tier default when set
    conversation_history: list[dict] | None = None  # [{role, content}] from prior turns
    quality_tier: QualityTier = QualityTier.FOCUSED
    continuation_context: ContinuationContext | None = None  # Resume from prior forced synthesis
    synthesize_only: bool = False  # Skip research, go straight to synthesis from continuation sources


class AgentToolCall(BaseModel):
    """
    A single tool call made by the agent during its reasoning loop.
    Returned in AgentResponse.tool_calls for the UI to display the
    reasoning trace ("Thinking" section in MessageBubble).
    """
    tool_name: str
    tool_input: dict
    result_summary: str         # Brief human-readable description for the UI


class AgentResponse(BaseModel):
    """Full answer + source chunks + tool-call trace returned by the agent endpoint."""
    answer: str
    sources: list[SourceChunk]  # Only the excerpts cited in the answer
    tool_calls: list[AgentToolCall]
    model: str
    query: str
    document_id: str | None
    bundle_id: str | None = None
    turns_used: int
    usage: UsageInfo | None = None
    suggested_followups: list[str] | None = None
    continuation_context: ContinuationContext | None = None  # Set when forced synthesis has remaining gaps
    can_continue: bool = False  # True when continuation is available


# ── Bundle Schemas ────────────────────────────────────────────────────────────

class BundleDocumentEntry(BaseModel):
    """
    One document's membership record within a bundle.
    Embedded in BundleRecord.documents for the listing endpoint.
    """
    document_id: str
    filename: str
    bundle_role: BundleRole
    # Free-text label, e.g. "Appendix A — Emissions Inventory", "EPA Proposal"
    role: str | None = None
    # Longer description injected into the system prompt so Claude knows what
    # role this document plays in the filing (only for supporting documents).
    description: str | None = None


class BundleRecord(BaseModel):
    """
    A named bundle grouping one or more related documents.
    Returned by the bundle listing and creation endpoints.
    """
    bundle_id: str
    title: str
    created_at: str                         # ISO-8601 timestamp string
    master_document_id: str | None = None   # The document with bundle_role == "master"
    documents: list[BundleDocumentEntry] = Field(default_factory=list)
    program: ProgramType                    # Regulatory program this bundle addresses
    version: int = 1
    """Monotonically increasing version number within this logical filing. Starts at 1."""
    superseded_at: str | None = None
    """ISO 8601 UTC. Set when this bundle has been replaced by a newer version. None = active."""
    superseded_by: str | None = None
    """bundle_id of the successor bundle. None if not yet superseded or successor was deleted."""
    is_draft: bool = False
    """True while the bundle is being prepared. Draft bundles are hidden from the query app."""
    predecessor_bundle_id: str | None = None
    """bundle_id this draft will supersede when promoted. None for non-draft bundles."""


class CreateBundleRequest(BaseModel):
    """Request body for POST /api/bundles."""
    title: str
    program: ProgramType
    is_draft: bool = False
    predecessor_bundle_id: str | None = None


class AssignDocumentRequest(BaseModel):
    """
    Request body for PUT /api/documents/{document_id}/bundle.

    Assigns (or reassigns) a document to a bundle with a specified structural role.
    """
    bundle_id: str
    bundle_role: BundleRole
    # Free-text label for this document's place in the bundle.
    role: str | None = None
    # Longer description for supporting documents (injected into system prompt).
    description: str | None = None


class UpdateDocumentRequest(BaseModel):
    """Request body for PATCH /api/documents/{document_id}."""
    document_name: str | None = None
    description: str | None = None


class UpdateBundleRequest(BaseModel):
    """Request body for PATCH /api/bundles/{bundle_id}."""
    title: str | None = None
    program: ProgramType | None = None


class SupersedeBundleRequest(BaseModel):
    """Request body for POST /api/bundles/{bundle_id}/supersede."""
    superseded_by: str
    """bundle_id of the new bundle that replaces this one."""


# ── Feedback Schemas ───────────────────────────────────────────────────────────

class FeedbackRequest(BaseModel):
    """
    Lawyer feedback on a single query response.

    Submitted from the query frontend after the response completes.
    Stored in the feedback table for iterative improvement of prompts,
    retrieval configuration, and chunking — not model fine-tuning.
    """
    query: str
    response: str
    rating: str                         # "up" | "down"
    document_id: str | None = None
    bundle_id: str | None = None
    flagged_answer: str | None = None   # Text the lawyer selected as the actual answer
    model: str | None = None            # Model that generated the response


# ── Entity Extraction Schemas ─────────────────────────────────────────────────

class EntityMention(BaseModel):
    """
    A single named entity extracted from one chunk.

    Produced by EntityExtractor for each entity found in a chunk's text.
    Aggregated across all chunks to build the DocumentEntityIndex.
    """
    name: str
    """The entity name exactly as extracted from the text."""

    entity_type: str
    """Matches an id from entity_taxonomy.yaml (e.g. 'facilities', 'class_i_areas')."""

    normalized_name: str | None = None
    """Canonical name from the taxonomy's known_values list, if a match was found.
    None for open-ended types (facilities, locations) or unrecognised values."""


class ChunkEntityMentions(BaseModel):
    """
    All entities extracted from a single chunk.

    Intermediate output of EntityExtractor — one per chunk, collected and
    then aggregated into a DocumentEntityIndex.
    """
    chunk_id: str
    document_id: str
    page_numbers: list[int]
    doc_page_numbers: list[str] | None = None
    mentions: list[EntityMention]


class EntityIndexEntry(BaseModel):
    """
    An aggregated entity record across an entire document (or merged bundle).

    One entry per unique (entity_type, display_name) pair. The display_name is
    the normalized_name when available, otherwise the raw extracted name.
    """
    name: str
    """Display name — normalized_name if available, otherwise raw extracted name."""

    entity_type: str
    mention_count: int
    """Total number of chunks in which this entity was found."""

    pages: list[str]
    """Sorted unique doc_page_numbers where this entity appears.
    Falls back to PDF page numbers (as strings) when doc_page_numbers are unavailable."""


class DocumentEntityIndex(BaseModel):
    """
    The complete entity index for one document.

    Built at ingestion time by EntityExtractor and stored in the document registry
    alongside chunk metadata. Queried directly by the list_entities agent tool —
    no vector search required.
    """
    document_id: str
    entities: list[EntityIndexEntry]
    extracted_at: str
    """ISO 8601 timestamp. Detect stale indexes when a document is re-ingested."""


# ── Conversation schemas ───────────────────────────────────────────────────────

class ConversationMessageCreate(BaseModel):
    """
    Payload to append a completed Q&A turn to a conversation.

    Sent by the frontend after streaming completes and citations are parsed.
    The turn_index is assigned by the service layer (current message_count),
    not by the client, to avoid races.
    """
    query: str
    answer: str
    sources: list[dict] | None = None
    """Serialised SourceChunk list (filtered to cited excerpts only) — stored as JSONB."""
    all_sources: list[dict] | None = None
    """Serialised full retrieval set (all_sources) — needed to resolve [Excerpt N] numbers on reload."""
    tool_steps: list[dict] | None = None
    """Serialised agent tool call log — stored as JSONB."""
    usage: dict | None = None
    """Serialised UsageInfo — stored as JSONB."""
    quality_tier: str | None = None
    model: str | None = None
    is_agent_mode: bool = True
    warning: str | None = None


class ConversationMessage(BaseModel):
    """
    A single Q&A turn as returned by the API.

    created_at is the UTC timestamp of when the turn was saved; the frontend
    formats it in local time (relative for today, absolute for older turns).
    """
    message_id: str
    conversation_id: str
    turn_index: int
    query: str
    answer: str | None = None
    sources: list[dict] | None = None
    all_sources: list[dict] | None = None
    tool_steps: list[dict] | None = None
    usage: dict | None = None
    quality_tier: str | None = None
    model: str | None = None
    is_agent_mode: bool = True
    warning: str | None = None
    created_at: str
    """ISO 8601 UTC timestamp."""


class ConversationMessageUpdate(BaseModel):
    """
    Payload to update an existing Q&A turn (e.g. after a continuation round
    appends new research to the same logical turn).

    All fields are optional — only provided fields are overwritten.
    """
    answer: str | None = None
    sources: list[dict] | None = None
    all_sources: list[dict] | None = None
    tool_steps: list[dict] | None = None
    usage: dict | None = None
    quality_tier: str | None = None
    model: str | None = None
    warning: str | None = None


class ConversationCreate(BaseModel):
    """
    Payload to create a new conversation.

    The conversation is created in the DB when the user sends their first
    message — not when they click "New conversation". The title is set to
    the first 60 chars of the first query as a placeholder, then replaced
    by a Haiku-generated title after the first turn completes.
    """
    title: str
    bundle_id: str | None = None
    program: str | None = None
    document_ids: list[str] | None = None
    """Specific document subset in scope when the conversation was started.
    None = bundle-level scope. One element = single-doc. Multiple = subset."""
    parent_bundle_id: str | None = None
    """Parent bundle for document-scoped conversations. Used only for metadata
    (superseded-bundle banner, bundle title); not used for retrieval scope.
    Set only when all document_ids belong to the same bundle."""


class ConversationSummary(BaseModel):
    """
    Lightweight conversation record for the sidebar list.

    Returned by GET /api/conversations (list endpoint). Does not include
    the full message list — load that via GET /api/conversations/{id}.
    """
    conversation_id: str
    title: str
    message_count: int
    last_message_at: str | None = None
    """ISO 8601 UTC. None if no messages have been saved yet."""
    bundle_id: str | None = None
    bundle_title: str | None = None
    """Resolved bundle title, joined at query time. None if bundle was deleted."""
    program: str | None = None
    summary: str | None = None
    summary_generated_at: str | None = None
    """ISO 8601 UTC. Used by the frontend to detect stale summaries."""
    created_at: str
    bundle_superseded_at: str | None = None
    """ISO 8601 UTC. Set when the referenced bundle has been superseded. None if active."""
    bundle_expires_at: str | None = None
    """ISO 8601 UTC. Computed as superseded_at + BUNDLE_RETENTION_DAYS. None if active."""


class ConversationDetail(BaseModel):
    """
    Full conversation record including all message turns.

    Returned by GET /api/conversations/{id}. Used when loading a conversation
    into the message thread on switch or page load.
    """
    conversation_id: str
    title: str
    message_count: int
    bundle_id: str | None = None
    bundle_title: str | None = None
    program: str | None = None
    summary: str | None = None
    summary_generated_at: str | None = None
    created_at: str
    updated_at: str
    bundle_superseded_at: str | None = None
    """ISO 8601 UTC. Set when the referenced bundle has been superseded. None if active."""
    bundle_expires_at: str | None = None
    """ISO 8601 UTC. Computed as superseded_at + BUNDLE_RETENTION_DAYS. None if active."""
    last_message_at: str | None = None
    document_ids: list[str] | None = None
    """Specific document subset active when the conversation was started.
    None = bundle-level scope. Restored by the frontend on conversation load."""
    messages: list[ConversationMessage]


class ConversationListResponse(BaseModel):
    """
    Paginated list of conversations for the sidebar.

    `limit` is always included so the frontend knows the per-user cap
    and can show the limit-reached flow when total >= limit.
    """
    conversations: list[ConversationSummary]
    total: int
    limit: int = 25


class ConversationTitleUpdate(BaseModel):
    """Payload for PATCH /api/conversations/{id} — rename only."""
    title: str


class ConversationSummaryUpdate(BaseModel):
    """Payload for PATCH /api/conversations/{id}/summary — manual edit."""
    summary: str


class ConversationScopeUpdate(BaseModel):
    """
    Payload for PATCH /api/conversations/{id}/scope.

    Updates the active document subset stored on the conversation so the DB
    always reflects the latest scope state (rule 3 of the scope-tracking
    contract: document_ids are kept current throughout the conversation).

    document_ids=None resets to full-bundle scope (all documents).
    """
    document_ids: list[str] | None = None


class ConversationSummaryResponse(BaseModel):
    """Response from POST /api/conversations/{id}/summary."""
    summary: str
    summary_generated_at: str
    """ISO 8601 UTC timestamp of when the summary was generated."""


class ConversationImport(BaseModel):
    """
    Payload for POST /api/conversations/import.

    Accepts the JSON format produced by export_json() (ConversationDetail.model_dump()).
    A fresh UUID is assigned server-side — the original conversation_id is ignored.
    bundle_id is stored as-is; the frontend warns if the bundle no longer exists.
    Counts against the user's per-account conversation limit.
    """
    title: str
    bundle_id: str | None = None
    program: str | None = None
    summary: str | None = None
    messages: list[dict]
    """Each dict should contain at minimum 'query' and 'answer' keys."""
