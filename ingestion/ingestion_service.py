"""
Ingestion service — orchestrates the full document processing pipeline.

This is the service layer: it coordinates the repository layer (VectorStore)
with the processing modules (PDFParser, ExcelParser, Chunker, FigureExtractor,
EntityExtractor, Embedder) to ingest a document from upload to searchable storage.

Supported file types:
  .pdf  — PDFParser (PyMuPDF + pdfplumber) → full pipeline including vision extraction
  .xlsx — ExcelParser (openpyxl, two-tier heuristic + Claude layout detection) →
          skips figure/table vision steps (no images in spreadsheets)

PDF pipeline:
  PDF file
    → PDFParser       → ParsedDocument (list of ParsedBlocks with metadata)
    → Chunker         → list[DocumentChunk] (section-aware, token-counted chunks;
                         complex table blocks excluded — handled by vision instead)
    → FigureExtractor → list[DocumentChunk] (vision-generated figure descriptions)
    → FigureExtractor → list[DocumentChunk] (vision-generated table descriptions
                         for complex tables with merged/spanned cells)
    → merge           → combined chunk list (text + simple tables + figures + table descriptions)
    → EntityExtractor → annotates each chunk with entity_mentions; produces DocumentEntityIndex
                         (skipped when entity_extractor=None or ENTITY_EXTRACTION_ENABLED=false)
    → Embedder        → list[EmbeddedChunk] (each chunk paired with its dense vector)
    → VectorStore.add_chunks()        (stores vectors + text + metadata in PostgreSQL)
    → VectorStore.register_document() (records document-level info in registry)
    → VectorStore.store_entity_index() (stores entity index in registry; skipped if not extracted)

Excel pipeline (steps 3 & 4 skipped):
  .xlsx file
    → ExcelParser     → ParsedDocument (one ParsedBlock per logical table section)
    → Chunker         → list[DocumentChunk]
    → EntityExtractor → (optional, same as PDF)
    → Embedder        → list[EmbeddedChunk]
    → VectorStore.*   → (same storage steps as PDF)

Full-text search (BM25 replacement):
  The chunks table has a tsvector generated column (fts_vector) with a GIN index.
  PostgreSQL maintains it automatically on INSERT/UPDATE — no separate index step needed.
  The query service uses PGVectorStore.fts_search() for keyword retrieval.

Architecture note:
  The ingestion pipeline is CPU/GPU-bound (especially the embedding step which
  runs neural inference). FastAPI endpoints should call ingest_document() inside
  asyncio.to_thread() to avoid blocking the event loop.
"""

import logging
import os
import time
import uuid
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any

from shared.config import settings
from shared.cost import cost_tracker as _cost_tracker_singleton
from shared.db.analytics import AnalyticsStore, IngestionTraceSummary
from shared.db.vector_store import PGVectorStore
from ingestion.chunker import Chunker
from ingestion.citation_extractor import CitationExtractor
from shared.embedder.embedder import BaseEmbedder
from ingestion.entity_extractor import EntityExtractor
from ingestion.figure_extractor import FigureExtractor
from ingestion.excel_parser import ExcelParser
from ingestion.pdf_parser import PDFParser
from shared.models.schemas import (
    BundleRecord,
    BundleRole,
    ChunkType,
    CitationMetadata,
    DocumentChunk,
    DocumentRecord,
    DocumentUploadResponse,
)

logger = logging.getLogger(__name__)


