"""
PDF parsing module.

Responsibilities:
- Extract text from each page with page number tracking (1-indexed)
- Identify section titles using the embedded PDF table of contents (TOC) when available
- Fall back to document-relative font analysis for documents without a TOC (e.g. appendices)
- Extract tables using pdfplumber (more accurate than PyMuPDF for table structure)
- Detect image blocks and extract their captions from surrounding text
- Return a ParsedDocument with a flat list of ParsedBlocks ready for chunking

Why two libraries?
- PyMuPDF (fitz): Fast, excellent for text extraction, block-level structure,
  font metadata, and TOC extraction.
- pdfplumber: Purpose-built for table extraction — handles merged cells and
  multi-line table content better than PyMuPDF's table detection.

Why dynamic font thresholds?
- Font sizes vary across agencies and document types. A hardcoded threshold
  that works for the main SIP will break on appendices from a different author.
- Instead, we analyze each document's own font distribution: body text is the
  modal (most frequent) size, and headers are anything meaningfully larger and bold.
"""

import json
import logging
import os
import random
import re
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path

import fitz  # PyMuPDF
import litellm
import pdfplumber

from typing import Any

from shared.config import settings
from shared.cost import cost_tracker
from shared.cost.tracker import (
    CALL_TYPE_ABBREVIATION_EXTRACTION,
    CALL_TYPE_TOC_EXTRACTION,
)
from shared.models.schemas import ParsedBlock, ParsedDocument
from shared.observability import build_langfuse_usage, build_langfuse_cost, build_cache_metadata, langfuse_model_name

logger = logging.getLogger(__name__)

# How much larger than body text a span must be (relatively) to be a header candidate.
# 1.15 = 15% larger. Combined with bold detection, this avoids false positives.
HEADER_SIZE_RATIO = 1.15

# Font flags bit for bold text in PyMuPDF
BOLD_FLAG = 1 << 4

# Pages to sample when computing the document's font size distribution.
# Sampling is faster than scanning the full document; 20 pages is enough to
# get a stable modal body text size.
FONT_SAMPLE_PAGES = 20

# TOC entry titles that are structural artifacts, not meaningful section names.
# "Blank Page" appears in some SIPs as a TOC entry for separator pages between chapters.
# Blocks under these entries are assigned section_title=None and handled by the flat path.
MEANINGLESS_TOC_TITLES: frozenset[str] = frozenset({"blank page"})

# Minimum fraction of pages that must have embedded TOC entries for the TOC to be
# considered useful. A PDF with 2 entries for 55 pages (3.6%) has a useless TOC that
# suppresses in-page header detection and produces wrong section titles throughout.
# See BUG-031.
MIN_TOC_COVERAGE = 0.10

# LLM retry settings (same pattern as EntityExtractor / FigureExtractor).
_MAX_RETRIES = 3
_RETRY_BASE_DELAY = 5.0
_CACHE_CONTROL_5M: dict = {"type": "ephemeral"}

# ── LLM prompts for TOC and abbreviation extraction ──────────────────────────

_TOC_EXTRACTION_PROMPT = """\
You are a document structure extractor. Given the text of a Table of Contents \
from a government regulatory document, extract every section entry as structured JSON.

Rules:
- Extract the section title, its page number, and its nesting level
- Page numbers are the document's printed page numbers (as shown in the TOC), \
not PDF page numbers
- Include all levels of headings (chapters, sections, subsections)
- Preserve the exact title text as printed (including section numbers like \
"1." or "3.1" or "Chapter 4")
- Assign level based on visual indentation or numbering depth: \
top-level chapters/sections = 1, subsections = 2, sub-subsections = 3
- Skip entries that are just "List of Tables", "List of Figures", \
"List of Appendices", "Table of Contents" themselves, or "Blank Page"
- If a page number is missing or unclear for an entry, omit that entry
- Return ONLY a valid JSON array — no explanation text

Return format:
[
  {"title": "Executive Summary", "page_number": 3, "level": 1},
  {"title": "1. Visibility", "page_number": 5, "level": 1},
  {"title": "1.1 Background", "page_number": 6, "level": 2}
]"""

_ABBREVIATION_EXTRACTION_PROMPT = """\
You are a document abbreviation extractor for government regulatory documents.

Given text from an abbreviation or acronym section, extract every abbreviation \
and its definition as structured JSON.

Rules:
- Extract the abbreviation/acronym exactly as written (preserve case: "SO2", \
"NOx", "PM2.5", "BART")
- Extract the full definition/expansion
- Skip column headers like "Abbreviation", "Definition", "Term", "Meaning"
- Skip entries that are clearly not abbreviations (full sentences, page numbers, \
section references)
- If the text is in table format, extract from both columns
- If the text is in a list format (one per line), extract each line
- Return ONLY a valid JSON array — no explanation text

Return format:
[
  {"abbreviation": "BART", "definition": "Best Available Retrofit Technology"},
  {"abbreviation": "SO2", "definition": "Sulfur Dioxide"}
]"""

# pdfplumber table detection settings.
# "lines" strategy works well for PDFs with explicit ruling lines in tables,
# which is standard in regulatory documents.
TABLE_SETTINGS = {
    "vertical_strategy": "lines",
    "horizontal_strategy": "lines",
}


