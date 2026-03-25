"""
Figure extraction module — Phase 4 vision pipeline.

For each page in the PDF that contains images, renders the full page and sends
it to Claude Vision to classify and describe any data-bearing figures (charts,
graphs, maps, diagrams). Each figure becomes a standalone DocumentChunk with
chunk_type=FIGURE_DESCRIPTION, enriching retrieval with content that would
otherwise be invisible to text-based search.

Why full-page rendering instead of extracting individual image bytes?
- Captions and axis labels often appear outside the image bbox in the PDF
- Full-page context lets Claude read the figure label (e.g. "Figure 3.0-1")
  and the surrounding text that explains what the figure shows
- Single API call per page regardless of how many images it contains

Why Haiku instead of Sonnet for vision?
- Tested on real Hawaii SIP figures: Haiku produces detailed, accurate
  descriptions sufficient for legal citation (specific values, units, trends)
- ~20x cheaper than Sonnet; for a 150-page document with 30 image pages,
  the cost difference is meaningful at scale
"""

import base64
import json
import logging
import random
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import anthropic
import fitz  # PyMuPDF
import litellm

from typing import Any

from shared.config import settings
from shared.cost import cost_tracker
from shared.cost.tracker import CALL_TYPE_FIGURE_EXTRACTION, CALL_TYPE_OCR_TRANSCRIPTION, CALL_TYPE_TABLE_EXTRACTION
from shared.observability import AnthropicUsageAdapter, build_langfuse_usage, build_langfuse_cost, build_cache_metadata, langfuse_model_name
from shared.models.schemas import (
    ChunkMetadata,
    ChunkType,
    DocumentChunk,
    ParsedDocument,
)

logger = logging.getLogger(__name__)

# Cache TTL for vision extraction prompts — 5-minute ephemeral window.
#
# Why 5-minute (not 1-hour like the query flow)?
# All pages of a single document are processed within one ingestion job,
# typically completing in 2-5 minutes. The prompt is identical across every
# page call, so the cache stays warm for the entire job with no need for a
# longer window. Using the 5-minute TTL saves on write cost:
#   Haiku 5-min write: $1.25/MTok  vs  1-hour write: $2.00/MTok (60% premium)
# The query flow uses 1-hour because lawyers ask questions spaced 5-20 minutes
# apart — different reuse pattern, different optimal TTL.
#
# Anthropic's default ephemeral TTL is 5 minutes (no "ttl" field required).
_CACHE_CONTROL_5M: dict = {"type": "ephemeral"}



def _call_anthropic_vision_direct(
    img_b64: str,
    prompt: str,
    model: str,
    max_tokens: int,
    page_num: int,
    langfuse_parent: Any = None,
    langfuse_call_type: str = "figure_extraction",
) -> tuple[str, AnthropicUsageAdapter]:
    """Call the Anthropic Messages API directly for vision extraction.

    Bypasses LiteLLM's translation layer, which strips cache_control from
    system messages in vision calls (BUG-015). The Anthropic SDK passes the
    system parameter — including cache_control — directly to the API without
    any rewriting, so prompt caching works correctly.

    Args:
        img_b64:    Base64-encoded PNG bytes for the page image.
        prompt:     Extraction instruction text (the system prompt).
        model:      Full model string (e.g. "anthropic/claude-haiku-4-5").
                    The "anthropic/" prefix is stripped before passing to the SDK.
        max_tokens: Max output tokens for the response.
        page_num:   Page number, used only for retry log messages.

    Returns:
        (response_text, usage_adapter) — response_text is the raw model output;
        usage_adapter has the attributes expected by cost_tracker.record().

    Raises:
        anthropic.RateLimitError: If all MAX_RETRIES attempts are exhausted.
    """
    # TODO: switch back to litellm.completion() for vision calls once LiteLLM
    # adds top-level cache_control support (tracked in BerriAI/litellm#22442).
    # The direct SDK call is needed to bypass LiteLLM's translation layer,
    # which strips cache_control from vision system messages (BUG-015).
    # When switching back, pass cache_control={"type":"ephemeral"} at call
    # level so LiteLLM sets the explicit breakpoint on the system content block.
    sdk_model = model.removeprefix("anthropic/")
    client = anthropic.Anthropic()

    generation = None
    if langfuse_parent:
        try:
            generation = langfuse_parent.start_observation(
                as_type="generation",
                name=langfuse_call_type,
                model=langfuse_model_name(model),
                input={"page_num": page_num},
                metadata={"call_type": langfuse_call_type},
            )
        except Exception:
            logger.debug("Langfuse generation span creation failed", exc_info=True)

    for attempt in range(MAX_RETRIES):
        try:
            response = client.messages.create(
                model=sdk_model,
                max_tokens=max_tokens,
                # Explicit caching: cache_control inside the system content block
                # marks the breakpoint at the END of the system text. Only the
                # system text is included in the cache prefix — the user message
                # (including the unique page image) is excluded. This means all
                # page calls sharing the same prompt share one cache entry.
                #
                # Top-level automatic caching was tried first but produced
                # write=5267, read=0 on every call because automatic caching
                # appears to key on the full request including the image, making
                # every cache entry unique (no reads ever).
                #
                # TODO: switch back to litellm.completion() once LiteLLM adds
                # top-level cache_control support (BerriAI/litellm#22442).
                # At that point, the direct SDK call is no longer needed.
                system=[{
                    "type": "text",
                    "text": prompt,
                    "cache_control": _CACHE_CONTROL_5M,
                }],
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "image",
                                "source": {
                                    "type": "base64",
                                    "media_type": "image/png",
                                    "data": img_b64,
                                },
                            }
                        ],
                    }
                ],
            )
            break
        except anthropic.RateLimitError:
            if attempt == MAX_RETRIES - 1:
                raise
            delay = RETRY_BASE_DELAY * (2 ** attempt) + random.uniform(0, 2)
            logger.warning(
                "Rate limit on page %d (attempt %d/%d), retrying in %.1fs",
                page_num, attempt + 1, MAX_RETRIES, delay,
            )
            time.sleep(delay)

    sdk_usage = response.usage
    adapter = AnthropicUsageAdapter(
        prompt_tokens=sdk_usage.input_tokens,
        completion_tokens=sdk_usage.output_tokens,
        cache_read_input_tokens=getattr(sdk_usage, "cache_read_input_tokens", 0) or 0,
        cache_creation_input_tokens=getattr(sdk_usage, "cache_creation_input_tokens", 0) or 0,
    )
    text = response.content[0].text if response.content else ""

    if generation:
        try:
            generation.update(
                output={"text_length": len(text)},
                usage_details=build_langfuse_usage(adapter),
                cost_details=build_langfuse_cost(adapter, model),
                metadata=build_cache_metadata(adapter),
            ).end()
        except Exception:
            logger.debug("Langfuse generation span update failed", exc_info=True)

    return text, adapter