class IngestionService:
    """
    Orchestrates the full PDF-to-searchable-storage pipeline.

    This class has no business logic of its own — it sequences the four
    processing steps (parse, chunk, embed, store) and handles document-level
    lifecycle (delete, list) and bundle management (create, assign, remove).

    Injecting the stores and embedder via the constructor (dependency injection)
    rather than importing singletons makes this class easy to test: tests can
    pass mocked versions without touching the filesystem or loading GPU models.
    """

    def __init__(
        self,
        vector_store: PGVectorStore,
        embedder: BaseEmbedder,
        entity_extractor: EntityExtractor | None = None,
        analytics_store: AnalyticsStore | None = None,
        citation_extractor: CitationExtractor | None = None,
    ) -> None:
        """
        Args:
            vector_store:      PostgreSQL repository for vector similarity and full-text search.
            embedder:          Embedding model (local GPU or Voyage API).
            entity_extractor:  Optional entity extractor. When provided, entity
                               extraction runs for every ingested document and
                               entity_mentions are stored in chunk metadata.
                               Pass None (or omit) to skip extraction — useful
                               when iterating on chunking/embeddings without
                               spending API credits on entity extraction.
            analytics_store:   Optional analytics store for recording ingestion traces.
                               Pass None to skip recording (e.g. in tests).
            citation_extractor: Optional citation metadata extractor. When provided,
                               Bluebook citation fields are extracted from the first
                               pages and stored on the document row.
        """
        self._vector_store = vector_store
        self._embedder = embedder
        self._entity_extractor = entity_extractor
        self._analytics_store = analytics_store
        self._citation_extractor = citation_extractor
        self._parser = PDFParser()
        self._chunker = Chunker()
        self._figure_extractor = FigureExtractor()

    def ingest_document(
        self,
        file_path: str | Path,
        document_name: str | None = None,
        document_id: str | None = None,
        on_progress: Callable[[str, str, int, int], None] | None = None,
        bundle_id: str | None = None,
        bundle_role: BundleRole | None = None,
        role: str | None = None,
        description: str | None = None,
        celery_task_id: str | None = None,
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
            document_id:   Pre-assigned UUID (used by the upload endpoint so the
                           job entry and the registry share the same ID).
            on_progress:   Callback invoked at each pipeline stage with
                           (status, label, progress, total).
            bundle_id:     Optional bundle to assign the document to immediately
                           after ingestion. When provided, bundle_role is required.
            bundle_role:   Structural role within the bundle ("master"/"appendix"/"supporting").
            role:          Free-text label for this document's place in the bundle.
            description:   Overrides auto-generated summary. If None, a summary is
                           generated automatically from the first text chunks using Haiku
                           (when SUMMARY_GENERATION_ENABLED=true).

        Returns:
            DocumentUploadResponse with the assigned document_id, page count,
            chunk count, and ingestion status.

        Raises:
            FileNotFoundError: If file_path does not exist.
            ValueError:        If the PDF cannot be parsed (e.g. encrypted PDF).
        """
        file_path = Path(file_path)
        if not file_path.exists():
            raise FileNotFoundError(f"File not found: {file_path}")

        if document_id is None:
            document_id = str(uuid.uuid4())
        filename = file_path.name

        if document_name is None:
            document_name = file_path.stem

        is_excel = file_path.suffix.lower() == ".xlsx"

        # Resolve the regulatory program for this document. If the document is
        # being assigned to a bundle, the bundle's program controls which entity
        # taxonomy and figure context are used during ingestion.
        program: str | None = None
        if bundle_id:
            bundle = self._vector_store.get_bundle(bundle_id)
            if bundle:
                program = bundle.program

        def report(status: str, label: str, progress: int = 0, total: int = 0) -> None:
            if on_progress:
                on_progress(status, label, progress, total)

        logger.info("Starting ingestion: %s (id=%s)", filename, document_id)
        t_start = time.monotonic()

        # ── Cost accumulator ─────────────────────────────────────────────────
        # Track per-call-type costs during this ingestion job. The cost_tracker
        # is a global singleton; we install a temporary hook to capture each
        # record() call's cost_usd and call_type. Thread-safe because Celery
        # workers run one task at a time in the solo pool.
        _stage_costs: dict[str, float] = defaultdict(float)
        _stage_calls: dict[str, int] = defaultdict(int)
        _total_tokens: dict[str, int] = defaultdict(int)  # prompt, completion, cache_read, cache_write

        _original_record = _cost_tracker_singleton.record

        def _tracking_record(usage, model, call_type, **kwargs):
            rec = _original_record(usage, model, call_type, **kwargs)
            _stage_costs[call_type] += rec.cost_usd
            _stage_calls[call_type] += 1
            _total_tokens["prompt"] += rec.prompt_tokens
            _total_tokens["completion"] += rec.completion_tokens
            _total_tokens["cache_read"] += rec.cache_read_tokens
            _total_tokens["cache_write"] += rec.cache_write_5m_tokens + rec.cache_write_1h_tokens
            return rec

        _cost_tracker_singleton.record = _tracking_record

        # Stage timings
        _stage_times: dict[str, int] = {}  # stage -> ms

        # Langfuse trace for this ingestion job — skip when no analytics_store
        # is injected (i.e. in tests) to avoid polluting Langfuse with test data.
        trace: Any = None
        from shared.observability import get_langfuse
        langfuse = get_langfuse() if self._analytics_store else None
        if langfuse:
            trace = langfuse.start_observation(
                name="document_ingestion",
                as_type="span",
                input={"filename": filename, "document_id": document_id, "file_type": "excel" if is_excel else "pdf"},
                metadata={
                    "environment": settings.environment,
                    "program": program,
                    "bundle_id": str(bundle_id) if bundle_id else None,
                    "celery_task_id": celery_task_id,
                    "entity_extraction": self._entity_extractor is not None,
                },
            )

        _total_steps = 7 if self._entity_extractor is not None else 6

        # ── Step 1: Parse ──────────────────────────────────────────────────────
        t_step = time.monotonic()
        parse_span = trace.start_observation(as_type="span",name="parse", metadata={"file_type": "excel" if is_excel else "pdf"}) if trace else None
        if is_excel:
            logger.info("[1/%d] Parsing Excel: %s", _total_steps, filename)
            report("parsing", "Reading spreadsheet…")
            excel_parser = ExcelParser()
            parsed_doc = excel_parser.parse(
                file_path=file_path,
                document_id=document_id,
                document_name=document_name,
                langfuse_parent=parse_span,
            )
        else:
            logger.info("[1/%d] Parsing PDF: %s", _total_steps, filename)
            report("parsing", "Opening and reading PDF…")
            parsed_doc = self._parser.parse(
                pdf_path=file_path,
                document_id=document_id,
                document_name=document_name,
                on_page_progress=lambda p, t: report("parsing", f"Parsing page {p:,} / {t:,}", p, t),
                langfuse_parent=parse_span,
            )
        logger.info(
            "[1/%d] Parsed %d blocks from %d pages",
            _total_steps, len(parsed_doc.blocks), parsed_doc.page_count,
        )
        if parse_span:
            parse_span.update(output={"blocks": len(parsed_doc.blocks), "pages": parsed_doc.page_count}).end()
        _stage_times["parse"] = int((time.monotonic() - t_step) * 1000)

        # ── Citation extraction (PDF only, non-blocking) ─────────────────────
        # Extract Bluebook citation metadata from the first 3 pages. Runs after
        # parsing so we have block text available. Skipped for Excel (no Bluebook
        # citation for spreadsheets). Failure is non-fatal — citation_metadata
        # will be NULL and can be populated later via backfill or the UI.
        citation_metadata: CitationMetadata | None = None
        if not is_excel and self._citation_extractor is not None:
            cite_span = trace.start_observation(as_type="span", name="citation_extraction") if trace else None
            try:
                # Gather text from first 3 pages
                first_pages_text = "\n".join(
                    block.text for block in parsed_doc.blocks
                    if block.page_number <= 3
                )
                citation_metadata = self._citation_extractor.extract(
                    first_pages_text=first_pages_text,
                    document_name=document_name,
                    langfuse_parent=cite_span,
                )
                if citation_metadata:
                    # Compute generic page_offset from the first block with a
                    # numeric doc_page_number: offset = pdf_page - printed_page.
                    # The frontend uses: printed = pdf_page - page_offset.
                    # Sanity check: offset should be small and non-negative (front
                    # matter pages before page 1). Reject values > 100 or negative
                    # — they indicate the "page number" is actually a year or other
                    # non-page numeric string.
                    for block in parsed_doc.blocks:
                        if block.doc_page_number is not None:
                            try:
                                printed = int(block.doc_page_number)
                                candidate = block.page_number - printed
                                if 0 <= candidate <= 100:
                                    citation_metadata.page_offset = candidate
                                break
                            except ValueError:
                                continue  # Non-numeric like "A-1" — skip
                    logger.info(
                        "Citation extraction: type=%s, page_offset=%s for %s",
                        citation_metadata.citation_type,
                        citation_metadata.page_offset,
                        document_name,
                    )
            except Exception:
                logger.exception("Citation extraction failed for %s — continuing without", document_name)
            if cite_span:
                cite_span.update(output={
                    "citation_type": citation_metadata.citation_type.value if citation_metadata else None,
                }).end()

        # ── Step 2: Chunk ──────────────────────────────────────────────────────
        t_step = time.monotonic()
        chunk_span = trace.start_observation(as_type="span",name="chunk") if trace else None
        logger.info("[2/%d] Chunking document", _total_steps)
        report("chunking", f"Chunking {len(parsed_doc.blocks):,} blocks…")
        chunks = self._chunker.chunk(parsed_doc)
        logger.info("[2/%d] Created %d chunks", _total_steps, len(chunks))
        if chunk_span:
            chunk_span.update(output={"chunk_count": len(chunks)}).end()
        _stage_times["chunk"] = int((time.monotonic() - t_step) * 1000)

        # Tag Excel chunks so the frontend renders the spreadsheet viewer.
        if is_excel:
            for c in chunks:
                c.metadata.file_format = "excel"

        # Auto-generate a summary from the first text chunks when not overridden.
        if description is None and settings.summary_generation_enabled:
            report("summarising", "Generating document summary…")
            description = self._generate_summary(chunks, document_name, program=program, langfuse_parent=trace)

        # ── Steps 3 & 4: Extract figures and complex tables (PDF only) ────────
        # Excel documents have no images or complex PDF tables — skip the vision
        # pipeline entirely and proceed directly with the chunker output.
        t_step = time.monotonic()
        if is_excel:
            all_chunks = chunks
            vision_chunk_count = 0
            figure_extraction_error_count = 0
            logger.info("[3–4/%d] Skipping vision pipeline for Excel document", _total_steps)
        else:
            # The chunker produces placeholder FIGURE_DESCRIPTION chunks with text
            # like "[Figure, page 17]" — these have no retrieval value. Filter them
            # out and replace with vision-generated descriptions from FigureExtractor.
            text_and_table_chunks = [
                c for c in chunks
                if c.metadata.chunk_type != ChunkType.FIGURE_DESCRIPTION
            ]
            filtered_count = len(chunks) - len(text_and_table_chunks)
            if filtered_count:
                logger.info("[3/6] Filtered %d placeholder image chunks", filtered_count)

            image_page_count = len({
                b.page_number for b in parsed_doc.blocks if b.block_type == "image"
            })
            figure_span = trace.start_observation(as_type="span",name="extract_figures", metadata={"image_pages": image_page_count}) if trace else None
            logger.info("[3/%d] Extracting figures from %d image pages", _total_steps, image_page_count)
            report("extracting_figures", f"Extracting figures from {image_page_count} pages…")
            figure_chunks, figure_error_count = self._figure_extractor.extract_figures(
                pdf_path=file_path,
                parsed_doc=parsed_doc,
                on_progress=lambda p, t: report(
                    "extracting_figures", f"Extracting figures: page {p} / {t}", p, t
                ),
                program=program,
                langfuse_parent=figure_span,
            )
            logger.info("[3/%d] Extracted %d figure chunks (%d errors)", _total_steps, len(figure_chunks), figure_error_count)
            if figure_span:
                figure_span.update(output={"figure_chunks": len(figure_chunks), "errors": figure_error_count}).end()
            _stage_times["figure"] = int((time.monotonic() - t_step) * 1000)

            t_step = time.monotonic()
            # Tables with merged/spanned cells were excluded from the Chunker (their
            # is_complex_table flag is True). Re-process those pages through Claude
            # Vision to get accurate structured descriptions that preserve column
            # relationships and multi-level header context.
            complex_table_page_count = len({
                b.page_number for b in parsed_doc.blocks
                if b.block_type == "table" and b.is_complex_table
            })
            table_span = trace.start_observation(as_type="span",name="extract_tables", metadata={"complex_table_pages": complex_table_page_count}) if trace else None
            logger.info("[4/%d] Extracting complex tables from %d pages", _total_steps, complex_table_page_count)
            report("extracting_tables", f"Extracting {complex_table_page_count} complex table pages…")
            table_description_chunks, table_error_count = self._figure_extractor.extract_complex_tables(
                pdf_path=file_path,
                parsed_doc=parsed_doc,
                on_progress=lambda p, t: report(
                    "extracting_tables", f"Extracting tables: page {p} / {t}", p, t
                ),
                program=program,
                langfuse_parent=table_span,
            )
            logger.info("[4/%d] Extracted %d table description chunks (%d errors)", _total_steps, len(table_description_chunks), table_error_count)
            if table_span:
                table_span.update(output={"table_chunks": len(table_description_chunks), "errors": table_error_count}).end()
            _stage_times["table"] = int((time.monotonic() - t_step) * 1000)

            vision_chunk_count = len(figure_chunks) + len(table_description_chunks)
            figure_extraction_error_count = figure_error_count + table_error_count

            # ── Step 4b: OCR fallback for scanned text pages ──────────────────
            # Pages with image blocks but zero chunks from text parsing AND figure
            # extraction are likely scanned letters/memos. Transcribe them via
            # Claude Vision with an OCR prompt.
            t_step = time.monotonic()
            combined_so_far = text_and_table_chunks + figure_chunks + table_description_chunks
            covered_pages: set[int] = set()
            for c in combined_so_far:
                covered_pages.update(c.metadata.page_numbers)

            image_pages = {b.page_number for b in parsed_doc.blocks if b.block_type == "image"}
            uncovered_image_pages = sorted(image_pages - covered_pages)

            ocr_chunks: list[DocumentChunk] = []
            ocr_error_count = 0
            if uncovered_image_pages:
                ocr_span = trace.start_observation(as_type="span", name="ocr_text_pages", metadata={"pages": len(uncovered_image_pages)}) if trace else None
                logger.info("[4b/%d] OCR fallback for %d scanned text pages", _total_steps, len(uncovered_image_pages))
                report("ocr_text_pages", f"Transcribing {len(uncovered_image_pages)} scanned pages…")
                ocr_chunks, ocr_error_count = self._figure_extractor.ocr_text_pages(
                    pdf_path=file_path,
                    page_numbers=uncovered_image_pages,
                    parsed_doc=parsed_doc,
                    on_progress=lambda p, t: report(
                        "ocr_text_pages", f"OCR: page {p} / {t}", p, t
                    ),
                    langfuse_parent=ocr_span,
                )
                logger.info("[4b/%d] OCR produced %d text chunks (%d errors)", _total_steps, len(ocr_chunks), ocr_error_count)
                if ocr_span:
                    ocr_span.update(output={"ocr_chunks": len(ocr_chunks), "errors": ocr_error_count}).end()
                vision_chunk_count += len(ocr_chunks)
                figure_extraction_error_count += ocr_error_count
            _stage_times["ocr"] = int((time.monotonic() - t_step) * 1000)

            all_chunks = text_and_table_chunks + figure_chunks + table_description_chunks + ocr_chunks

        # ── Step 5: Extract entities (optional) ───────────────────────────────
        # Annotates each chunk's metadata.entity_mentions and produces a
        # document-level entity index. Skipped when entity_extractor is None
        # (ENTITY_EXTRACTION_ENABLED=false in settings). Per-chunk failures are
        # logged and skipped — ingestion is never blocked by entity extraction.
        t_step = time.monotonic()
        entity_index = None
        entity_span = trace.start_observation(as_type="span",name="extract_entities", metadata={"chunk_count": len(all_chunks)}) if trace and self._entity_extractor else None
        if self._entity_extractor is not None:
            # Use a program-specific extractor if the document belongs to a bundle
            # with a known program. EntityExtractor(program) is cheap after the first
            # load because the taxonomy is cached at module level per program.
            active_extractor = (
                EntityExtractor(program) if program else self._entity_extractor
            )
            logger.info("[5/%d] Extracting entities from %d chunks", _total_steps, len(all_chunks))
            report("extracting_entities", f"Extracting entities from {len(all_chunks):,} chunks…")
            all_chunks, entity_index = active_extractor.extract(
                all_chunks,
                on_progress=lambda done, total: report(
                    "extracting_entities",
                    f"Extracting entities: {done:,} / {total:,} chunks",
                    done,
                    total,
                ),
                langfuse_parent=entity_span,
            )
            logger.info(
                "[5/%d] Extracted entity index: %d unique entities",
                _total_steps, len(entity_index.entities),
            )
            if entity_span:
                entity_span.update(output={"entity_count": len(entity_index.entities)}).end()
        _stage_times["entity"] = int((time.monotonic() - t_step) * 1000)

        _embed_step = 6 if self._entity_extractor is not None else 5
        _store_step = 7 if self._entity_extractor is not None else 6

        # ── Step 6 (or 5): Embed ───────────────────────────────────────────────
        t_step = time.monotonic()
        embed_span = trace.start_observation(as_type="span",name="embed", metadata={"chunk_count": len(all_chunks)}) if trace else None
        logger.info("[%d/%d] Embedding %d chunks", _embed_step, _total_steps, len(all_chunks))
        report("embedding", f"Embedding {len(all_chunks):,} chunks…")
        embedded_chunks = self._embedder.embed_chunks(
            all_chunks,
            on_batch_progress=lambda b, t: report("embedding", f"Embedding batch {b} / {t}", b, t),
        )

        if embed_span:
            embed_span.update(output={"embedded_count": len(embedded_chunks)}).end()
        _stage_times["embed"] = int((time.monotonic() - t_step) * 1000)

        # ── Quality signal computation ─────────────────────────────────────────
        # Computed after all_chunks is finalized (post-entity extraction) so the
        # metrics reflect the actual stored chunk population.
        if all_chunks:
            avg_chars_per_chunk = int(sum(len(c.text) for c in all_chunks) / len(all_chunks))
            chunks_with_section = sum(1 for c in all_chunks if c.metadata.section_title)
            section_title_coverage = round(chunks_with_section / len(all_chunks), 4)
        else:
            avg_chars_per_chunk = 0
            section_title_coverage = 0.0
        entity_count = len(entity_index.entities) if entity_index is not None else None

        # ── Step 7 (or 6): Store ───────────────────────────────────────────────
        t_step = time.monotonic()
        store_span = trace.start_observation(as_type="span",name="store", metadata={"chunk_count": len(embedded_chunks)}) if trace else None
        # Purge any stale chunks from a previous (possibly partial) ingestion run
        # before writing new ones. This ensures a clean slate if the chunk_id
        # generation logic changed between deployments or if a previous run was
        # interrupted mid-way through add_chunks(). The document row (and its
        # bundle membership) is intentionally preserved — only chunks are wiped.
        self._vector_store.delete_document_chunks(document_id)

        # register_document() runs FIRST so the FK constraint on chunks.document_id
        # is satisfied when we start inserting chunk rows.  chunk_count is already
        # known (all processing steps are complete before storage begins).
        self._vector_store.register_document(
            document_id=document_id,
            filename=filename,
            document_name=document_name,
            page_count=parsed_doc.page_count,
            chunk_count=len(all_chunks),
            abbreviations=parsed_doc.abbreviations,
            description=description,
            has_toc=parsed_doc.has_toc,
            table_count=parsed_doc.table_count,
            avg_chars_per_chunk=avg_chars_per_chunk,
            section_title_coverage=section_title_coverage,
            vision_chunk_count=vision_chunk_count,
            figure_extraction_error_count=figure_extraction_error_count,
            entity_count=entity_count,
            toc=parsed_doc.toc or None,
            citation_metadata=citation_metadata,
        )
        # If a bundle was specified at upload time, assign the document to it now.
        if bundle_id is not None:
            self._vector_store.assign_document_to_bundle(
                document_id=document_id,
                bundle_id=bundle_id,
                bundle_role=bundle_role or "supporting",
                role=role,
                description=description,
            )

        # Batch inserts spread the HNSW index work and keep the progress bar
        # responsive for large documents (7,000+ chunks).
        _STORE_BATCH_SIZE = 500
        n = len(embedded_chunks)
        logger.info(
            "[%d/%d] Storing %d chunks (batches of %d)",
            _store_step, _total_steps, n, _STORE_BATCH_SIZE,
        )
        report("storing", f"Storing {n:,} chunks…", 0, n)

        for start in range(0, n, _STORE_BATCH_SIZE):
            batch = embedded_chunks[start : start + _STORE_BATCH_SIZE]
            self._vector_store.add_chunks(batch)
            stored = min(start + _STORE_BATCH_SIZE, n)
            logger.info(
                "[%d/%d] Stored %d / %d chunks",
                _store_step, _total_steps, stored, n,
            )
            report("storing", f"Storing chunk {stored:,} / {n:,}", stored, n)

        # Entity index stored after register_document() — store_entity_index()
        # requires the document to already be in the documents table.
        if entity_index is not None:
            self._vector_store.store_entity_index(entity_index)

        if store_span:
            store_span.update(output={"stored_count": n}).end()
        _stage_times["store"] = int((time.monotonic() - t_step) * 1000)

        entity_entry_count = len(entity_index.entities) if entity_index is not None else 0
        logger.info(
            "Ingestion complete: %s — %d pages, %d chunks stored "
            "(%d vision chunks, %d entity index entries)",
            filename, parsed_doc.page_count, len(all_chunks),
            vision_chunk_count, entity_entry_count,
        )

        # Finalize Langfuse trace
        if trace:
            trace.update(output={
                "pages": parsed_doc.page_count,
                "chunks": len(all_chunks),
                "vision_chunks": vision_chunk_count,
                "entities": entity_entry_count,
            }).end()

        # Restore original cost_tracker.record and record ingestion trace
        _cost_tracker_singleton.record = _original_record
        total_duration_ms = int((time.monotonic() - t_start) * 1000)

        trace_id = trace.id if trace else str(uuid.uuid4())
        if self._analytics_store:
            try:
                from shared.cost.tracker import (
                    CALL_TYPE_TOC_EXTRACTION, CALL_TYPE_ABBREVIATION_EXTRACTION,
                    CALL_TYPE_FIGURE_EXTRACTION, CALL_TYPE_TABLE_EXTRACTION,
                    CALL_TYPE_ENTITY_EXTRACTION,
                )
                self._analytics_store.record_ingestion_trace(IngestionTraceSummary(
                    trace_id=trace_id,
                    document_id=document_id,
                    filename=filename,
                    file_type="excel" if is_excel else "pdf",
                    page_count=parsed_doc.page_count,
                    chunk_count=len(all_chunks),
                    program=program,
                    bundle_id=bundle_id,
                    environment=settings.environment,
                    entity_extraction_enabled=self._entity_extractor is not None,
                    total_cost_usd=sum(_stage_costs.values()),
                    total_prompt_tokens=_total_tokens["prompt"],
                    total_completion_tokens=_total_tokens["completion"],
                    total_cache_read_tokens=_total_tokens["cache_read"],
                    total_cache_write_tokens=_total_tokens["cache_write"],
                    toc_extraction_calls=_stage_calls.get(CALL_TYPE_TOC_EXTRACTION, 0),
                    abbreviation_extraction_calls=_stage_calls.get(CALL_TYPE_ABBREVIATION_EXTRACTION, 0),
                    figure_extraction_calls=_stage_calls.get(CALL_TYPE_FIGURE_EXTRACTION, 0),
                    table_extraction_calls=_stage_calls.get(CALL_TYPE_TABLE_EXTRACTION, 0),
                    entity_extraction_calls=_stage_calls.get(CALL_TYPE_ENTITY_EXTRACTION, 0),
                    summary_generation_calls=_stage_calls.get("document_summary", 0),
                    excel_layout_calls=_stage_calls.get("excel_layout_detection", 0),
                    toc_extraction_cost=_stage_costs.get(CALL_TYPE_TOC_EXTRACTION, 0),
                    abbreviation_extraction_cost=_stage_costs.get(CALL_TYPE_ABBREVIATION_EXTRACTION, 0),
                    figure_extraction_cost=_stage_costs.get(CALL_TYPE_FIGURE_EXTRACTION, 0),
                    table_extraction_cost=_stage_costs.get(CALL_TYPE_TABLE_EXTRACTION, 0),
                    entity_extraction_cost=_stage_costs.get(CALL_TYPE_ENTITY_EXTRACTION, 0),
                    summary_generation_cost=_stage_costs.get("document_summary", 0),
                    excel_layout_cost=_stage_costs.get("excel_layout_detection", 0),
                    figure_chunk_count=len(figure_chunks) if not is_excel else 0,
                    table_chunk_count=len(table_description_chunks) if not is_excel else 0,
                    entity_count=entity_entry_count if entity_entry_count > 0 else None,
                    total_duration_ms=total_duration_ms,
                    parse_duration_ms=_stage_times.get("parse"),
                    chunk_duration_ms=_stage_times.get("chunk"),
                    figure_duration_ms=_stage_times.get("figure"),
                    table_duration_ms=_stage_times.get("table"),
                    entity_duration_ms=_stage_times.get("entity"),
                    embed_duration_ms=_stage_times.get("embed"),
                    store_duration_ms=_stage_times.get("store"),
                ))
            except Exception:
                logger.warning("Failed to record ingestion trace", exc_info=True)

        return DocumentUploadResponse(
            document_id=document_id,
            filename=filename,
            document_name=document_name,
            page_count=parsed_doc.page_count,
            chunk_count=len(all_chunks),
            status="ingested",
        )

    def delete_document(self, document_id: str) -> None:
        """
        Remove a document from all retrieval stores.

        Deletes chunks from the vector store (PostgreSQL CASCADE removes the
        fts_vector column data automatically) and removes the document's entry
        from the document registry.

        Args:
            document_id: The UUID of the document to remove.
        """
        logger.info("Deleting document %s from all stores", document_id)
        self._vector_store.delete_document(document_id)

    def list_documents(self) -> list[DocumentRecord]:
        """
        Return a summary record for every indexed document.

        Delegates to the vector store's document registry (a fast JSON lookup,
        not a ChromaDB scan).

        Returns:
            One DocumentRecord per document, in insertion order.
        """
        return self._vector_store.list_documents()

    def get_document_sections(self, document_id: str) -> list[dict]:
        """
        Return the section outline for a document, reconstructed from chunk metadata.

        Each entry contains section_title, start_page, end_page, start_doc_page,
        end_doc_page. Works for all documents — even those with has_toc=False,
        since font-based header detection still populates section_title on chunks.
        """
        return self._vector_store.get_document_sections(document_id)

    # ── Bundle management ──────────────────────────────────────────────────────

    def update_document_name(
        self,
        document_id: str,
        document_name: str | None = None,
        role: str | None = None,
        description: str | None = None,
    ) -> DocumentRecord:
        """
        Update a document's human-readable name, role label, and/or description.

        Args:
            document_id:   The document to update.
            document_name: New display name (used in citations). If None, unchanged.
            role:          New role label within its bundle. If None, unchanged.
            description:   New summary text injected into agent context. If None, unchanged.

        Returns:
            Updated DocumentRecord.
        """
        self._vector_store.update_document_metadata(
            document_id=document_id,
            document_name=document_name,
            description=description,
        )
        docs = self._vector_store.list_documents()
        return next(d for d in docs if d.document_id == document_id)

    def _generate_summary(
        self,
        chunks: list[DocumentChunk],
        document_name: str,
        program: str | None = None,
        langfuse_parent: Any = None,
    ) -> str | None:
        """
        Generate a 1-2 sentence summary of the document using the first text chunks.

        Takes the first 3 text/table chunks (skipping figure placeholders), concatenates
        their text, and calls Haiku to produce a brief description for use in agent
        scope context. Failures are caught and logged — ingestion is never blocked.

        Args:
            chunks:          All chunks produced by the Chunker.
            document_name:   Human-readable name used in the prompt for context.
            program:         Regulatory program slug. Controls which document_summary.txt
                             prompt is used. Falls back to the shared prompt when None.
            langfuse_parent: Optional Langfuse span to nest a generation under.

        Returns:
            A 1-2 sentence summary string, or None if generation fails.
        """
        if settings.anthropic_api_key:
            os.environ["ANTHROPIC_API_KEY"] = settings.anthropic_api_key

        text_chunks = [
            c for c in chunks
            if c.metadata.chunk_type not in (ChunkType.FIGURE_DESCRIPTION,)
        ][:3]
        # Scanned-only documents (e.g. notification letter appendices) produce no
        # text chunks — fall back to figure descriptions so they still get a summary.
        if not text_chunks:
            text_chunks = [c for c in chunks if c.metadata.chunk_type == ChunkType.FIGURE_DESCRIPTION][:3]
        if not text_chunks:
            return None

        import litellm  # noqa: PLC0415 — imported here to keep top-level ingestion_service free of optional LLM deps
        from shared.observability import build_langfuse_usage, build_cache_metadata

        sample_text = "\n\n".join(c.text for c in text_chunks)[:3000]
        _programs_dir = Path(__file__).parent / "domain" / "programs"
        _global_summary_path = _programs_dir / "global" / "document_summary.txt"
        summary_prompt_path = (
            _programs_dir / program / "document_summary.txt"
            if program and (_programs_dir / program / "document_summary.txt").exists()
            else _global_summary_path
        )
        prompt_template = summary_prompt_path.read_text(encoding="utf-8")
        prompt = prompt_template.format(document_name=document_name, sample_text=sample_text)

        generation = None
        if langfuse_parent:
            try:
                from shared.observability import langfuse_model_name
                generation = langfuse_parent.start_observation(
                    as_type="generation",
                    name="document_summary",
                    model=langfuse_model_name(settings.model_light),
                    metadata={"call_type": "document_summary"},
                )
            except Exception:
                logger.debug("Langfuse generation span creation failed", exc_info=True)

        try:
            response = litellm.completion(
                model=settings.model_light,
                messages=[{"role": "user", "content": prompt}],
                max_tokens=150,
            )

            if response.usage:
                from shared.cost import cost_tracker
                cost_tracker.record(response.usage, model=settings.model_light, call_type="document_summary")

            if generation:
                try:
                    from shared.observability import build_langfuse_cost
                    generation.update(
                        usage_details=build_langfuse_usage(response.usage),
                        cost_details=build_langfuse_cost(response.usage, settings.model_light),
                        metadata=build_cache_metadata(response.usage),
                    ).end()
                except Exception:
                    logger.debug("Langfuse generation span update failed", exc_info=True)

            summary = (response.choices[0].message.content or "").strip()
            # Strip any markdown preamble the model might add (e.g. "# Description\n")
            summary = "\n".join(
                line for line in summary.splitlines() if not line.startswith("#")
            ).strip()
            logger.info("Generated summary for %r: %r", document_name, summary[:80])
            return summary or None
        except Exception:
            logger.exception("Summary generation failed for %r — skipping", document_name)
            return None

    def update_bundle(
        self, bundle_id: str, title: str | None = None, program: str | None = None
    ) -> BundleRecord:
        """
        Update a bundle's title and/or regulatory program.

        Args:
            bundle_id: The bundle to update.
            title:     New display title, or None to leave unchanged.
            program:   New program identifier, or None to leave unchanged.

        Returns:
            Updated BundleRecord.
        """
        if title is not None:
            self._vector_store.update_bundle_title(bundle_id=bundle_id, title=title)
        if program is not None:
            self._vector_store.update_bundle_program(bundle_id=bundle_id, program=program)
        bundles = self._vector_store.list_bundles(include_superseded=True, include_drafts=True)
        return next(b for b in bundles if b.bundle_id == bundle_id)

    def update_bundle_title(self, bundle_id: str, title: str) -> BundleRecord:
        """Rename a bundle. Kept for backward compatibility — prefer update_bundle()."""
        return self.update_bundle(bundle_id=bundle_id, title=title)

    def create_bundle(
        self,
        title: str,
        program: str,
        is_draft: bool = False,
        predecessor_bundle_id: str | None = None,
    ) -> BundleRecord:
        """
        Create a new empty bundle.

        Args:
            title:                Human-readable name for the bundle.
            program:              Regulatory program identifier.
            is_draft:             When True, bundle is hidden from the query app
                                  until promoted via promote_bundle().
            predecessor_bundle_id: bundle_id this draft will supersede on promotion.

        Returns:
            The newly created BundleRecord.
        """
        bundle_id = str(uuid.uuid4())
        return self._vector_store.create_bundle(
            bundle_id=bundle_id,
            title=title,
            program=program,
            is_draft=is_draft,
            predecessor_bundle_id=predecessor_bundle_id,
        )

    def list_bundles(self, include_superseded: bool = False, include_drafts: bool = False) -> list[BundleRecord]:
        """
        Return bundles, each hydrated with their member documents.

        Args:
            include_superseded: When False (default), only active bundles
                are returned. Pass True for the ingestion UI's archived view.
            include_drafts: When True, draft bundles are included. Only the
                ingestion UI should pass True.

        Returns:
            One BundleRecord per bundle, in creation order.
        """
        return self._vector_store.list_bundles(
            include_superseded=include_superseded,
            include_drafts=include_drafts,
        )

    def promote_bundle(self, draft_bundle_id: str) -> BundleRecord:
        """
        Promote a draft bundle to live status, optionally superseding its predecessor.
        """
        return self._vector_store.promote_bundle(draft_bundle_id)

    def assign_document_to_bundle(
        self,
        document_id: str,
        bundle_id: str,
        bundle_role: BundleRole,
        role: str | None = None,
        description: str | None = None,
    ) -> DocumentRecord:
        """
        Assign a document to a bundle, updating both registry and ChromaDB metadata.

        After calling this, the document's chunks will be filterable by bundle_id
        in ChromaDB, and bundle-scoped queries will include this document.

        Args:
            document_id:  The document to assign.
            bundle_id:    The target bundle (must already exist).
            bundle_role:  Structural role within the bundle.
            role:         Free-text label (e.g. "Appendix A — Emissions Inventory").
            description:  Longer description for supporting documents.

        Returns:
            Updated DocumentRecord for the assigned document.

        Raises:
            KeyError:   If document_id is not registered.
            ValueError: If bundle_role is "master" and a different master exists.
        """
        self._vector_store.assign_document_to_bundle(
            document_id=document_id,
            bundle_id=bundle_id,
            bundle_role=bundle_role,
            role=role,
            description=description,
        )
        # Return the updated record
        docs = self._vector_store.list_documents()
        return next(d for d in docs if d.document_id == document_id)

    def remove_document_from_bundle(
        self, document_id: str, bundle_id: str | None = None
    ) -> DocumentRecord:
        """
        Remove a document from one or all bundles.

        If bundle_id is provided, removes only that specific bundle membership.
        If bundle_id is None, removes all memberships (makes the document
        standalone). The document remains fully indexed and queryable.

        Args:
            document_id: The document to remove.
            bundle_id:   The specific bundle to remove from, or None for all.

        Returns:
            Updated DocumentRecord.

        Raises:
            KeyError: If document_id is not registered.
        """
        self._vector_store.remove_document_from_bundle(document_id, bundle_id=bundle_id)
        docs = self._vector_store.list_documents()
        return next(d for d in docs if d.document_id == document_id)

    def update_quality_notes(
        self,
        document_id: str,
        signals: dict[str, dict],
    ) -> None:
        """
        Merge per-signal dismissal entries into the document's quality_notes.

        Args:
            document_id: Target document.
            signals:     Dict mapping signal key → {"dismissed": bool, "note": str}.
        """
        self._vector_store.update_quality_notes(document_id, signals)

    def update_citation_metadata(
        self,
        document_id: str,
        citation_metadata: CitationMetadata,
    ) -> None:
        """
        Replace the Bluebook citation metadata on a document.

        Args:
            document_id:       Target document.
            citation_metadata: Validated CitationMetadata to store.
        """
        self._vector_store.update_citation_metadata(document_id, citation_metadata)

    def supersede_bundle(self, old_bundle_id: str, new_bundle_id: str) -> BundleRecord:
        """
        Mark old_bundle_id as superseded by new_bundle_id.

        Sets superseded_at = now() and superseded_by = new_bundle_id on the old
        bundle, and increments the new bundle's version to old.version + 1.

        Returns the updated BundleRecord for the old (superseded) bundle.

        Raises:
            ValueError: old_bundle_id == new_bundle_id, or old_bundle_id is
                        already superseded by a different bundle.
            KeyError:   either bundle does not exist.
        """
        self._vector_store.supersede_bundle(
            old_bundle_id=old_bundle_id,
            new_bundle_id=new_bundle_id,
        )
        # Return the updated old bundle record so the API can echo it.
        result = self._vector_store.get_bundle(old_bundle_id)
        if result is None:
            raise KeyError(f"Bundle {old_bundle_id!r} not found after supersede.")
        return result

    def delete_bundle(self, bundle_id: str, delete_documents: bool = False) -> None:
        """
        Delete a bundle, with the option to also delete all its member documents.

        Two modes:
          delete_documents=False (default): The bundle row is removed; member
            documents whose only membership was this bundle become standalone.
            Documents shared with other bundles (via bundle_documents) remain
            members of those bundles.
          delete_documents=True: All documents that belong EXCLUSIVELY to this
            bundle are deleted. Documents shared with other bundles are not
            deleted — only their membership in this bundle is removed.

        Args:
            bundle_id:        The bundle to delete.
            delete_documents: If True, also delete exclusive member documents.
        """
        doc_ids: list[str] = []
        if delete_documents:
            doc_ids = self._vector_store.get_bundle_document_ids(bundle_id)
            for doc_id in doc_ids:
                # Only delete docs that belong solely to this bundle.
                all_bundles = self._vector_store.get_document_all_bundle_ids(doc_id)
                if set(all_bundles) == {bundle_id}:
                    logger.info("Deleting bundle-exclusive document %s", doc_id)
                    self.delete_document(doc_id)
                else:
                    # Shared with other bundles — just remove the membership.
                    self._vector_store.remove_document_from_bundle(doc_id, bundle_id=bundle_id)
        # bundle_documents has ON DELETE CASCADE — rows are cleaned automatically.
        self._vector_store.delete_bundle(bundle_id)
        logger.info(
            "Deleted bundle %s (delete_documents=%s, %d members affected)",
            bundle_id, delete_documents, len(doc_ids),
        )
