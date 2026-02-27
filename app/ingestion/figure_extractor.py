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

import fitz  # PyMuPDF
import litellm

from app.config import settings
from app.cost import cost_tracker
from app.cost.tracker import CALL_TYPE_FIGURE_EXTRACTION, CALL_TYPE_TABLE_EXTRACTION
from app.models.schemas import (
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


def _is_anthropic_model(model: str) -> bool:
    """Return True if the model string is an Anthropic-hosted model.

    Mirrors the same helper in app/query/llm.py — kept local so the ingestion
    layer does not depend on query internals. Both functions must stay in sync.
    """
    return model.startswith("anthropic/") or model.startswith("claude-")


def _build_vision_call_args(
    img_b64: str, prompt: str, model: str
) -> tuple[list[dict], dict | None]:
    """Build (messages, extra_body) kwargs for a vision extraction API call.

    For Anthropic models: the extraction prompt goes into extra_body as a
    structured system content block with cache_control, bypassing LiteLLM's
    message-translation layer. When the prompt is embedded in the messages list,
    LiteLLM's translate_system_message() silently strips cache_control for vision
    API calls, preventing the prompt from being cached across page requests
    (see BUG-012). Injecting the system via extra_body places it directly into
    the final HTTP request body after all LiteLLM transformation has occurred.

    For non-Anthropic models: system is a plain string in the messages list;
    extra_body is None.

    Args:
        img_b64: Base64-encoded PNG bytes for the page image.
        prompt:  Extraction instruction text loaded from the prompt file.
        model:   Full LiteLLM model identifier (e.g. "anthropic/claude-haiku-4-5").

    Returns:
        (messages, extra_body) — unpack and pass both to litellm.completion().
        extra_body is None for non-Anthropic models.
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
        # System with cache_control goes via extra_body so LiteLLM's message
        # translation cannot strip the cache_control field (see BUG-012).
        return (
            [user_message],
            {
                "system": [
                    {"type": "text", "text": prompt, "cache_control": _CACHE_CONTROL_5M}
                ]
            },
        )
    else:
        return (
            [
                {"role": "system", "content": prompt},
                user_message,
            ],
            None,
        )


# Render pages at 2x resolution for better Vision accuracy.
# 1x (72 DPI) is often too small for Claude to read axis labels clearly.
PAGE_RENDER_SCALE = 2.0

# Max concurrent Vision API calls. Each page is a high-resolution PNG, so
# 5 concurrent calls rapidly exhausts the Anthropic tokens-per-minute limit.
# 2 concurrent calls still gives meaningful speedup while staying within limits.
MAX_CONCURRENT_VISION_CALLS = 2

# Retry settings for rate limit errors.
# Exponential backoff with jitter: ~5s, ~10s, ~20s, ~40s, ~80s.
# Jitter prevents concurrent retries from thundering-herding back to the API
# at the same moment after a shared rate limit window resets.
MAX_RETRIES = 5
RETRY_BASE_DELAY = 5.0  # seconds

# Paths to prompt text files.
# Keeping prompts in files (not hardcoded strings) makes them easy to edit
# without touching code — same pattern as the system prompt.
_FIGURE_PROMPT_PATH = Path(__file__).parent.parent.parent / "data" / "prompts" / "figure_extraction.txt"
_TABLE_PROMPT_PATH  = Path(__file__).parent.parent.parent / "data" / "prompts" / "table_extraction.txt"

# Module-level caches — loaded once on first use.
_figure_extraction_prompt: str | None = None
_table_extraction_prompt: str | None = None


def _load_figure_prompt() -> str:
    """
    Load the figure extraction prompt from data/prompts/figure_extraction.txt.

    Cached at module level after first load so file I/O happens once per
    process, consistent with the system prompt loading pattern.

    Raises:
        RuntimeError: If the prompt file is missing or unreadable.
    """
    global _figure_extraction_prompt
    if _figure_extraction_prompt is not None:
        return _figure_extraction_prompt

    if not _FIGURE_PROMPT_PATH.exists():
        raise RuntimeError(
            f"Figure extraction prompt not found: {_FIGURE_PROMPT_PATH}\n"
            "Expected at data/prompts/figure_extraction.txt relative to the project root."
        )

    _figure_extraction_prompt = _FIGURE_PROMPT_PATH.read_text(encoding="utf-8").strip()
    logger.info("Loaded figure extraction prompt from %s", _FIGURE_PROMPT_PATH)
    return _figure_extraction_prompt


def _load_table_prompt() -> str:
    """
    Load the table extraction prompt from data/prompts/table_extraction.txt.

    Cached at module level after first load so file I/O happens once per
    process, consistent with the figure prompt loading pattern.

    Raises:
        RuntimeError: If the prompt file is missing or unreadable.
    """
    global _table_extraction_prompt
    if _table_extraction_prompt is not None:
        return _table_extraction_prompt

    if not _TABLE_PROMPT_PATH.exists():
        raise RuntimeError(
            f"Table extraction prompt not found: {_TABLE_PROMPT_PATH}\n"
            "Expected at data/prompts/table_extraction.txt relative to the project root."
        )

    _table_extraction_prompt = _TABLE_PROMPT_PATH.read_text(encoding="utf-8").strip()
    logger.info("Loaded table extraction prompt from %s", _TABLE_PROMPT_PATH)
    return _table_extraction_prompt


class FigureExtractor:
    """
    Extracts figure descriptions from PDF pages using Claude Vision.

    Renders pages containing images as PNGs and sends them to Claude Haiku
    for classification and description. Returns DocumentChunk objects ready
    for embedding alongside text chunks from the Chunker.

    Usage:
        extractor = FigureExtractor()
        figure_chunks = extractor.extract_figures(pdf_path, parsed_doc)
    """

    def extract_figures(
        self,
        pdf_path: Path,
        parsed_doc: ParsedDocument,
        on_progress: "Callable[[int, int], None] | None" = None,
    ) -> list[DocumentChunk]:
        """
        Extract descriptions of all data-bearing figures in the PDF.

        Args:
            pdf_path:    Path to the PDF file on disk.
            parsed_doc:  Already-parsed document, used for page metadata
                         (section titles and printed page numbers).
            on_progress: Optional callback(current, total) called after each page.

        Returns:
            One DocumentChunk per figure with chunk_type=FIGURE_DESCRIPTION.
            Returns an empty list if no image pages are found or if Vision
            extraction fails on all pages.
        """
        # Build a lookup: pdf_page_number → {section_title, doc_page_number}
        # from the blocks the parser already extracted for each page.
        page_meta = self._build_page_meta(parsed_doc)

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
            return []

        logger.info(
            "Figure extraction: %d pages with images in '%s' (max %d concurrent)",
            len(image_pages), pdf_path.name, MAX_CONCURRENT_VISION_CALLS,
        )

        # ── Phase 1: Render pages (sequential — fitz doc object is not thread-safe) ──
        rendered: list[tuple[int, bytes]] = []  # (page_num, png_bytes)
        with fitz.open(str(pdf_path)) as fitz_doc:
            for page_num in image_pages:
                page_idx = page_num - 1
                if page_idx >= fitz_doc.page_count:
                    continue
                mat = fitz.Matrix(PAGE_RENDER_SCALE, PAGE_RENDER_SCALE)
                png_bytes = fitz_doc[page_idx].get_pixmap(matrix=mat).tobytes("png")
                rendered.append((page_num, png_bytes))

        # ── Phase 2: Call Vision API concurrently ──────────────────────────────────
        # results maps page_num → figures so we can sort into deterministic order.
        results: dict[int, list[dict]] = {}
        completed = 0

        def _call_vision(page_num: int, img_bytes: bytes) -> tuple[int, list[dict]]:
            try:
                return page_num, self._extract_page_figures(img_bytes, page_num)
            except Exception as exc:
                logger.warning("Figure extraction failed on page %d: %s", page_num, exc)
                return page_num, []

        with ThreadPoolExecutor(max_workers=MAX_CONCURRENT_VISION_CALLS) as pool:
            futures = {
                pool.submit(_call_vision, page_num, img_bytes): page_num
                for page_num, img_bytes in rendered
            }
            for future in as_completed(futures):
                page_num, figures = future.result()
                results[page_num] = figures
                completed += 1
                if on_progress:
                    on_progress(completed, len(rendered))

        # ── Phase 3: Build chunks in page order ────────────────────────────────────
        all_figure_chunks: list[DocumentChunk] = []
        chunk_index = 0

        for page_num in sorted(results.keys()):
            meta = page_meta.get(page_num, {})
            for figure in results[page_num]:
                chunk = self._make_figure_chunk(
                    figure=figure,
                    page_num=page_num,
                    doc_page_number=meta.get("doc_page_number"),
                    section_title=meta.get("section_title"),
                    parsed_doc=parsed_doc,
                    chunk_index=chunk_index,
                )
                all_figure_chunks.append(chunk)
                chunk_index += 1

        logger.info(
            "Figure extraction complete: %d figure chunks from %d image pages",
            len(all_figure_chunks), len(rendered),
        )
        return all_figure_chunks

    # ── Internal helpers ───────────────────────────────────────────────────────

    def _extract_page_figures(self, img_bytes: bytes, page_num: int) -> list[dict]:
        """
        Send a pre-rendered page PNG to Claude Vision for figure extraction.

        Rendering is handled by the caller (extract_figures phase 1) so that
        this method can safely be called from multiple threads — it only does
        network I/O (the litellm API call), which is thread-safe.

        Returns a list of figure dicts with keys: figure_label, figure_type,
        caption, description. Returns an empty list if Vision finds no
        data-bearing figures or if the JSON response cannot be parsed.
        """
        img_b64 = base64.standard_b64encode(img_bytes).decode()
        messages, extra_body = _build_vision_call_args(
            img_b64, _load_figure_prompt(), settings.model_light
        )

        for attempt in range(MAX_RETRIES):
            try:
                response = litellm.completion(
                    model=settings.model_light,
                    max_tokens=2000,
                    messages=messages,
                    extra_body=extra_body,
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
            cost_tracker.record(
                response.usage,
                model=settings.model_light,
                call_type=CALL_TYPE_FIGURE_EXTRACTION,
            )

        raw = response.choices[0].message.content or ""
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
        Build a lookup of page_number → {section_title, doc_page_number}.

        Uses the first block found on each page to get the section context
        and printed page number. This gives figure chunks the same contextual
        metadata that text chunks on that page carry.
        """
        page_meta: dict[int, dict] = {}
        for block in parsed_doc.blocks:
            if block.page_number not in page_meta:
                page_meta[block.page_number] = {
                    "section_title": block.section_title,
                    "doc_page_number": block.doc_page_number,
                }
        return page_meta

    @staticmethod
    def _make_figure_chunk(
        figure: dict,
        page_num: int,
        doc_page_number: str | None,
        section_title: str | None,
        parsed_doc: ParsedDocument,
        chunk_index: int,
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
            ),
        )

    # ── Complex table extraction ───────────────────────────────────────────────

    def extract_complex_tables(
        self,
        pdf_path: Path,
        parsed_doc: ParsedDocument,
        on_progress: "Callable[[int, int], None] | None" = None,
    ) -> list[DocumentChunk]:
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

        Returns:
            One DocumentChunk per table (chunk_type=TABLE_DESCRIPTION).
            Returns an empty list if no complex table pages are found.
        """
        page_meta = self._build_page_meta(parsed_doc)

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
            return []

        logger.info(
            "Table vision extraction: %d pages with complex tables in '%s' (max %d concurrent)",
            len(complex_table_pages), pdf_path.name, MAX_CONCURRENT_VISION_CALLS,
        )

        # ── Phase 1: Render pages (sequential — fitz doc is not thread-safe) ──
        rendered: list[tuple[int, bytes]] = []
        with fitz.open(str(pdf_path)) as fitz_doc:
            for page_num in complex_table_pages:
                page_idx = page_num - 1
                if page_idx >= fitz_doc.page_count:
                    continue
                mat = fitz.Matrix(PAGE_RENDER_SCALE, PAGE_RENDER_SCALE)
                png_bytes = fitz_doc[page_idx].get_pixmap(matrix=mat).tobytes("png")
                rendered.append((page_num, png_bytes))

        # ── Phase 2: Call Vision API concurrently ─────────────────────────────
        results: dict[int, list[dict]] = {}
        completed = 0

        def _call_vision(page_num: int, img_bytes: bytes) -> tuple[int, list[dict]]:
            try:
                return page_num, self._extract_page_tables(img_bytes, page_num)
            except Exception as exc:
                logger.warning("Table vision extraction failed on page %d: %s", page_num, exc)
                return page_num, []

        with ThreadPoolExecutor(max_workers=MAX_CONCURRENT_VISION_CALLS) as pool:
            futures = {
                pool.submit(_call_vision, page_num, img_bytes): page_num
                for page_num, img_bytes in rendered
            }
            for future in as_completed(futures):
                page_num, tables = future.result()
                results[page_num] = tables
                completed += 1
                if on_progress:
                    on_progress(completed, len(rendered))

        # ── Phase 3: Build chunks in page order ───────────────────────────────
        all_table_chunks: list[DocumentChunk] = []
        chunk_index = 0

        for page_num in sorted(results.keys()):
            meta = page_meta.get(page_num, {})
            for table in results[page_num]:
                chunk = self._make_table_chunk(
                    table=table,
                    page_num=page_num,
                    doc_page_number=meta.get("doc_page_number"),
                    section_title=meta.get("section_title"),
                    parsed_doc=parsed_doc,
                    chunk_index=chunk_index,
                )
                all_table_chunks.append(chunk)
                chunk_index += 1

        logger.info(
            "Table vision extraction complete: %d table chunks from %d complex-table pages",
            len(all_table_chunks), len(rendered),
        )
        return all_table_chunks

    def _extract_page_tables(self, img_bytes: bytes, page_num: int) -> list[dict]:
        """
        Send a pre-rendered page PNG to Claude Vision for table extraction.

        Uses the table extraction prompt (data/prompts/table_extraction.txt),
        which instructs Claude to reproduce each table's data with inline column
        headers so that column relationships survive flattening to plain text.

        Rendering is handled by the caller so that this method can safely be
        called from multiple threads — it only does network I/O.

        Returns a list of table dicts with keys: table_label, caption, data.
        Returns an empty list if Vision finds no tables or JSON parsing fails.
        """
        img_b64 = base64.standard_b64encode(img_bytes).decode()
        messages, extra_body = _build_vision_call_args(
            img_b64, _load_table_prompt(), settings.model_light
        )

        for attempt in range(MAX_RETRIES):
            try:
                response = litellm.completion(
                    model=settings.model_light,
                    max_tokens=4000,  # tables can be verbose — allow more tokens than figures
                    messages=messages,
                    extra_body=extra_body,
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
            cost_tracker.record(
                response.usage,
                model=settings.model_light,
                call_type=CALL_TYPE_TABLE_EXTRACTION,
            )

        raw = response.choices[0].message.content or ""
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
    def _make_table_chunk(
        table: dict,
        page_num: int,
        doc_page_number: str | None,
        section_title: str | None,
        parsed_doc: ParsedDocument,
        chunk_index: int,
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
            ),
        )