def _is_anthropic_model(model: str) -> bool:
    """Return True if the model string is an Anthropic-hosted model.

    Mirrors the same helper in app/query/llm.py — kept local so the ingestion
    layer does not depend on query internals. Both functions must stay in sync.
    """
    return model.startswith("anthropic/") or model.startswith("claude-")


def _build_vision_call_args(img_b64: str, prompt: str, model: str) -> list[dict]:
    """Build the messages list for a non-Anthropic vision extraction API call.

    Used only for non-Anthropic models (OpenAI, etc.) via LiteLLM. Anthropic
    models now use _call_anthropic_vision_direct() instead, which handles
    caching via the top-level cache_control parameter (BUG-015).

    Args:
        img_b64: Base64-encoded PNG bytes for the page image.
        prompt:  Extraction instruction text loaded from the prompt file.
        model:   Full LiteLLM model identifier (e.g. "openai/gpt-4o").

    Returns:
        messages list — pass directly to litellm.completion().
    """
    user_message: dict = {
        "role": "user",
        "content": [
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/png;base64,{img_b64}"},
            }
        ],
    }

    if _is_anthropic_model(model):
        system_message: dict = {
            "role": "system",
            "content": [
                {"type": "text", "text": prompt, "cache_control": _CACHE_CONTROL_5M}
            ],
        }
        return [system_message, user_message]
    else:
        return [
            {"role": "system", "content": prompt},
            user_message,
        ]


# Render pages at 2x resolution for better Vision accuracy.
# 1x (72 DPI) is often too small for Claude to read axis labels clearly.
PAGE_RENDER_SCALE = 2.0

# Max concurrent Vision API calls. Each page is a high-resolution PNG, so
# 5 concurrent calls rapidly exhausts the Anthropic tokens-per-minute limit.
# 2 concurrent calls still gives meaningful speedup while staying within limits.
MAX_CONCURRENT_VISION_CALLS = 2

# Number of pages rendered into memory at once before Vision calls are drained.
# Rendering all image pages up-front before any Vision calls complete keeps every
# PNG buffer alive simultaneously — for a 300-page SIP with 60 image pages that
# can easily exceed 1 GB of peak heap. Processing in batches of this size caps
# peak PNG memory to RENDER_BATCH_SIZE * ~5 MB ≈ 50 MB before buffers are freed.
RENDER_BATCH_SIZE = 10

# Retry settings for rate limit errors.
# Exponential backoff with jitter: ~5s, ~10s, ~20s, ~40s, ~80s.
# Jitter prevents concurrent retries from thundering-herding back to the API
# at the same moment after a shared rate limit window resets.
MAX_RETRIES = 5
RETRY_BASE_DELAY = 5.0  # seconds

# Program directories — global/ is the fallback when no program-specific prompt exists.
_PROGRAMS_DIR = Path(__file__).parent / "domain" / "programs"
_FIGURE_PROMPT_PATH = _PROGRAMS_DIR / "global" / "figure_extraction.txt"
_TABLE_PROMPT_PATH  = _PROGRAMS_DIR / "global" / "table_extraction.txt"
_OCR_PROMPT_PATH    = _PROGRAMS_DIR / "global" / "ocr_transcription.txt"

# Per-program prompt caches — keyed by program slug ("" = shared fallback).
_figure_prompt_cache: dict[str, str] = {}
_table_prompt_cache: dict[str, str] = {}
_ocr_prompt_cache: str | None = None


def _load_figure_prompt(program: str | None = None) -> str:
    """
    Load the figure extraction prompt for a regulatory program.

    Looks for ingestion/domain/programs/{program}/figure_extraction.txt first,
    falling back to ingestion/domain/programs/global/figure_extraction.txt for
    unknown programs or when no program is specified. Results are cached per program slug.

    Raises:
        RuntimeError: If neither the program-specific nor the shared prompt file exists.
    """
    cache_key = program or ""
    if cache_key in _figure_prompt_cache:
        return _figure_prompt_cache[cache_key]

    if program:
        program_path = _PROGRAMS_DIR / program / "figure_extraction.txt"
        if program_path.exists():
            prompt = program_path.read_text(encoding="utf-8").strip()
            logger.info("Loaded figure extraction prompt for %r from %s", program, program_path)
            _figure_prompt_cache[cache_key] = prompt
            return prompt

    if not _FIGURE_PROMPT_PATH.exists():
        raise RuntimeError(
            f"Figure extraction prompt not found: {_FIGURE_PROMPT_PATH}\n"
            "Expected at ingestion/domain/programs/global/figure_extraction.txt relative to the project root."
        )

    prompt = _FIGURE_PROMPT_PATH.read_text(encoding="utf-8").strip()
    logger.info("Loaded figure extraction prompt (global fallback) from %s", _FIGURE_PROMPT_PATH)
    _figure_prompt_cache[cache_key] = prompt
    return prompt


