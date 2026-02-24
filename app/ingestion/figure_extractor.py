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
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import fitz  # PyMuPDF
import litellm

from app.config import settings
from app.models.schemas import (
    ChunkMetadata,
    ChunkType,
    DocumentChunk,
    ParsedDocument,
)

logger = logging.getLogger(__name__)

# Render pages at 2x resolution for better Vision accuracy.
# 1x (72 DPI) is often too small for Claude to read axis labels clearly.
PAGE_RENDER_SCALE = 2.0

# Max concurrent Vision API calls. Anthropic's default tier limits concurrent
# connections — 5 stays comfortably within that limit while still giving a
# meaningful speedup over sequential processing.
MAX_CONCURRENT_VISION_CALLS = 5

# Retry settings for rate limit errors. Exponential backoff: 2s, 4s, 8s.
MAX_RETRIES = 3
RETRY_BASE_DELAY = 2.0  # seconds

# Path to the figure extraction prompt text file.
# Keeping prompts in files (not hardcoded strings) makes them easy to edit
# without touching code — same pattern as the system prompt.
_FIGURE_PROMPT_PATH = Path(__file__).parent.parent.parent / "data" / "prompts" / "figure_extraction.txt"

# Module-level cache — loaded once on first use.
_figure_extraction_prompt: str | None = None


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
        messages = [{
            "role": "user",
            "content": [
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/png;base64,{img_b64}"},
                },
                {"type": "text", "text": _load_figure_prompt()},
            ],
        }]

        for attempt in range(MAX_RETRIES):
            try:
                response = litellm.completion(
                    model=settings.model_light,
                    max_tokens=2000,
                    messages=messages,
                )
                break
            except litellm.RateLimitError:
                if attempt == MAX_RETRIES - 1:
                    raise
                delay = RETRY_BASE_DELAY * (2 ** attempt)
                logger.warning(
                    "Rate limit on page %d (attempt %d/%d), retrying in %.0fs",
                    page_num, attempt + 1, MAX_RETRIES, delay,
                )
                time.sleep(delay)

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