class PDFParser:
    """
    Parses a PDF file into a structured list of content blocks.

    Usage:
        parser = PDFParser()
        doc = parser.parse(Path("file.pdf"), document_id="abc123", document_name="Appendix C")
    """

    def __init__(self) -> None:
        self._model = settings.model_light
        # LiteLLM reads ANTHROPIC_API_KEY from os.environ. pydantic-settings
        # loads .env into Python attributes but does NOT export to os.environ.
        if settings.anthropic_api_key:
            os.environ["ANTHROPIC_API_KEY"] = settings.anthropic_api_key

    def parse(
        self,
        pdf_path: Path,
        document_id: str,
        document_name: str,
        on_page_progress: Callable[[int, int], None] | None = None,
        langfuse_parent: Any = None,
    ) -> ParsedDocument:
        """
        Parse a PDF file into a ParsedDocument.

        Args:
            pdf_path: Path to the PDF file.
            document_id: Unique identifier for this document (assigned by the caller).
            document_name: Human-readable name used in citations, e.g. "Appendix C".

        Returns:
            ParsedDocument containing all extracted blocks in page order.
        """
        pdf_path = Path(pdf_path)
        if not pdf_path.exists():
            raise FileNotFoundError(f"PDF not found: {pdf_path}")

        file_size_mb = pdf_path.stat().st_size / (1024 * 1024)
        logger.info("Parsing PDF: %s (%.1f MB, id=%s)", pdf_path.name, file_size_mb, document_id)

        logger.info("Opening PDF with PyMuPDF…")
        with fitz.open(str(pdf_path)) as fitz_doc:
            page_count = fitz_doc.page_count
            logger.info("PDF opened: %d pages", page_count)

            # Determine section structure from embedded PDF TOC if available.
            # If the embedded TOC is missing or has too few entries to be useful
            # (< 10% page coverage, see BUG-031), try LLM-based extraction from
            # the text-based "Table of Contents" page instead.
            section_map, structured_toc = self._build_section_map(fitz_doc)
            toc_coverage = len(section_map) / page_count if page_count > 0 else 0
            use_toc = toc_coverage >= MIN_TOC_COVERAGE

            if not use_toc and section_map:
                logger.info(
                    "Embedded TOC has only %d entries for %d pages (%.1f%% coverage) "
                    "— too sparse, attempting LLM TOC extraction",
                    len(section_map), page_count, toc_coverage * 100,
                )
                section_map = {}  # discard useless TOC
                structured_toc = []

            if not use_toc:
                llm_section_map, llm_structured_toc = self._extract_toc_with_llm(fitz_doc, langfuse_parent=langfuse_parent)
                if llm_section_map:
                    section_map = llm_section_map
                    structured_toc = llm_structured_toc
                    use_toc = True
                    logger.info("LLM TOC extraction succeeded: %d entries", len(section_map))
                else:
                    logger.info("No TOC available — falling back to font-based header detection")

            if use_toc:
                logger.info("TOC: %d entries", len(section_map))


            # Compute body text size from font distribution (used for header detection)
            body_text_size = self._detect_body_text_size(fitz_doc)
            header_min_size = body_text_size * HEADER_SIZE_RATIO
            logger.info(
                f"Font analysis: body={body_text_size:.1f}pt, "
                f"header threshold={header_min_size:.1f}pt"
            )

            logger.info("Opening PDF with pdfplumber for table extraction…")
            with pdfplumber.open(str(pdf_path)) as plumber_doc:
                logger.info("pdfplumber ready — starting page-by-page extraction")
                all_blocks: list[ParsedBlock] = []
                # Track current section as we walk through pages —
                # TOC sections are page-anchored, so we update as we go
                current_section: str | None = None

                # Log every 25 pages for large docs, every 10 for small docs.
                # A 3000-page SIP at 100-page intervals means many minutes of silence;
                # 25-page intervals keep the terminal active every ~30-60 seconds.
                log_interval = 10 if page_count <= 200 else 25

                for page_idx in range(page_count):
                    page_number = page_idx + 1  # 1-indexed throughout

                    if page_number == 1 or page_number % log_interval == 0:
                        logger.info(
                            "Parsing page %d / %d (%.0f%%)",
                            page_number, page_count, 100 * page_number / page_count,
                        )
                        if on_page_progress:
                            on_page_progress(page_number, page_count)

                    # Update section from TOC if this page starts a new section
                    if use_toc and page_number in section_map:
                        current_section = section_map[page_number]

                    fitz_page = fitz_doc[page_idx]
                    plumber_page = plumber_doc.pages[page_idx]

                    page_blocks, updated_section, doc_page_number = self._parse_page(
                        fitz_page=fitz_page,
                        plumber_page=plumber_page,
                        page_number=page_number,
                        section_title=current_section,
                        header_min_size=header_min_size,
                        use_toc=use_toc,
                    )

                    # Stamp the printed page number onto every block from this page.
                    # doc_page_number is None for unnumbered pages (front matter, TOC).
                    for block in page_blocks:
                        block.doc_page_number = doc_page_number

                    all_blocks.extend(page_blocks)

                    # In-page header detection may have found a new section title
                    # (used when TOC is absent, or to capture sub-sections not in TOC)
                    if updated_section is not None:
                        current_section = updated_section

        logger.info(
            f"Parsed {page_count} pages → {len(all_blocks)} blocks "
            f"({sum(1 for b in all_blocks if b.block_type == 'table')} tables, "
            f"{sum(1 for b in all_blocks if b.block_type == 'image')} images)"
        )

        abbreviations = self._extract_abbreviations(all_blocks, langfuse_parent=langfuse_parent)
        logger.info("Extracted %d abbreviations", len(abbreviations))

        table_count = sum(1 for b in all_blocks if b.block_type == "table")
        return ParsedDocument(
            document_id=document_id,
            filename=pdf_path.name,
            document_name=document_name,
            page_count=page_count,
            blocks=all_blocks,
            abbreviations=abbreviations,
            has_toc=use_toc,
            table_count=table_count,
            toc=structured_toc,
        )

    # ── Abbreviation extraction ───────────────────────────────────────────────

    # Matches a standalone abbreviation section heading within a space-joined block.
    # _extract_block_text always returns text with lines joined by spaces (no newlines),
    # so we search for the heading as a phrase followed by at least one space rather
    # than as a newline-delimited section. Used by _extract_abbreviations to find
    # abbreviation content embedded mid-block (e.g. when a two-column PDF layout
    # collapses the list-of-figures column and the abbreviation column into one fitz
    # text block, so the heading appears mid-block rather than at the start).
    _ABBREV_HEADING_RE = re.compile(
        r"\b(Acronyms?(?:\s+and\s+Abbreviations?)?|Abbreviations?\s+and\s+Acronyms?|List\s+of\s+Acronyms?)\s+",
        re.IGNORECASE,
    )

    def _extract_abbreviations(
        self, blocks: list[ParsedBlock], langfuse_parent: Any = None,
    ) -> dict[str, str]:
        """
        Extract document-specific abbreviations from front-matter sections.

        Primary path: identify candidate blocks containing abbreviation content,
        send their text to Haiku for structured extraction.

        Fallback: if the LLM is unavailable or returns no results, fall back
        to the heuristic strategies (separator-based, leading-number, etc.).
        """
        candidate_blocks = self._find_abbreviation_blocks(blocks)
        if not candidate_blocks:
            return {}

        # Primary path: LLM extraction
        candidate_text = self._prepare_abbreviation_text(candidate_blocks)
        llm_result = self._extract_abbreviations_with_llm(candidate_text, langfuse_parent=langfuse_parent)
        if llm_result:
            logger.info("LLM abbreviation extraction: %d entries", len(llm_result))
            return llm_result

        # Fallback: heuristic extraction
        logger.info("Falling back to heuristic abbreviation extraction")
        return self._extract_abbreviations_heuristic(candidate_blocks)

    def _find_abbreviation_blocks(self, blocks: list[ParsedBlock]) -> list[ParsedBlock]:
        """
        Identify blocks that contain abbreviation/acronym content.

        Uses three detection paths:
        1. section_title contains "abbreviation" or "acronym"
        2. TABLE block first line contains the keyword
        3. TEXT block has a standalone abbreviation heading (mid-block)
        """
        candidates: list[ParsedBlock] = []
        for block in blocks:
            title = (block.section_title or "").lower()
            first_line = block.text.split("\n")[0].lower() if block.block_type == "table" else ""
            is_abbrev_block = (
                "abbreviation" in title or "acronym" in title
                or "abbreviation" in first_line or "acronym" in first_line
            )

            if not is_abbrev_block and block.block_type == "text":
                if self._ABBREV_HEADING_RE.search(block.text):
                    is_abbrev_block = True

            if is_abbrev_block:
                candidates.append(block)
        return candidates

    @staticmethod
    def _prepare_abbreviation_text(blocks: list[ParsedBlock]) -> str:
        """Concatenate candidate abbreviation blocks with page markers for LLM."""
        parts: list[str] = []
        for block in blocks:
            parts.append(f"[Page {block.page_number}]\n{block.text}")
        return "\n\n".join(parts)

    def _extract_abbreviations_with_llm(
        self, text: str, langfuse_parent: Any = None,
    ) -> dict[str, str]:
        """
        Send abbreviation section text to Haiku for structured extraction.

        Returns dict of abbreviation → definition, or empty dict on failure.
        """
        if not text.strip():
            return {}

        messages = [
            {
                "role": "system",
                "content": [{
                    "type": "text",
                    "text": _ABBREVIATION_EXTRACTION_PROMPT,
                    "cache_control": _CACHE_CONTROL_5M,
                }],
            },
            {
                "role": "user",
                "content": f"Extract abbreviations from this text:\n\n{text}",
            },
        ]

        try:
            response = self._call_llm_with_retry(
                messages, max_tokens=4000,
                langfuse_parent=langfuse_parent, langfuse_span_name="abbreviation_extraction",
            )
        except Exception as exc:
            logger.warning("LLM abbreviation extraction failed: %s: %s", type(exc).__name__, exc)
            return {}

        if response.usage:
            cost_tracker.record(
                response.usage,
                model=self._model,
                call_type=CALL_TYPE_ABBREVIATION_EXTRACTION,
            )

        content = response.choices[0].message.content or ""
        entries = self._parse_json_array(content, "abbreviations")

        result: dict[str, str] = {}
        for entry in entries:
            abbrev = entry.get("abbreviation", "").strip()
            defn = entry.get("definition", "").strip()
            if abbrev and defn:
                result[abbrev] = defn
        return result

    def _extract_abbreviations_heuristic(
        self, candidate_blocks: list[ParsedBlock]
    ) -> dict[str, str]:
        """
        Heuristic abbreviation extraction — fallback when LLM is unavailable.

        Preserves the original multi-strategy parsing logic.
        """
        result: dict[str, str] = {}
        for block in candidate_blocks:
            if block.block_type == "table":
                self._parse_table_abbreviations(block.text, result)
            else:
                heading_match = self._ABBREV_HEADING_RE.search(block.text)
                if heading_match:
                    self._parse_text_abbreviations(block.text[heading_match.end():], result)
                else:
                    self._parse_text_abbreviations(block.text, result)
        return result

    @staticmethod
    def _parse_table_abbreviations(markdown_text: str, result: dict[str, str]) -> None:
        """
        Parse abbreviation key-value pairs from a Markdown table block.

        Iterates lines produced by _rows_to_markdown(), skips the header and
        separator rows, then splits each data row on "|" to extract the first
        two columns as abbreviation and definition. Rows whose first column
        looks like a column header (e.g. "Abbreviation") are skipped.

        Mutates result in place.
        """
        for line in markdown_text.splitlines():
            line = line.strip()
            if not line.startswith("|"):
                continue
            # Skip separator rows like "| --- | --- |"
            if re.match(r"^\|[\s\-|]+\|$", line):
                continue
            parts = [p.strip() for p in line.strip("|").split("|")]
            if len(parts) < 2:
                continue
            abbrev, definition = parts[0].strip(), parts[1].strip()
            if not abbrev or not definition:
                continue
            # Skip column header rows (e.g. "Abbreviation", "Acronym", "Term")
            if abbrev.lower() in {"abbreviation", "acronym", "term", "symbol"}:
                continue
            result[abbrev] = definition

    @staticmethod
    def _parse_text_abbreviations(text: str, result: dict[str, str]) -> None:
        """
        Parse abbreviation key-value pairs from a plain text block.

        Four formats are handled, tried in order:

        Strategy 1 — separator-based (Hawaii-style, multi-entry block):
            HRS – Hawaii Revised Statutes
            TPY: Tons per year
        Separators accepted: em-dash (–), hyphen (-), colon (:).

        Strategy 2 — leading-number lines (number at start of each line):
            7 AQCB Albuquerque – Bernalillo County Air Quality Control Board
            2 2SLB RICE Two-Stroke Lean Burn Reciprocating Internal Combustion Engine
        Abbreviation = leading tokens with no lowercase; definition = the rest.

        Strategy 3 — single-entry block, trailing number (NM SIP actual format):
            PyMuPDF collapses the multi-column PDF layout into one text block per
            entry, appending the next row's line number at the end:
                "AQCB Albuquerque – Bernalillo County Air Quality Control Board 7"
                "2SLB RICE Two-Stroke Lean Burn Reciprocating Internal Combustion Engine 2"
            Applied only to single-line blocks; uses _parse_single_entry().

        Strategy 4 — alternating-line format (Oklahoma RH SIP PP2 style):
            PyMuPDF collapses a two-column abbreviation table into alternating lines
            in a single block — abbreviation on line N, definition on line N+1:
                "AOI\nArea-of-influence\nCenSARA\nCentral States Air Resources Agencies\n..."
            Identified by pairing consecutive non-blank lines where the first is short
            (≤ 20 chars, ≤ 3 words, not a sentence opener) and the second is longer
            and contains lowercase letters.

        Mutates result in place.
        """
        # Strategy 1: separator-based
        sep_pattern = re.compile(
            r"^([A-Z][A-Z0-9/\-]{0,20})\s*[–\-:]\s*(.+)$",
            re.MULTILINE,
        )
        found_any = False
        for match in sep_pattern.finditer(text):
            abbrev = match.group(1).strip()
            definition = match.group(2).strip()
            if abbrev and definition:
                result[abbrev] = definition
                found_any = True
        if found_any:
            return

        # Strategy 2: leading numbered lines (multi-line blocks only).
        # Abbreviation = leading tokens with no lowercase letters.
        # Definition = first token containing a lowercase letter, plus the rest.
        # Guard: only applied to multi-line blocks. Single-line blocks like
        # "40 CFR § 51.308 Title 40 of the Code..." start with what looks like
        # a line number ("40") but is actually part of the abbreviation — Strategy 3
        # handles those correctly by using _parse_single_entry().
        num_line_pattern = re.compile(r"^\d+\s+(.+)$", re.MULTILINE)
        found_any = False
        for match in num_line_pattern.finditer(text) if "\n" in text else []:
            content = match.group(1).strip()
            words = content.split()
            split_idx = len(words)
            for i, word in enumerate(words):
                if re.search(r"[a-z]", word):
                    split_idx = i
                    break
            if split_idx == 0 or split_idx >= len(words):
                continue
            abbrev = " ".join(words[:split_idx]).strip()
            definition = " ".join(words[split_idx:]).strip()
            if abbrev and definition:
                result[abbrev] = definition
                found_any = True
        if found_any:
            return

        # Strategies 3 & 4 share the same abbreviation token pattern. Count matches on
        # the raw text first to decide which strategy to use. Subscript preprocessing
        # is applied only inside Strategy 4 — applying it before Strategy 3 would corrupt
        # trailing line numbers ("Engine 2" → "Engine2") and connector-style abbreviations
        # ("CAA or Act" → "CAAor Act") that Strategy 3's _parse_single_entry handles.
        _ABBREV_TOKEN_RE = re.compile(
            r"^(?:"
            r"[A-Z][A-Z0-9\-]{1,14}"           # all-caps: AOI, CSAPR, IMPROVE, SO2
            r"|[A-Z][a-z]{0,3}[A-Z][A-Za-z0-9\-]{0,10}"  # internal-caps: CenSARA, MIDs, NOx
            r"|[A-Z][a-z]{0,3}\-\d+"            # unit-style: Mm-1
            r")$"
        )
        abbrev_count = sum(1 for t in text.split() if _ABBREV_TOKEN_RE.match(t))

        # Strategy 3: single-entry block (abbreviation + definition ± trailing line number).
        # _extract_block_text always produces space-joined text with no newlines, so
        # in production "\n" not in text is always True. We use abbrev_count ≤ 1 as the
        # discriminator: a genuine single-entry block has exactly one abbreviation token
        # (possibly zero if the abbreviation is all-lowercase like "dv"). Multi-entry
        # blocks (e.g. Oklahoma two-column collapse: "AOI Area-of-influence CenSARA ...")
        # always have ≥ 2 abbreviation tokens and fall through to Strategy 4.
        if "\n" not in text.strip() and abbrev_count <= 1:
            parsed = PDFParser._parse_single_entry(text.strip())
            if parsed:
                abbrev, definition = parsed
                result[abbrev] = definition
            return

        # Strategy 4: token-scanning for space-joined multi-entry two-column collapse.
        # Some PDFs (e.g. Oklahoma RH SIP PP2) lay out the abbreviation section as two
        # columns (abbreviation left, definition right). PyMuPDF collapses both columns
        # into a single block and _extract_block_text joins all lines with spaces,
        # producing one long string: "AOI Area-of-influence CenSARA Central States...".
        # Strategies 1–3 require separators, leading numbers, or single-entry text —
        # none of which this format has.
        #
        # Pre-process: merge subscript/superscript tokens that _extract_block_text
        # separates with spaces. Chemical/unit notation like "NOx", "SO2", "Mm-1"
        # is often stored across two font spans (e.g. "NO" + "x" at a smaller size).
        # _extract_block_text joins spans in the same line with spaces, producing
        # "NO x" or "SO 2". We re-merge any short (1–3 char) lowercase/digit/dash
        # token that immediately follows an uppercase-ish token and is itself
        # followed by an uppercase word or end of string (the next abbreviation entry).
        # The lookahead prevents merging inside definition phrases where lowercase
        # words run together.
        text = re.sub(
            r"\b([A-Z][A-Za-z0-9]{0,6})\b\s+([a-z0-9\-]{1,3})(?=\s+[A-Z]|\s*$)",
            r"\1\2",
            text,
        )
        # Strategy 4 identifies abbreviation/definition boundaries by scanning for
        # tokens that look like acronyms (the start of a new entry). Everything between
        # two consecutive abbreviation tokens is the definition.
        tokens = text.split()
        found_any = False
        i = 0
        while i < len(tokens):
            if _ABBREV_TOKEN_RE.match(tokens[i]):
                abbrev = tokens[i]
                j = i + 1
                while j < len(tokens) and not _ABBREV_TOKEN_RE.match(tokens[j]):
                    j += 1
                defn = " ".join(tokens[i + 1 : j]).strip()
                if defn:
                    result[abbrev] = defn
                    found_any = True
                i = j
            else:
                i += 1
        if found_any:
            return

    @staticmethod
    def _parse_single_entry(text: str) -> tuple[str, str] | None:
        """
        Parse a single "{abbreviation} {definition} {optional_trailing_number}" line.

        Used for PDFs (e.g. New Mexico SIP) where PyMuPDF collapses the three-column
        abbreviation table layout (line-number | abbreviation | definition) into a
        single text block per row, with the next row's line number appended at the end:
            "BART Best Available Retrofit Technology 11"
            "2SLB RICE Two-Stroke Lean Burn Reciprocating Internal Combustion Engine 2"
            "CAA or Act Clean Air Act 14"
            "Fed. Reg. Federal Register 25"
            "dv Deciview(s) 19"

        Split algorithm:
        - Strip the trailing line number.
        - Walk tokens left to right. Split at the first token that looks like the
          start of an English definition phrase: Title Case (starts uppercase) with
          ≥ 2 lowercase letters, and not ending with a period (which would indicate
          an abbreviated word like "Fed." or "U.S.").
        - Skip the split if the immediately preceding token is a connector word
          (or, and, of, the, a, an, in, for, to) — that signals the current token
          is still part of the abbreviation (e.g. "CAA or Act").

        Returns (abbreviation, definition) or None if no valid split is found.
        """
        # Strip trailing line number appended by PyMuPDF column merging
        content = re.sub(r"\s+\d+\s*$", "", text.strip())
        words = content.split()
        if len(words) < 2:
            return None

        _CONNECTORS = frozenset({"or", "and", "of", "the", "a", "an", "in", "for", "to"})

        for i in range(1, len(words)):
            # Skip this position if the previous token is a connector — it means
            # the current token is still part of the abbreviation (e.g. "CAA or Act")
            if words[i - 1].lower() in _CONNECTORS:
                continue

            word = words[i]
            # Strip trailing punctuation before classifying the word
            clean = word.rstrip(".,;:")
            if not clean or not clean[0].isupper():
                continue

            # Require ≥ 2 lowercase letters — filters out "U.S." (1 lowercase) and
            # all-caps tokens; 2 lets through "New" (2), "Act" (2) etc.
            lower_count = sum(1 for c in clean if c.islower())
            if lower_count >= 2 and not word.endswith("."):
                abbrev = " ".join(words[:i]).strip()
                definition = " ".join(words[i:]).strip()
                if abbrev and definition:
                    return abbrev, definition

        return None

    # ── Section mapping ───────────────────────────────────────────────────────

    def _build_section_map(
        self, fitz_doc: fitz.Document
    ) -> tuple[dict[int, str], list[dict]]:
        """
        Build a page → section_title map and a structured TOC list from the PDF's
        embedded bookmark metadata.

        The TOC gives (level, title, page) entries. When multiple sections start
        on the same page, the last one wins in the section_map (most specific
        section takes precedence for chunk assignment).

        The structured TOC preserves all levels for display purposes:
            [{"level": 1, "title": "Executive Summary", "page": 4}, ...]

        Returns (empty dict, empty list) if the PDF has no embedded TOC.
        """
        toc = fitz_doc.get_toc()
        if not toc:
            return {}, []

        page_to_title: dict[int, str] = {}
        structured: list[dict] = []
        for level, title, page in toc:
            if page < 1:
                continue  # page=-1 means the TOC entry has no page link
            title = re.sub(r"\s+", " ", title.strip())
            if title.lower() in MEANINGLESS_TOC_TITLES:
                continue
            page_to_title[page] = title
            structured.append({"level": level, "title": title, "page": page})

        return page_to_title, structured

    # ── LLM-based TOC extraction ─────────────────────────────────────────────

    def _extract_toc_with_llm(
        self, fitz_doc: fitz.Document, langfuse_parent: Any = None,
    ) -> tuple[dict[int, str], list[dict]]:
        """
        Extract a table of contents using Haiku when the embedded TOC is missing
        or has low page coverage.

        Flow:
        1. Find pages containing "Table of Contents" text
        2. Send those pages' text to Haiku for structured extraction
        3. Map document page numbers to PDF page numbers
        4. Return (section_map, structured_toc) where section_map is compatible
           with _build_section_map output and structured_toc preserves levels.

        Returns (empty dict, empty list) on failure (no TOC pages found, API error, etc.).
        """
        toc_pages = self._find_toc_pages(fitz_doc)
        if not toc_pages:
            logger.info("No 'Table of Contents' text found in first pages — skipping LLM TOC")
            return {}, []

        # Gather text from TOC pages
        toc_text_parts: list[str] = []
        for page_num in toc_pages:
            page_text = fitz_doc[page_num - 1].get_text("text")
            toc_text_parts.append(f"--- Page {page_num} ---\n{page_text}")
        toc_text = "\n\n".join(toc_text_parts)

        # Call Haiku for structured extraction
        messages = [
            {
                "role": "system",
                "content": [{
                    "type": "text",
                    "text": _TOC_EXTRACTION_PROMPT,
                    "cache_control": _CACHE_CONTROL_5M,
                }],
            },
            {
                "role": "user",
                "content": f"Extract the table of contents from this text:\n\n{toc_text}",
            },
        ]

        try:
            response = self._call_llm_with_retry(
                messages, max_tokens=4000,
                langfuse_parent=langfuse_parent, langfuse_span_name="toc_extraction",
            )
        except Exception as exc:
            logger.warning("LLM TOC extraction failed: %s: %s", type(exc).__name__, exc)
            return {}, []

        if response.usage:
            cost_tracker.record(
                response.usage,
                model=self._model,
                call_type=CALL_TYPE_TOC_EXTRACTION,
            )

        content = response.choices[0].message.content or ""
        entries = self._parse_json_array(content, "TOC")
        if not entries:
            return {}, []

        # Build doc → PDF page map for number translation
        doc_to_pdf = self._build_doc_to_pdf_page_map(fitz_doc)

        section_map: dict[int, str] = {}
        structured: list[dict] = []
        unmapped = 0
        for entry in entries:
            title = entry.get("title", "").strip()
            doc_page = entry.get("page_number")
            level = entry.get("level", 1)
            if not title or doc_page is None:
                continue
            try:
                doc_page = int(doc_page)
                level = int(level)
            except (ValueError, TypeError):
                continue

            pdf_page = doc_to_pdf.get(doc_page)
            if pdf_page is None:
                unmapped += 1
                continue

            title = re.sub(r"\s+", " ", title)
            if title.lower() not in MEANINGLESS_TOC_TITLES:
                section_map[pdf_page] = title
                structured.append({"level": level, "title": title, "page": pdf_page})

        if unmapped > 0:
            logger.warning(
                "LLM TOC: %d entries could not be mapped to PDF pages "
                "(doc→PDF map has %d entries)",
                unmapped, len(doc_to_pdf),
            )

        return section_map, structured

    @staticmethod
    def _find_toc_pages(fitz_doc: fitz.Document) -> list[int]:
        """
        Scan the first pages of the document for a "Table of Contents" section.

        Returns 1-indexed page numbers containing TOC content. Scans up to 10
        pages (15 for large documents) — TOCs always appear in front matter.
        """
        max_scan = min(15 if fitz_doc.page_count > 200 else 10, fitz_doc.page_count)
        toc_pages: list[int] = []
        toc_re = re.compile(r"table\s+of\s+contents", re.IGNORECASE)

        for page_idx in range(max_scan):
            text = fitz_doc[page_idx].get_text("text")
            if toc_re.search(text):
                toc_pages.append(page_idx + 1)

        # Include continuation pages (TOCs often span 2-3 pages)
        if toc_pages:
            last_toc = toc_pages[-1]
            for page_idx in range(last_toc, min(last_toc + 3, fitz_doc.page_count)):
                page_num = page_idx + 1
                if page_num not in toc_pages:
                    text = fitz_doc[page_idx].get_text("text")
                    # Continuation has dot leaders or many short page-number references
                    if re.search(r"\.{3,}\s*\d+", text):
                        toc_pages.append(page_num)

        return sorted(toc_pages)

    def _build_doc_to_pdf_page_map(self, fitz_doc: fitz.Document) -> dict[int, int]:
        """
        Build a mapping of printed document page number → PDF page number.

        Scans footer areas of all pages using the same logic as
        _extract_doc_page_number (extended for "Page N" format).

        Returns a dict where keys are printed page numbers (int) and values
        are 1-indexed PDF page numbers.
        """
        doc_to_pdf: dict[int, int] = {}

        for page_idx in range(fitz_doc.page_count):
            page = fitz_doc[page_idx]
            page_height = page.rect.height
            raw_blocks = page.get_text(
                "dict", flags=fitz.TEXT_PRESERVE_WHITESPACE
            )["blocks"]

            doc_page_str = self._extract_doc_page_number(raw_blocks, page_height)
            if doc_page_str is not None and doc_page_str.isdigit():
                doc_to_pdf[int(doc_page_str)] = page_idx + 1

        return doc_to_pdf

    # ── Shared LLM helpers ───────────────────────────────────────────────────

    def _call_llm_with_retry(
        self, messages: list[dict], max_tokens: int = 2000,
        langfuse_parent: Any = None, langfuse_span_name: str = "llm_call",
    ):
        """
        Call the Light model with retry on rate limit errors.

        Same retry pattern as EntityExtractor and FigureExtractor: exponential
        backoff with jitter. Returns the litellm completion response.

        Args:
            langfuse_parent:    Optional Langfuse span to nest a generation under.
            langfuse_span_name: Name for the Langfuse generation span.
        """
        generation = None
        if langfuse_parent:
            try:
                generation = langfuse_parent.start_observation(
                    as_type="generation",
                    name=langfuse_span_name,
                    model=langfuse_model_name(self._model),
                    metadata={"call_type": langfuse_span_name},
                )
            except Exception:
                logger.debug("Langfuse generation span creation failed", exc_info=True)

        response = None
        for attempt in range(_MAX_RETRIES):
            try:
                response = litellm.completion(
                    model=self._model, messages=messages, max_tokens=max_tokens,
                )
                break
            except litellm.RateLimitError:
                if attempt == _MAX_RETRIES - 1:
                    raise
                delay = _RETRY_BASE_DELAY * (2 ** attempt) + random.uniform(0, 2)
                logger.warning(
                    "PDFParser LLM: rate limit (attempt %d/%d), retrying in %.1fs",
                    attempt + 1, _MAX_RETRIES, delay,
                )
                time.sleep(delay)

        if generation and response:
            try:
                generation.update(
                    usage_details=build_langfuse_usage(response.usage),
                    cost_details=build_langfuse_cost(response.usage, self._model),
                    metadata=build_cache_metadata(response.usage),
                ).end()
            except Exception:
                logger.debug("Langfuse generation span update failed", exc_info=True)

        return response

    @staticmethod
    def _parse_json_array(raw: str, context: str) -> list[dict]:
        """
        Parse a JSON array from an LLM response, handling markdown fences.

        Returns an empty list on parse failure — callers fall back gracefully.
        """
        text = raw.strip()
        # Strip markdown code fences
        if text.startswith("```"):
            text = "\n".join(
                line for line in text.splitlines()
                if not line.startswith("```")
            ).strip()

        start = text.find("[")
        end = text.rfind("]")
        if start != -1 and end != -1 and end > start:
            text = text[start:end + 1]

        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            logger.warning("PDFParser %s: JSON parse error (%s)", context, exc)
            return []

        if not isinstance(parsed, list):
            logger.warning("PDFParser %s: response was not a JSON array", context)
            return []

        return [item for item in parsed if isinstance(item, dict)]

    # ── Font analysis ─────────────────────────────────────────────────────────

    def _detect_body_text_size(self, fitz_doc: fitz.Document) -> float:
        """
        Determine the document's body text font size from its font distribution.

        Body text is by far the most frequently used font size in a narrative
        document. By taking the modal size across a sample of pages, we get a
        reliable baseline without assuming a specific point size.

        This is what makes header detection document-relative rather than hardcoded.
        """
        size_counter: Counter = Counter()
        pages_to_sample = min(FONT_SAMPLE_PAGES, fitz_doc.page_count)

        for page_idx in range(pages_to_sample):
            page = fitz_doc[page_idx]
            for block in page.get_text("dict", flags=fitz.TEXT_PRESERVE_WHITESPACE)["blocks"]:
                if block.get("type") != 0:
                    continue
                for line in block.get("lines", []):
                    for span in line.get("spans", []):
                        size = span.get("size", 0)
                        if size > 0:
                            # Round to 1 decimal to group near-identical sizes
                            size_counter[round(size, 1)] += 1

        if not size_counter:
            logger.warning("Could not detect font sizes — defaulting to 11pt body text")
            return 11.0

        # The modal size is the body text size
        body_size = size_counter.most_common(1)[0][0]
        return body_size

    # ── Page parsing ──────────────────────────────────────────────────────────

    def _parse_page(
        self,
        fitz_page: fitz.Page,
        plumber_page: "pdfplumber.page.Page",
        page_number: int,
        section_title: str | None,
        header_min_size: float,
        use_toc: bool,
    ) -> tuple[list[ParsedBlock], str | None, str | None]:
        """
        Extract all content blocks from a single page.

        Returns:
            (blocks, updated_section_title, doc_page_number) — the list of blocks
            for this page; the last section title detected on this page (None if
            no new section found); and the printed page number from the document
            footer (None for unnumbered pages like front matter).

        Strategy:
        1. Use pdfplumber to find table regions and extract table content.
        2. Walk PyMuPDF blocks in order, skipping regions covered by tables.
        3. For image blocks, grab the caption from the next text block.
        4. Detect in-page section headers (supplements the TOC for sub-sections).
        5. Skip running headers/footers (position band). Capture footnote blocks
           (small-text, not in margin) and append them to the last body block on
           the page so their legal substance is preserved without creating
           isolated low-context chunks.
        """
        blocks: list[ParsedBlock] = []
        current_section = section_title  # may be updated by in-page headers
        last_updated_section: str | None = None
        pending_footnotes: list[str] = []  # footnote texts buffered until end of page

        # Step 1: Extract tables — returns their bboxes (to skip in step 2)
        # and the structured ParsedBlocks for each table
        table_bboxes, table_blocks = self._extract_tables(
            plumber_page=plumber_page,
            page_number=page_number,
            section_title=current_section,
        )

        # Step 2: Walk PyMuPDF blocks.
        # TEXT_PRESERVE_WHITESPACE alone strips image blocks from the output — combine
        # with TEXT_PRESERVE_IMAGES to get all block types in a single pass.
        page_dict = fitz_page.get_text(
            "dict",
            flags=fitz.TEXT_PRESERVE_WHITESPACE | fitz.TEXT_PRESERVE_IMAGES,
        )
        # Sort blocks into reading order. Single-column pages sort by (y0, x0).
        # Multi-column pages (e.g. Federal Register 3-column layout) sort by
        # (column_band, y0) so all of column 1 is read before column 2, etc.
        # This also ensures images appear before their captions on all layouts.
        raw_blocks = self._sort_blocks_by_reading_order(
            page_dict.get("blocks", []),
            page_width=fitz_page.rect.width,
        )
        page_height = fitz_page.rect.height

        # Extract the printed page number from the footer before any filtering.
        # This must happen on raw_blocks because the number is filtered out by
        # both _is_numeric_only and _is_marginal_text before reaching block creation.
        doc_page_number = self._extract_doc_page_number(raw_blocks, page_height)

        pending_image_idx: int | None = None  # index into blocks[] of an uncaptioned image

        # Collect image bboxes in a first pass so we can filter out small text
        # blocks that are actually chart/figure axis labels or annotations.
        # pdfplumber handles table text via table_bboxes; image-adjacent text
        # needs the same treatment using PyMuPDF image block positions.
        image_bboxes: list[tuple[float, float, float, float]] = [
            tuple(b.get("bbox", (0, 0, 0, 0)))  # type: ignore[misc]
            for b in raw_blocks
            if b.get("type") == 1
        ]

        for raw_block in raw_blocks:
            bbox = tuple(raw_block.get("bbox", (0, 0, 0, 0)))
            block_type_int = raw_block.get("type", 0)  # 0=text, 1=image

            # Skip content that lives inside a table — pdfplumber handles it
            if self._overlaps_any(bbox, table_bboxes):
                pending_image_idx = None
                continue

            if block_type_int == 1:
                # Image block — record placeholder, look for caption next
                blocks.append(ParsedBlock(
                    text=f"[Figure, page {page_number}]",
                    page_number=page_number,
                    block_type="image",
                    section_title=current_section,
                    bbox=bbox,
                    has_figure=True,
                    figure_caption=None,
                ))
                pending_image_idx = len(blocks) - 1

            elif block_type_int == 0:
                text = self._extract_block_text(raw_block)
                if not text:
                    continue

                # Skip numeric-only blocks — axis tick labels from vector-graphics
                # charts (e.g. "10,000", "-20,000") have no letters and would create
                # junk chunks. Skipping before the caption check means they don't
                # accidentally consume a figure's caption slot.
                if self._is_numeric_only(text):
                    continue

                # Attach caption to preceding image if we're waiting for one
                if pending_image_idx is not None:
                    blocks[pending_image_idx].figure_caption = text
                    blocks[pending_image_idx].text = f"[Figure, page {page_number}] {text}"
                    pending_image_idx = None
                    continue  # Caption consumed — don't also add as a text block

                # Skip running headers/footers (position-band filter).
                # Footnote blocks (small text, not in the margin band) are
                # buffered and appended to the last body block after the loop.
                if self._is_running_header_footer(raw_block, page_height):
                    continue
                if self._is_footnote_block(raw_block, page_height):
                    # Skip figure annotations — small text overlapping an image
                    # bbox is a chart label or map annotation, not a legal footnote.
                    if not self._overlaps_any(bbox, image_bboxes):
                        pending_footnotes.append(text)
                    continue

                # Detect section headers — update current section for subsequent blocks.
                # When use_toc=True, in-page headers refine the section title to capture
                # sub-sections not present in the TOC (e.g. "4.1.2 Control Measures"
                # within TOC section "4.1 Four-Factor Analysis"). This gives chunks
                # more granular section_title metadata for citation badges.
                if self._is_header(raw_block, header_min_size):
                    new_section = re.sub(r"\s+", " ", text.strip())
                    if new_section != current_section:
                        current_section = new_section
                        last_updated_section = new_section
                    continue  # Headers are structural — not content blocks themselves

                blocks.append(ParsedBlock(
                    text=text,
                    page_number=page_number,
                    block_type="text",
                    section_title=current_section,
                    bbox=bbox,
                ))

        # Step 3: Append any buffered footnotes to the last text body block.
        # Footnotes in regulatory documents often contain legal citations and
        # substantive qualifications — they must be preserved. Appending to the
        # last body block keeps them in context without creating isolated
        # low-signal chunks. We skip table/image blocks as targets.
        if pending_footnotes:
            last_text_idx = next(
                (i for i in range(len(blocks) - 1, -1, -1)
                 if blocks[i].block_type == "text"),
                None,
            )
            if last_text_idx is not None:
                footnote_text = " ".join(pending_footnotes)
                blocks[last_text_idx].text += f"\n\nFootnotes: {footnote_text}"
            # If there are no body blocks on the page (e.g. a full-page figure),
            # the footnotes are dropped — they lack any anchor context.

        # Step 4: Append table blocks (placed after text on the same page)
        blocks.extend(table_blocks)

        return blocks, last_updated_section, doc_page_number

    # ── Doc page number extraction ────────────────────────────────────────────

    @staticmethod
    def _extract_doc_page_number(raw_blocks: list[dict], page_height: float) -> str | None:
        """
        Find the printed page number from the bottom of the page.

        In Hawaii-style SIPs the footer contains the document title followed by
        a standalone integer (the document page number) as the very last element.
        Pages without a printed number (cover page, table of contents) return None.

        We scan raw PyMuPDF blocks rather than ParsedBlocks because the page number
        is filtered out before block creation: _is_numeric_only catches it first
        (no alphabetic characters), and _is_marginal_text would catch it second.
        Scanning raw_blocks before any filtering guarantees we see it.
        """
        margin = page_height * 0.12
        footer_threshold = page_height - margin

        # Collect all text blocks in the footer zone
        footer_blocks = [
            b for b in raw_blocks
            if b.get("type") == 0 and b["bbox"][1] > footer_threshold
        ]

        # Sort ascending by y0 so reversed() gives bottom-most block first
        footer_blocks.sort(key=lambda b: b["bbox"][1])

        for block in reversed(footer_blocks):
            # Check individual lines bottom-to-top within each block.
            # The title and page number may be in the same PyMuPDF block (two
            # lines), so joining all lines would produce e.g. "Hawaii SIP 45"
            # which fails the integer check. Checking line-by-line finds "45".
            for line in reversed(block.get("lines", [])):
                # Join spans with spaces (normal case), but also try without
                # spaces: PyMuPDF sometimes splits a number across two spans
                # (e.g. "Page 12 of 74" + "5" → "Page 12 of 74 5" with space
                # but "Page 12 of 745" without).
                spans = [span["text"] for span in line.get("spans", [])]
                line_variants = [" ".join(spans).strip()]
                no_space = "".join(spans).strip()
                if no_space != line_variants[0]:
                    line_variants.append(no_space)

                for line_text in line_variants:
                    # Printed page number in one of five common footer formats:
                    #   "45"              — standalone integer (Hawaii SIP style)
                    #   "Page 45"         — "Page N" prefix (Oklahoma SIP style)
                    #   "Page 3 of 89"    — "Page N of M" (Hawaii appendices)
                    #   "- 45 -"          — dash-delimited (some EPA actions)
                    #   "III.K.13.A-7"    — section-based (Alaska SIP style)
                    page_match = re.match(
                        r"^(?:Page\s+)?(\d+)(?:\s+of\s+\d+)?$|^-\s*(\d+)\s*-$",
                        line_text,
                        re.IGNORECASE,
                    )
                    if page_match:
                        return page_match.group(1) or page_match.group(2)

                    # Section-style page identifiers: "III.K.13.A-7", "IV.B.2-1"
                    # Pattern: starts with a Roman numeral or letter, contains dots
                    # and/or hyphens, ends with a hyphenated number.
                    section_match = re.match(
                        r"^([IVXivx]+(?:\.[A-Za-z0-9]+)*-\d+)$",
                        line_text,
                    )
                    if section_match:
                        return section_match.group(1)

        return None

    # ── Table extraction ──────────────────────────────────────────────────────

    def _extract_tables(
        self,
        plumber_page: "pdfplumber.page.Page",
        page_number: int,
        section_title: str | None,
    ) -> tuple[list[tuple], list[ParsedBlock]]:
        """
        Extract tables from a page using pdfplumber.

        Returns:
            (table_bboxes, table_blocks) where table_bboxes are the regions to
            exclude from PyMuPDF text iteration.
        """
        table_bboxes: list[tuple] = []
        table_blocks: list[ParsedBlock] = []

        try:
            tables = plumber_page.find_tables(TABLE_SETTINGS)
        except Exception as e:
            logger.debug(f"Table detection failed on page {page_number}: {e}")
            return [], []

        for table in tables:
            table_bboxes.append(table.bbox)

            try:
                rows = table.extract()
            except Exception as e:
                logger.debug(f"Table extraction failed on page {page_number}: {e}")
                continue

            if not rows:
                continue

            table_text = self._rows_to_markdown(rows)
            if table_text:
                table_blocks.append(ParsedBlock(
                    text=table_text,
                    page_number=page_number,
                    block_type="table",
                    section_title=section_title,
                    bbox=table.bbox,
                    is_complex_table=self._is_complex_table(rows),
                ))

        return table_bboxes, table_blocks

    # ── Text utilities ────────────────────────────────────────────────────────

    def _extract_block_text(self, raw_block: dict) -> str:
        """
        Concatenate all span texts within a PyMuPDF text block into a single string.

        PyMuPDF returns: block → lines → spans → text.
        Lines are joined with spaces (soft wraps in PDFs are not real newlines);
        paragraph breaks are preserved as actual newlines.

        Left-margin line numbers are stripped automatically. Some regulatory PDFs
        (e.g. NM SIP) have a 1–2 digit line number at the far-left of every line,
        positioned at x ≈ 48–54pt — well left of the content margin (~72–90pt).
        These appear as standalone integer lines in PyMuPDF's block output and add
        noise without contributing meaning. The x < 70 threshold safely catches them
        while never reaching real content at standard margins.

        The printed page number in the footer is not affected: it is extracted by
        _extract_doc_page_number() directly from raw_blocks before this method is
        called, and is then filtered out by _is_numeric_only / _is_marginal_text.
        """
        lines = []
        for line in raw_block.get("lines", []):
            line_text = " ".join(
                span["text"]
                for span in line.get("spans", [])
                if span.get("text", "").strip()
            )
            line_text = line_text.strip()
            if not line_text:
                continue

            # Skip left-margin line numbers: a standalone 1–2 digit integer
            # in the far-left column (x0 < 70pt) is a formatting artifact, not content.
            line_x0 = line.get("bbox", (999, 0, 0, 0))[0]
            if re.match(r"^\d{1,2}$", line_text) and line_x0 < 70:
                continue

            lines.append(line_text)
        return " ".join(lines)

    def _is_header(self, raw_block: dict, header_min_size: float) -> bool:
        """
        Return True if this block looks like a section header.

        A block is a header if at least one span is:
        - Larger than the document-relative header_min_size threshold, AND
        - Bold (PyMuPDF bold flag)

        Requiring both size and bold reduces false positives from pull quotes
        or emphasized body text that happens to be a slightly larger size.
        """
        for line in raw_block.get("lines", []):
            for span in line.get("spans", []):
                size = span.get("size", 0)
                flags = span.get("flags", 0)
                if size >= header_min_size and (flags & BOLD_FLAG):
                    return True
        return False

    def _is_running_header_footer(self, raw_block: dict, page_height: float) -> bool:
        """
        Return True if this block is in the top or bottom margin band.

        Running headers/footers in SIPs repeat the document title and section name
        on every page — they pollute retrieval with near-duplicate noise and are
        always discarded.

        12% margin edge cases observed in the Hawaii SIP:
        - 792pt pages: footer at y=728 (8.1% from bottom) — needs > 8%
        - 612pt landscape pages: footer at y=548 (10.5% from bottom) — needs > 10%
        12% safely covers both while not reaching regular content.
        """
        bbox = raw_block.get("bbox", (0, 0, 0, page_height))
        margin = page_height * 0.12
        return bbox[3] < margin or bbox[1] > (page_height - margin)

    def _is_footnote_block(self, raw_block: dict, page_height: float) -> bool:
        """
        Return True if this block is a standalone footnote (small text, not a margin header/footer).

        Regulatory PDFs embed inline footnote reference numbers (e.g. superscripts ⁵⁸,
        ⁵⁹) and chemical subscripts (SO₂ → "2" at 8pt) inside body text blocks. We
        must NOT flag a block as a footnote just because it contains a small span — that
        would discard the whole block including thousands of characters of body content.
        We only flag blocks where small text *dominates* (>50% of characters), which is
        the signature of a true standalone footnote block.

        A second guard distinguishes legal footnotes from chart/figure axis labels.
        Both are small text, but axis labels are mostly digits and short unit
        abbreviations (e.g. "0.557 DV 0.503 DV"). Legal footnotes contain real words.
        We require >30% of block characters to be letters.

        Blocks in the margin band are handled by _is_running_header_footer, not here.
        """
        # Don't double-count margin blocks — caller checks running header/footer first
        if self._is_running_header_footer(raw_block, page_height):
            return False

        all_spans = [
            span
            for line in raw_block.get("lines", [])
            for span in line.get("spans", [])
        ]
        if not all_spans:
            return False

        total_chars = sum(len(s["text"]) for s in all_spans)
        if total_chars == 0:
            return False

        # Guard against chart/figure axis labels (small text, mostly digits).
        # Legal footnotes contain real words — require >30% letter characters.
        combined = "".join(s["text"] for s in all_spans)
        if sum(1 for c in combined if c.isalpha()) / len(combined) <= 0.30:
            return False

        small_chars = sum(len(s["text"]) for s in all_spans if s["size"] < 9.0)

        # Case 1: block is predominantly small text — every character in the
        # footnote (including the note body itself) is set at small size.
        if small_chars / total_chars > 0.5:
            return True

        # Case 2: block starts with a small superscript footnote marker
        # (e.g. "23" at 6.5pt) followed by normal-sized footnote body text.
        # In SIP documents (e.g. Hawaii SIP) the footnote text itself is set
        # at standard body size; only the reference number is superscripted.
        # Inline superscripts within body paragraphs never appear at the start
        # of a block — they always follow body text — so this is safe.
        # Skip leading empty spans (PDF artefacts) before checking the marker.
        first_nonempty = next(
            (s for s in all_spans if s["text"].strip()), None
        )
        if (
            first_nonempty is not None
            and first_nonempty["size"] < 9.0
            and len(first_nonempty["text"].strip()) <= 3
        ):
            return True

        return False

    # ── Static utilities ──────────────────────────────────────────────────────

    @staticmethod
    def _sort_blocks_by_reading_order(raw_blocks: list[dict], page_width: float) -> list[dict]:
        """
        Sort PyMuPDF blocks into natural reading order, handling multi-column layouts.

        For single-column pages, sorts by (y0, x0) — standard top-to-bottom order.
        For multi-column pages (e.g. Federal Register 3-column layout), sorts by
        (column_band, y0) so all blocks in column 1 are read before column 2, etc.

        Column detection: collects x0 values from all text blocks and finds gaps
        larger than 10% of the page width. Federal Register columns are ~180pt wide
        with ~15pt gutters on a 612pt page, producing ~195pt gaps between column
        starts — well above the ~61pt threshold. Single-column documents have no
        such gaps and fall through to the standard sort.

        The 5pt tolerance in column assignment handles slight indentation variation
        within a column (e.g. bulleted list items indented a few points).
        """
        if not raw_blocks:
            return raw_blocks

        # Collect x0 values from text blocks only — images don't define columns
        text_x0s = sorted(
            b["bbox"][0]
            for b in raw_blocks
            if b.get("type") == 0 and b.get("bbox")
        )

        if not text_x0s:
            return sorted(raw_blocks, key=lambda b: (b["bbox"][1], b["bbox"][0]))

        # Find column starts: a gap > 10% of page width signals a new column
        gap_threshold = page_width * 0.10
        column_starts = [text_x0s[0]]
        for i in range(1, len(text_x0s)):
            if text_x0s[i] - text_x0s[i - 1] > gap_threshold:
                column_starts.append(text_x0s[i])

        if len(column_starts) <= 1:
            # Single column — standard reading order
            return sorted(raw_blocks, key=lambda b: (b["bbox"][1], b["bbox"][0]))

        # Multi-column: assign each block to the rightmost column start ≤ its x0
        def get_column_band(x0: float) -> int:
            band = 0
            for i, start in enumerate(column_starts):
                if x0 >= start - 5:  # 5pt tolerance for indentation variation
                    band = i
            return band

        return sorted(
            raw_blocks,
            key=lambda b: (get_column_band(b["bbox"][0]), b["bbox"][1], b["bbox"][0]),
        )

    @staticmethod
    def _is_numeric_only(text: str) -> bool:
        """Return True if the text block contains no alphabetic characters.

        Chart axis tick labels (e.g. "10,000", "-20,000", "0") are rendered as
        standalone text blocks in vector-graphics bar charts. They add retrieval
        noise without providing extractable meaning, so we discard them.

        A block must have at least one letter to be kept — this preserves all
        legitimate body text, table captions, and figure references.
        """
        return not re.search(r"[a-zA-Z]", text)

    @staticmethod
    def _overlaps_any(bbox: tuple, regions: list[tuple]) -> bool:
        """
        Return True if bbox overlaps with any region in the list.

        Used to skip PyMuPDF text blocks that fall within a pdfplumber table region.
        Both PyMuPDF and pdfplumber use (x0, y0, x1, y1) coordinate format.
        """
        x0, y0, x1, y1 = bbox
        for rx0, ry0, rx1, ry1 in regions:
            if x0 < rx1 and x1 > rx0 and y0 < ry1 and y1 > ry0:
                return True
        return False

    @staticmethod
    def _is_complex_table(rows: list[list]) -> bool:
        """
        Return True if the table has structure that markdown cannot represent faithfully.

        pdfplumber uses None for cells that are part of a horizontal span (merged columns)
        or a vertical span (merged rows). When a table has these, the flat markdown grid
        loses the column/row relationships and the result is confusing — empty columns
        with no way to tell which header they belong to.

        Three signals are checked:

        1. Merged column headers — any None cell in the first three rows.
           Covers: multi-level headers like "Emission Reductions (tons)" spanning
           NOX/SO2/PM10/Total sub-columns, AND embedded title rows where the table
           caption is a single merged cell at the top (all remaining cells are None).

        2. Row-spanning first column — None in column 0 of any data row.
           Covers: facility or category names that span multiple sub-rows vertically,
           e.g. a plant name repeated across its individual emission units.

        3. Very wide table — more than 8 columns.
           Markdown tables with many columns compress each cell to a few characters,
           making values unreadable even without any merging.
        """
        if not rows:
            return False

        n_cols = max(len(row) for row in rows) if rows else 0

        # Signal 3: too wide for readable markdown
        if n_cols > 8:
            return True

        # Signal 1: merged cells in the header area (first 3 rows)
        header_rows = rows[:min(3, len(rows))]
        for row in header_rows:
            if any(cell is None for cell in row):
                return True

        # Signal 2: row-spanning label column (first column has None in data rows)
        data_rows = rows[min(3, len(rows)):]
        for row in data_rows:
            if row and row[0] is None:
                return True

        return False

    @staticmethod
    def _rows_to_markdown(rows: list[list]) -> str:
        """
        Convert pdfplumber table rows into a Markdown table string.

        Markdown preserves column relationships in plain text, is human-readable,
        and is understood natively by Claude. Tables that survive as complete units
        in chunks (rather than being split mid-row) retain their meaning for
        queries about emission limits, cost-effectiveness data, etc.

        Example output:
            | Facility | Pollutant | Emission Limit |
            | --- | --- | --- |
            | Plant A  | PM2.5     | 10 µg/m³       |
        """
        if not rows:
            return ""

        cleaned = [
            [str(cell).strip() if cell is not None else "" for cell in row]
            for row in rows
        ]

        if not cleaned:
            return ""

        # Discard tables where every cell is empty — these are chart legend boxes
        # that pdfplumber detects as tables (colored bar segments with no text).
        if not any(cell for row in cleaned for cell in row):
            return ""

        def format_row(cells: list[str]) -> str:
            return "| " + " | ".join(cells) + " |"

        header = cleaned[0]
        separator = ["---"] * len(header)
        data_rows = cleaned[1:]

        lines = [format_row(header), format_row(separator)]
        lines.extend(format_row(row) for row in data_rows if any(c for c in row))

        return "\n".join(lines)