def _load_table_prompt(program: str | None = None) -> str:
    """
    Load the table extraction prompt for a regulatory program.

    Looks for ingestion/domain/programs/{program}/table_extraction.txt first,
    falling back to ingestion/domain/programs/global/table_extraction.txt.
    Results are cached per program slug.

    Raises:
        RuntimeError: If neither the program-specific nor the shared prompt file exists.
    """
    cache_key = program or ""
    if cache_key in _table_prompt_cache:
        return _table_prompt_cache[cache_key]

    if program:
        program_path = _PROGRAMS_DIR / program / "table_extraction.txt"
        if program_path.exists():
            prompt = program_path.read_text(encoding="utf-8").strip()
            logger.info("Loaded table extraction prompt for %r from %s", program, program_path)
            _table_prompt_cache[cache_key] = prompt
            return prompt

    if not _TABLE_PROMPT_PATH.exists():
        raise RuntimeError(
            f"Table extraction prompt not found: {_TABLE_PROMPT_PATH}\n"
            "Expected at ingestion/domain/programs/global/table_extraction.txt relative to the project root."
        )

    prompt = _TABLE_PROMPT_PATH.read_text(encoding="utf-8").strip()
    logger.info("Loaded table extraction prompt (global fallback) from %s", _TABLE_PROMPT_PATH)
    _table_prompt_cache[cache_key] = prompt
    return prompt


def _load_ocr_prompt() -> str:
    """Load the OCR transcription prompt (global only — not program-specific)."""
    global _ocr_prompt_cache
    if _ocr_prompt_cache is not None:
        return _ocr_prompt_cache
    if not _OCR_PROMPT_PATH.exists():
        raise RuntimeError(
            f"OCR transcription prompt not found: {_OCR_PROMPT_PATH}\n"
            "Expected at ingestion/domain/programs/global/ocr_transcription.txt"
        )
    _ocr_prompt_cache = _OCR_PROMPT_PATH.read_text(encoding="utf-8").strip()
    logger.info("Loaded OCR transcription prompt from %s", _OCR_PROMPT_PATH)
    return _ocr_prompt_cache


class FigureExtractor:
    """
    Extracts figure descriptions from PDF pages using Claude Vision.

    Also provides OCR fallback for scanned text pages via ocr_text_pages().

    Renders pages containing images as PNGs and sends them to Claude Haiku
    for classification and description. Returns DocumentChunk objects ready
    for embedding alongside text chunks from the Chunker.

    Usage:
        extractor = FigureExtractor()
        figure_chunks = extractor.extract_figures(pdf_path, parsed_doc)
        ocr_chunks = extractor.ocr_text_pages(pdf_path, uncovered_pages, parsed_doc)
    """

    def extract_figures(
        self,
        pdf_path: Path,
        parsed_doc: ParsedDocument,
        on_progress: "Callable[[int, int], None] | None" = None,
        program: str | None = None,
        langfuse_parent: Any = None,
    ) -> tuple[list[DocumentChunk], int]:
        """
        Extract descriptions of all data-bearing figures in the PDF.

        Args:
            pdf_path:    Path to the PDF file on disk.
            parsed_doc:  Already-parsed document, used for page metadata
                         (section titles and printed page numbers).
            on_progress: Optional callback(current, total) called after each page.
            program:     Regulatory program slug (e.g. "regional_haze", "naaqs").
                         Controls which figure extraction prompt is loaded. Falls
                         back to the shared prompt when None or unknown.

        Returns:
            Tuple of (chunks, error_count) where chunks is one DocumentChunk per
            figure (chunk_type=FIGURE_DESCRIPTION) and error_count is the number
            of vision calls that failed after retries. Returns ([], 0) if no image
            pages are found.
        """
        # Build a lookup: pdf_page_number → {section_title, doc_page_number}
        # from the blocks the parser already extracted for each page.
        page_meta = self._build_page_meta(parsed_doc)

        # Load the program-specific (or shared) figure extraction prompt once per
        # document so it is consistent across all pages — same prompt string means
        # the same Anthropic prompt cache entry fires for every page.
        figure_prompt = _load_figure_prompt(program)

        # Find pages that contain image blocks (as identified by the PDF parser).
        image_pages = sorted({
            b.page_number
            for b in parsed_doc.blocks
            if b.block_type == "image"
        })

        if not image_pages:
            logger.info(
                "No image pages found in %s — skipping figure extraction",
                pdf_path.name,
            )
            return [], 0

        logger.info(
            "Figure extraction: %d pages with images in '%s' (max %d concurrent, batch %d)",
            len(image_pages), pdf_path.name, MAX_CONCURRENT_VISION_CALLS, RENDER_BATCH_SIZE,
        )

        # results maps page_num → figures so we can sort into deterministic order.
        results: dict[int, list[dict]] = {}
        completed = 0
        error_count = 0

        def _call_vision(page_num: int, img_bytes: bytes) -> tuple[int, list[dict], bool]:
            try:
                return page_num, self._extract_page_figures(
                    img_bytes, page_num, figure_prompt,
                    langfuse_parent=langfuse_parent,
                ), False
            except Exception as exc:
                logger.warning("Figure extraction failed on page %d: %s", page_num, exc)
                return page_num, [], True

        # Process in batches: render RENDER_BATCH_SIZE pages → drain Vision calls → repeat.
        # This caps peak PNG memory to one batch rather than the entire document, avoiding
        # OOM kills on large SIPs where rendering all image pages up-front can exceed 1 GB.
        rendered: list[tuple[int, bytes]] = []
        for batch_start in range(0, len(image_pages), RENDER_BATCH_SIZE):
            batch = image_pages[batch_start:batch_start + RENDER_BATCH_SIZE]

            # ── Render batch (sequential — fitz doc object is not thread-safe) ──
            rendered = []
            with fitz.open(str(pdf_path)) as fitz_doc:
                for page_num in batch:
                    page_idx = page_num - 1
                    if page_idx >= fitz_doc.page_count:
                        continue
                    mat = fitz.Matrix(PAGE_RENDER_SCALE, PAGE_RENDER_SCALE)
                    png_bytes = fitz_doc[page_idx].get_pixmap(matrix=mat).tobytes("png")
                    rendered.append((page_num, png_bytes))

            # ── Call Vision API concurrently for this batch ──
            with ThreadPoolExecutor(max_workers=MAX_CONCURRENT_VISION_CALLS) as pool:
                futures = {
                    pool.submit(_call_vision, page_num, img_bytes): page_num
                    for page_num, img_bytes in rendered
                }
                for future in as_completed(futures):
                    page_num, figures, had_error = future.result()
                    results[page_num] = figures
                    if had_error:
                        error_count += 1
                    completed += 1
                    if on_progress:
                        on_progress(completed, len(image_pages))

        # ── Phase 3: Build chunks in page order ────────────────────────────────────
        all_figure_chunks: list[DocumentChunk] = []
        chunk_index = 0

        for page_num in sorted(results.keys()):
            meta = page_meta.get(page_num, {})
            image_entries = meta.get("image_entries", [])
            for figure in results[page_num]:
                # Match this vision chunk to the best-fitting image bbox
                # using word overlap between chunk text and nearby captions.
                page_bboxes = self._match_figure_bbox(
                    figure, image_entries, page_num,
                )
                chunk = self._make_figure_chunk(
                    figure=figure,
                    page_num=page_num,
                    doc_page_number=meta.get("doc_page_number"),
                    section_title=meta.get("section_title"),
                    parsed_doc=parsed_doc,
                    chunk_index=chunk_index,
                    page_bboxes=page_bboxes,
                )
                all_figure_chunks.append(chunk)
                chunk_index += 1

        logger.info(
            "Figure extraction complete: %d figure chunks from %d image pages (%d errors)",
            len(all_figure_chunks), len(rendered), error_count,
        )
        return all_figure_chunks, error_count

    # ── OCR fallback for scanned text pages ────────────────────────────────────

    def ocr_text_pages(
        self,
        pdf_path: Path,
        page_numbers: list[int],
        parsed_doc: ParsedDocument,
        on_progress: "Callable[[int, int], None] | None" = None,
        langfuse_parent: Any = None,
    ) -> tuple[list[DocumentChunk], int]:
        """
        Transcribe scanned text pages using Claude Vision as an OCR fallback.

        Called for pages that have image blocks but produced zero chunks from
        both text parsing and figure extraction — typically scanned letters,
        memos, or regulatory text embedded as raster images.

        Uses the same batch/concurrency pattern as extract_figures() but with
        a text transcription prompt instead of a figure extraction prompt.

        Args:
            pdf_path:     Path to the PDF file on disk.
            page_numbers: Sorted list of 1-based page numbers to OCR.
            parsed_doc:   Already-parsed document for page metadata.
            on_progress:  Optional callback(current, total) after each page.
            langfuse_parent: Optional Langfuse span for tracing.

        Returns:
            Tuple of (chunks, error_count) where chunks is one DocumentChunk
            per successfully transcribed page (chunk_type=TEXT).
        """
        if not page_numbers:
            return [], 0

        page_meta = self._build_page_meta(parsed_doc)
        ocr_prompt = _load_ocr_prompt()

        logger.info(
            "OCR fallback: %d scanned text pages in '%s'",
            len(page_numbers), pdf_path.name,
        )

        results: dict[int, str] = {}  # page_num → transcribed text
        completed = 0
        error_count = 0

        def _call_ocr(page_num: int, img_bytes: bytes) -> tuple[int, str, bool]:
            try:
                text = self._ocr_page(
                    img_bytes, page_num, ocr_prompt,
                    langfuse_parent=langfuse_parent,
                )
                return page_num, text, False
            except Exception as exc:
                logger.warning("OCR transcription failed on page %d: %s", page_num, exc)
                return page_num, "", True

        # Same batch+concurrency pattern as extract_figures
        for batch_start in range(0, len(page_numbers), RENDER_BATCH_SIZE):
            batch = page_numbers[batch_start:batch_start + RENDER_BATCH_SIZE]

            rendered: list[tuple[int, bytes]] = []
            with fitz.open(str(pdf_path)) as fitz_doc:
                for page_num in batch:
                    page_idx = page_num - 1
                    if page_idx >= fitz_doc.page_count:
                        continue
                    mat = fitz.Matrix(PAGE_RENDER_SCALE, PAGE_RENDER_SCALE)
                    png_bytes = fitz_doc[page_idx].get_pixmap(matrix=mat).tobytes("png")
                    rendered.append((page_num, png_bytes))

            with ThreadPoolExecutor(max_workers=MAX_CONCURRENT_VISION_CALLS) as pool:
                futures = {
                    pool.submit(_call_ocr, page_num, img_bytes): page_num
                    for page_num, img_bytes in rendered
                }
                for future in as_completed(futures):
                    page_num, text, had_error = future.result()
                    if text.strip():
                        results[page_num] = text
                    if had_error:
                        error_count += 1
                    completed += 1
                    if on_progress:
                        on_progress(completed, len(page_numbers))

        # Build chunks in page order
        ocr_chunks: list[DocumentChunk] = []
        for page_num in sorted(results.keys()):
            meta = page_meta.get(page_num, {})
            text = results[page_num]
            chunk_id = f"{parsed_doc.document_id}_ocr_{page_num:04d}"
            doc_page = meta.get("doc_page_number")

            ocr_chunks.append(DocumentChunk(
                text=text,
                metadata=ChunkMetadata(
                    document_id=parsed_doc.document_id,
                    document_name=parsed_doc.document_name,
                    chunk_id=chunk_id,
                    page_numbers=[page_num],
                    doc_page_numbers=[doc_page] if doc_page else None,
                    section_title=meta.get("section_title"),
                    chunk_type=ChunkType.TEXT,
                    token_count=0,
                ),
            ))

        logger.info(
            "OCR fallback complete: %d text chunks from %d pages (%d errors)",
            len(ocr_chunks), len(page_numbers), error_count,
        )
        return ocr_chunks, error_count

    def _ocr_page(
        self,
        img_bytes: bytes,
        page_num: int,
        prompt: str,
        langfuse_parent: Any = None,
    ) -> str:
        """
        Send a pre-rendered page PNG to Claude Vision for text transcription.

        Returns the raw transcribed text (not JSON). Uses Haiku for cost
        efficiency — same model as figure extraction.
        """
        img_b64 = base64.standard_b64encode(img_bytes).decode()
        model = settings.model_light

        if _is_anthropic_model(model):
            raw, usage = _call_anthropic_vision_direct(
                img_b64, prompt, model, max_tokens=4000, page_num=page_num,
                langfuse_parent=langfuse_parent, langfuse_call_type="ocr_transcription",
            )
            cost_tracker.record(usage, model=model, call_type=CALL_TYPE_OCR_TRANSCRIPTION)
            logger.info("OCR page %d: %d chars transcribed", page_num, len(raw))
            return raw

        # Non-Anthropic fallback via LiteLLM
        messages = _build_vision_call_args(img_b64, prompt, model)
        response = litellm.completion(model=model, messages=messages, max_tokens=4000)
        return response.choices[0].message.content or ""

    # ── Internal helpers ───────────────────────────────────────────────────────

    def _extract_page_figures(
        self, img_bytes: bytes, page_num: int, prompt: str | None = None,
        langfuse_parent: Any = None,
    ) -> list[dict]:
        """
        Send a pre-rendered page PNG to Claude Vision for figure extraction.

        Rendering is handled by the caller (extract_figures phase 1) so that
        this method can safely be called from multiple threads — it only does
        network I/O, which is thread-safe.

        For Anthropic models, calls the Anthropic SDK directly (bypassing
        LiteLLM) so that cache_control is preserved on the system prompt and
        prompt caching actually fires (BUG-015). For non-Anthropic models,
        falls back to LiteLLM.

        Args:
            img_bytes:       Pre-rendered page PNG bytes.
            page_num:        1-based PDF page number (for logging only).
            prompt:          Full extraction prompt. Defaults to the base figure prompt.
            langfuse_parent: Optional Langfuse span to nest generation under.

        Returns a list of figure dicts with keys: figure_label, figure_type,
        caption, description. Returns an empty list if Vision finds no
        data-bearing figures or if the JSON response cannot be parsed.
        """
        img_b64 = base64.standard_b64encode(img_bytes).decode()
        model = settings.model_light
        effective_prompt = prompt if prompt is not None else _load_figure_prompt()

        if _is_anthropic_model(model):
            raw, usage = _call_anthropic_vision_direct(
                img_b64, effective_prompt, model, max_tokens=2000, page_num=page_num,
                langfuse_parent=langfuse_parent, langfuse_call_type="figure_extraction",
            )
            cost_tracker.record(usage, model=model, call_type=CALL_TYPE_FIGURE_EXTRACTION)
            logger.info("Page %d Vision response:\n%s", page_num, raw)
            return self._parse_figure_json(raw, page_num)

        # Non-Anthropic models: LiteLLM path
        messages = _build_vision_call_args(img_b64, effective_prompt, model)

        generation = None
        if langfuse_parent:
            try:
                generation = langfuse_parent.start_observation(
                    as_type="generation",
                    name="figure_extraction",
                    model=langfuse_model_name(model),
                    input={"page_num": page_num},
                    metadata={"call_type": "figure_extraction"},
                )
            except Exception:
                logger.debug("Langfuse generation span creation failed", exc_info=True)

        for attempt in range(MAX_RETRIES):
            try:
                response = litellm.completion(model=model, max_tokens=2000, messages=messages)
                break
            except litellm.RateLimitError:
                if attempt == MAX_RETRIES - 1:
                    raise
                delay = RETRY_BASE_DELAY * (2 ** attempt) + random.uniform(0, 2)
                logger.warning(
                    "Rate limit on page %d (attempt %d/%d), retrying in %.1fs",
                    page_num, attempt + 1, MAX_RETRIES, delay,
                )
                time.sleep(delay)

        if response.usage is not None:
            cost_tracker.record(response.usage, model=model, call_type=CALL_TYPE_FIGURE_EXTRACTION)

        raw = response.choices[0].message.content or ""

        if generation:
            try:
                generation.update(
                    output={"text_length": len(raw)},
                    usage_details=build_langfuse_usage(response.usage),
                    cost_details=build_langfuse_cost(response.usage, model),
                    metadata=build_cache_metadata(response.usage),
                ).end()
            except Exception:
                logger.debug("Langfuse generation span update failed", exc_info=True)

        logger.info("Page %d Vision response:\n%s", page_num, raw)
        return self._parse_figure_json(raw, page_num)

    @staticmethod
    def _parse_figure_json(raw: str, page_num: int) -> list[dict]:
        """
        Parse the JSON array returned by Claude Vision.

        Handles both raw JSON and markdown-wrapped JSON (```json ... ```).
        Returns an empty list on any parse failure rather than raising —
        a missing figure description is better than a failed ingestion.
        """
        # Strip markdown code fences if present (Claude sometimes wraps output)
        cleaned = re.sub(r"```(?:json)?\s*", "", raw).strip().rstrip("`").strip()

        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            logger.warning(
                "Could not parse Vision JSON for page %d: %s | raw=%r",
                page_num, exc, raw[:200],
            )
            return []

        if not isinstance(parsed, list):
            logger.warning(
                "Vision response for page %d was not a JSON array", page_num
            )
            return []

        # Filter to items that have at least a description (the core content)
        valid = [
            item for item in parsed
            if isinstance(item, dict) and item.get("description")
        ]
        return valid

    @staticmethod
    def _build_page_meta(parsed_doc: ParsedDocument) -> dict[int, dict]:
        """
        Build a lookup of page_number → {section_title, doc_page_number, bboxes}.

        Uses the first block found on each page to get the section context
        and printed page number. Collects bounding boxes for image and table
        blocks so vision-extracted chunks can carry position data.
        """
        page_meta: dict[int, dict] = {}
        for block in parsed_doc.blocks:
            if block.page_number not in page_meta:
                page_meta[block.page_number] = {
                    "section_title": block.section_title,
                    "doc_page_number": block.doc_page_number,
                    "image_entries": [],  # (bbox, nearby_text) for content-based matching
                    "table_entries": [],  # (bbox, text) for content-based matching
                }
            meta = page_meta[block.page_number]
            if block.bbox:
                if block.block_type == "image":
                    # Store caption text if available; nearby text blocks will
                    # be added in a second pass below.
                    meta["image_entries"].append((
                        block.bbox,
                        block.figure_caption or "",
                    ))
                elif block.block_type == "table" and block.is_complex_table:
                    meta["table_entries"].append((block.bbox, block.text))

        # Second pass: enrich image entries with nearby text block content.
        # Text blocks adjacent to an image (within 50pt vertically) often
        # contain figure labels and captions that distinguish figures.
        for block in parsed_doc.blocks:
            if block.block_type != "text" or not block.bbox:
                continue
            meta = page_meta.get(block.page_number)
            if not meta:
                continue
            for i, (img_bbox, existing_text) in enumerate(meta["image_entries"]):
                # Check if this text block is near the image (within 50pt vertically)
                if (block.bbox[1] < img_bbox[3] + 50 and
                        block.bbox[3] > img_bbox[1] - 50):
                    enriched = (existing_text + " " + block.text).strip()
                    meta["image_entries"][i] = (img_bbox, enriched)
        return page_meta

    @staticmethod
    def _match_bbox_by_content(
        chunk_text: str,
        entries: list[tuple[tuple, str]],
        page_num: int,
    ) -> dict[str, tuple[float, float, float, float]] | None:
        """
        Match a vision chunk to its bbox using word overlap with nearby text.

        Shared logic for both figures and tables. When multiple items share a
        page, compares the chunk's text against each entry's extracted text.
        Returns the best-matching bbox, or union if no clear winner.
        """
        if not entries:
            return None
        if len(entries) == 1:
            return {str(page_num): entries[0][0]}

        chunk_words = set(re.findall(r'\w+', chunk_text.lower()))
        if not chunk_words:
            bboxes = [bbox for bbox, _ in entries]
            return {str(page_num): (
                min(b[0] for b in bboxes), min(b[1] for b in bboxes),
                max(b[2] for b in bboxes), max(b[3] for b in bboxes),
            )}

        scores: list[tuple[float, int]] = []
        for i, (_, entry_text) in enumerate(entries):
            entry_words = set(re.findall(r'\w+', entry_text.lower()))
            if not entry_words:
                scores.append((0.0, i))
                continue
            overlap = len(chunk_words & entry_words)
            score = overlap / min(len(chunk_words), len(entry_words))
            scores.append((score, i))

        scores.sort(reverse=True)
        best_score, best_idx = scores[0]

        if best_score >= 0.1 and (
            len(scores) == 1
            or scores[1][0] == 0
            or best_score / scores[1][0] >= 1.3
        ):
            return {str(page_num): entries[best_idx][0]}

        # Too close — fall back to union
        bboxes = [bbox for bbox, _ in entries]
        return {str(page_num): (
            min(b[0] for b in bboxes), min(b[1] for b in bboxes),
            max(b[2] for b in bboxes), max(b[3] for b in bboxes),
        )}

    @staticmethod
    def _match_figure_bbox(
        figure: dict,
        image_entries: list[tuple[tuple, str]],
        page_num: int,
    ) -> dict[str, tuple[float, float, float, float]] | None:
        """Match a vision-extracted figure to its image bbox."""
        chunk_text = " ".join(
            figure.get(k, "") for k in ("figure_label", "caption", "description")
            if figure.get(k)
        )
        return FigureExtractor._match_bbox_by_content(chunk_text, image_entries, page_num)

    @staticmethod
    def _make_figure_chunk(
        figure: dict,
        page_num: int,
        doc_page_number: str | None,
        section_title: str | None,
        parsed_doc: ParsedDocument,
        chunk_index: int,
        page_bboxes: dict[str, tuple[float, float, float, float]] | None = None,
    ) -> DocumentChunk:
        """
        Build a DocumentChunk from a parsed figure description dict.

        The chunk text is structured as "label. caption. description" so that
        keyword search for "Figure 3.0-1" retrieves it directly, and the
        description provides semantic embedding richness.
        """
        figure_label = figure.get("figure_label", "")
        caption = figure.get("caption", "")
        description = figure.get("description", "")

        # Build chunk text: label + caption + description, joined as sentences
        parts = []
        if figure_label:
            parts.append(figure_label)
        if caption and caption != figure_label:
            parts.append(caption)
        parts.append(description)
        text = ". ".join(p.strip().rstrip(".") for p in parts if p.strip())

        # Chunk ID encodes page and figure index to keep IDs unique and
        # human-readable for debugging.
        chunk_id = f"{parsed_doc.document_id}_fig_{page_num:04d}_{chunk_index:02d}"

        return DocumentChunk(
            text=text,
            metadata=ChunkMetadata(
                document_id=parsed_doc.document_id,
                document_name=parsed_doc.document_name,
                chunk_id=chunk_id,
                page_numbers=[page_num],
                doc_page_numbers=[doc_page_number] if doc_page_number else None,
                section_title=section_title,
                chunk_type=ChunkType.FIGURE_DESCRIPTION,
                token_count=0,  # not used for figure chunks
                has_figure=True,
                figure_caption=caption or None,
                page_bboxes=page_bboxes,
            ),
        )

    # ── Complex table extraction ───────────────────────────────────────────────

    def extract_complex_tables(
        self,
        pdf_path: Path,
        parsed_doc: ParsedDocument,
        on_progress: "Callable[[int, int], None] | None" = None,
        program: str | None = None,
        langfuse_parent: Any = None,
    ) -> tuple[list[DocumentChunk], int]:
        """
        Extract structured descriptions of complex tables using Claude Vision.

        Complex tables — those with merged/spanned cells, multi-level column
        headers, or very wide column counts — cannot be represented faithfully
        as markdown. This method renders the containing page and sends it to
        Claude Vision with a table-specific prompt, producing a chunk_type=
        TABLE_DESCRIPTION chunk whose text preserves all column relationships
        in readable inline-header format.

        Only pages that contain at least one ParsedBlock with is_complex_table=True
        are processed. Simple tables that render cleanly as markdown are left to
        the Chunker and are not processed here.

        Args:
            pdf_path:    Path to the PDF file on disk.
            parsed_doc:  Already-parsed document (source of is_complex_table flags
                         and page metadata).
            on_progress: Optional callback(current, total) called after each page.
            program:     Regulatory program slug. Controls which table extraction
                         prompt is loaded. Falls back to shared prompt when None.

        Returns:
            Tuple of (chunks, error_count) where chunks is one DocumentChunk per
            table (chunk_type=TABLE_DESCRIPTION) and error_count is the number of
            vision calls that failed after retries.
        """
        page_meta = self._build_page_meta(parsed_doc)
        table_prompt = _load_table_prompt(program)

        complex_table_pages = sorted({
            b.page_number
            for b in parsed_doc.blocks
            if b.block_type == "table" and b.is_complex_table
        })

        if not complex_table_pages:
            logger.info(
                "No complex table pages in %s — skipping table vision extraction",
                pdf_path.name,
            )
            return [], 0

        logger.info(
            "Table vision extraction: %d pages with complex tables in '%s' (max %d concurrent, batch %d)",
            len(complex_table_pages), pdf_path.name, MAX_CONCURRENT_VISION_CALLS, RENDER_BATCH_SIZE,
        )

        results: dict[int, list[dict]] = {}
        completed = 0
        error_count = 0

        def _call_vision(page_num: int, img_bytes: bytes) -> tuple[int, list[dict], bool]:
            try:
                return page_num, self._extract_page_tables(
                    img_bytes, page_num, table_prompt,
                    langfuse_parent=langfuse_parent,
                ), False
            except Exception as exc:
                logger.warning("Table vision extraction failed on page %d: %s", page_num, exc)
                return page_num, [], True

        # Process in batches to cap peak PNG memory (same pattern as extract_figures).
        rendered: list[tuple[int, bytes]] = []
        for batch_start in range(0, len(complex_table_pages), RENDER_BATCH_SIZE):
            batch = complex_table_pages[batch_start:batch_start + RENDER_BATCH_SIZE]

            # ── Render batch (sequential — fitz doc is not thread-safe) ──
            rendered = []
            with fitz.open(str(pdf_path)) as fitz_doc:
                for page_num in batch:
                    page_idx = page_num - 1
                    if page_idx >= fitz_doc.page_count:
                        continue
                    mat = fitz.Matrix(PAGE_RENDER_SCALE, PAGE_RENDER_SCALE)
                    png_bytes = fitz_doc[page_idx].get_pixmap(matrix=mat).tobytes("png")
                    rendered.append((page_num, png_bytes))

            # ── Call Vision API concurrently for this batch ──
            with ThreadPoolExecutor(max_workers=MAX_CONCURRENT_VISION_CALLS) as pool:
                futures = {
                    pool.submit(_call_vision, page_num, img_bytes): page_num
                    for page_num, img_bytes in rendered
                }
                for future in as_completed(futures):
                    page_num, tables, had_error = future.result()
                    results[page_num] = tables
                    if had_error:
                        error_count += 1
                    completed += 1
                    if on_progress:
                        on_progress(completed, len(complex_table_pages))

        # ── Phase 3: Build chunks in page order ───────────────────────────────
        all_table_chunks: list[DocumentChunk] = []
        chunk_index = 0

        for page_num in sorted(results.keys()):
            meta = page_meta.get(page_num, {})
            table_entries = meta.get("table_entries", [])
            for table in results[page_num]:
                # Match this vision chunk to the best-fitting pdfplumber bbox
                # using word overlap between the chunk text and table content.
                page_bboxes = self._match_table_bbox(
                    table, table_entries, page_num,
                )
                chunk = self._make_table_chunk(
                    table=table,
                    page_num=page_num,
                    doc_page_number=meta.get("doc_page_number"),
                    section_title=meta.get("section_title"),
                    parsed_doc=parsed_doc,
                    chunk_index=chunk_index,
                    page_bboxes=page_bboxes,
                )
                all_table_chunks.append(chunk)
                chunk_index += 1

        logger.info(
            "Table vision extraction complete: %d table chunks from %d complex-table pages (%d errors)",
            len(all_table_chunks), len(rendered), error_count,
        )
        return all_table_chunks, error_count

    def _extract_page_tables(
        self, img_bytes: bytes, page_num: int, prompt: str | None = None,
        langfuse_parent: Any = None,
    ) -> list[dict]:
        """
        Send a pre-rendered page PNG to Claude Vision for table extraction.

        Uses the table extraction prompt (data/prompts/table_extraction.txt),
        which instructs Claude to reproduce each table's data with inline column
        headers so that column relationships survive flattening to plain text.

        Rendering is handled by the caller so that this method can safely be
        called from multiple threads — it only does network I/O.

        For Anthropic models, calls the Anthropic SDK directly (bypassing
        LiteLLM) to preserve cache_control on the system prompt (BUG-015).
        For non-Anthropic models, falls back to LiteLLM.

        Args:
            img_bytes:       Pre-rendered page PNG bytes.
            page_num:        1-based PDF page number (for logging only).
            prompt:          Full extraction prompt. Defaults to the base table prompt.
            langfuse_parent: Optional Langfuse span to nest generation under.

        Returns a list of table dicts with keys: table_label, caption, data.
        Returns an empty list if Vision finds no tables or JSON parsing fails.
        """
        img_b64 = base64.standard_b64encode(img_bytes).decode()
        model = settings.model_light
        effective_prompt = prompt if prompt is not None else _load_table_prompt()

        if _is_anthropic_model(model):
            # tables can be verbose — allow more tokens than figures
            raw, usage = _call_anthropic_vision_direct(
                img_b64, effective_prompt, model, max_tokens=4000, page_num=page_num,
                langfuse_parent=langfuse_parent, langfuse_call_type="table_extraction",
            )
            cost_tracker.record(usage, model=model, call_type=CALL_TYPE_TABLE_EXTRACTION)
            logger.info("Page %d table Vision response:\n%s", page_num, raw)
            return self._parse_table_json(raw, page_num)

        # Non-Anthropic models: LiteLLM path
        messages = _build_vision_call_args(img_b64, effective_prompt, model)

        generation = None
        if langfuse_parent:
            try:
                generation = langfuse_parent.start_observation(
                    as_type="generation",
                    name="table_extraction",
                    model=langfuse_model_name(model),
                    input={"page_num": page_num},
                    metadata={"call_type": "table_extraction"},
                )
            except Exception:
                logger.debug("Langfuse generation span creation failed", exc_info=True)

        for attempt in range(MAX_RETRIES):
            try:
                response = litellm.completion(
                    model=model,
                    max_tokens=4000,  # tables can be verbose — allow more tokens than figures
                    messages=messages,
                )
                break
            except litellm.RateLimitError:
                if attempt == MAX_RETRIES - 1:
                    raise
                delay = RETRY_BASE_DELAY * (2 ** attempt) + random.uniform(0, 2)
                logger.warning(
                    "Rate limit on page %d (attempt %d/%d), retrying in %.1fs",
                    page_num, attempt + 1, MAX_RETRIES, delay,
                )
                time.sleep(delay)

        if response.usage is not None:
            cost_tracker.record(response.usage, model=model, call_type=CALL_TYPE_TABLE_EXTRACTION)

        raw = response.choices[0].message.content or ""

        if generation:
            try:
                generation.update(
                    output={"text_length": len(raw)},
                    usage_details=build_langfuse_usage(response.usage),
                    cost_details=build_langfuse_cost(response.usage, model),
                    metadata=build_cache_metadata(response.usage),
                ).end()
            except Exception:
                logger.debug("Langfuse generation span update failed", exc_info=True)

        logger.info("Page %d table Vision response:\n%s", page_num, raw)
        return self._parse_table_json(raw, page_num)

    @staticmethod
    def _parse_table_json(raw: str, page_num: int) -> list[dict]:
        """
        Parse the JSON array returned by Claude Vision for table extraction.

        Handles both raw JSON and markdown-wrapped JSON (```json ... ```).
        Filters items that have no "data" field — those are malformed responses.
        Returns an empty list on parse failure rather than raising.
        """
        cleaned = re.sub(r"```(?:json)?\s*", "", raw).strip().rstrip("`").strip()

        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            logger.warning(
                "Could not parse table Vision JSON for page %d: %s | raw=%r",
                page_num, exc, raw[:200],
            )
            return []

        if not isinstance(parsed, list):
            logger.warning(
                "Table Vision response for page %d was not a JSON array", page_num
            )
            return []

        # Filter to items that have at least a data field (the core content)
        valid = [
            item for item in parsed
            if isinstance(item, dict) and item.get("data")
        ]
        return valid

    @staticmethod
    def _match_table_bbox(
        table: dict,
        table_entries: list[tuple[tuple, str]],
        page_num: int,
    ) -> dict[str, tuple[float, float, float, float]] | None:
        """Match a vision-extracted table to its pdfplumber bbox."""
        chunk_text = " ".join(
            table.get(k, "") for k in ("table_label", "caption", "data")
            if table.get(k)
        )
        return FigureExtractor._match_bbox_by_content(chunk_text, table_entries, page_num)

    @staticmethod
    def _make_table_chunk(
        table: dict,
        page_num: int,
        doc_page_number: str | None,
        section_title: str | None,
        parsed_doc: ParsedDocument,
        chunk_index: int,
        page_bboxes: dict[str, tuple[float, float, float, float]] | None = None,
    ) -> DocumentChunk:
        """
        Build a DocumentChunk from a parsed table description dict.

        The chunk text is structured as "label. caption. data" so that keyword
        search for "Table 6.6-1" retrieves it directly, and the inline-header
        data format makes the content useful for both LLM answer generation and
        lawyer citation verification.
        """
        table_label = table.get("table_label", "")
        caption = table.get("caption", "")
        data = table.get("data", "")

        parts = []
        if table_label:
            parts.append(table_label)
        if caption and caption != table_label:
            parts.append(caption)
        parts.append(data)
        text = ". ".join(p.strip().rstrip(".") for p in parts if p.strip())

        # Chunk ID encodes page and table index for uniqueness and debuggability.
        chunk_id = f"{parsed_doc.document_id}_tbl_{page_num:04d}_{chunk_index:02d}"

        return DocumentChunk(
            text=text,
            metadata=ChunkMetadata(
                document_id=parsed_doc.document_id,
                document_name=parsed_doc.document_name,
                chunk_id=chunk_id,
                page_numbers=[page_num],
                doc_page_numbers=[doc_page_number] if doc_page_number else None,
                section_title=section_title,
                chunk_type=ChunkType.TABLE_DESCRIPTION,
                token_count=0,  # not used for vision-extracted chunks
                has_figure=False,
                page_bboxes=page_bboxes,
            ),
        )
