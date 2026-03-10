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

import logging
import re
from collections import Counter
from collections.abc import Callable
from pathlib import Path

import fitz  # PyMuPDF
import pdfplumber

from shared.models.schemas import DocumentType, ParsedBlock, ParsedDocument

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

    def parse(
        self,
        pdf_path: Path,
        document_id: str,
        document_name: str,
        document_type: DocumentType = DocumentType.UNKNOWN,
        on_page_progress: Callable[[int, int], None] | None = None,
    ) -> ParsedDocument:
        """
        Parse a PDF file into a ParsedDocument.

        Args:
            pdf_path: Path to the PDF file.
            document_id: Unique identifier for this document (assigned by the caller).
            document_name: Human-readable name used in citations, e.g. "Appendix C".
            document_type: Classification of the document (SIP, EPA proposal, etc.).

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

            # Determine section structure from TOC if available
            section_map = self._build_section_map(fitz_doc)
            use_toc = len(section_map) > 0
            logger.info(
                f"TOC: {'yes, ' + str(len(section_map)) + ' entries' if use_toc else 'not found — using font detection'}"
            )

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

        abbreviations = self._extract_abbreviations(all_blocks)
        logger.info("Extracted %d abbreviations", len(abbreviations))

        table_count = sum(1 for b in all_blocks if b.block_type == "table")
        return ParsedDocument(
            document_id=document_id,
            filename=pdf_path.name,
            document_name=document_name,
            page_count=page_count,
            document_type=document_type,
            blocks=all_blocks,
            abbreviations=abbreviations,
            has_toc=use_toc,
            table_count=table_count,
        )

    # ── Abbreviation extraction ───────────────────────────────────────────────

    def _extract_abbreviations(self, blocks: list[ParsedBlock]) -> dict[str, str]:
        """
        Extract document-specific abbreviations from front-matter sections.

        Scans all blocks where the content looks like an abbreviation list —
        either by section_title (TOC-driven) or by the block's own first line
        (handles SIPs where the abbreviation table embeds its title as the
        first cell, and TOC-based section tracking doesn't reach front matter).

        Table blocks (markdown from pdfplumber) use a column splitter; plain
        text blocks use a regex for "ABBR – Definition" patterns.

        Returns a merged dict of abbreviation → definition for all matching
        blocks. Returns an empty dict when no abbreviation section is found.
        """
        result: dict[str, str] = {}
        for block in blocks:
            title = (block.section_title or "").lower()
            # For TABLE blocks only: also check the first row of the table text.
            # pdfplumber embeds the section heading as the first cell when the PDF
            # uses a merged header row rather than a standalone text heading
            # (e.g. Hawaii SIP — the abbreviation table has no TOC entry, so
            # section_title is None, but the first markdown row is
            # "| List of Acronyms and Definitions |  |").
            # We restrict this fallback to TABLE blocks to avoid false positives
            # from body text paragraphs that merely mention "abbreviations".
            first_line = block.text.split("\n")[0].lower() if block.block_type == "table" else ""
            is_abbrev_block = (
                "abbreviation" in title or "acronym" in title
                or "abbreviation" in first_line or "acronym" in first_line
            )
            if not is_abbrev_block:
                continue
            if block.block_type == "table":
                self._parse_table_abbreviations(block.text, result)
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

        Three formats are handled, tried in order:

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

        # Strategy 3: single-entry block with trailing line number.
        # Only applied to single-line blocks (multi-line blocks would be misread
        # as one giant entry). Each text block from the NM SIP is one line.
        if "\n" not in text.strip():
            parsed = PDFParser._parse_single_entry(text.strip())
            if parsed:
                abbrev, definition = parsed
                result[abbrev] = definition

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

    def _build_section_map(self, fitz_doc: fitz.Document) -> dict[int, str]:
        """
        Build a mapping of page_number → section_title from the PDF's TOC.

        The TOC gives (level, title, page) entries. When multiple sections start
        on the same page, the last one wins (most specific section takes precedence).

        Returns an empty dict if the PDF has no embedded TOC.
        """
        toc = fitz_doc.get_toc()
        if not toc:
            return {}

        page_to_title: dict[int, str] = {}
        for _level, title, page in toc:
            if page < 1:
                continue  # page=-1 means the TOC entry has no page link
            title = re.sub(r"\s+", " ", title.strip())
            if title.lower() in MEANINGLESS_TOC_TITLES:
                continue  # discard structural artifacts like "Blank Page"
            page_to_title[page] = title

        return page_to_title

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
        5. Skip running headers/footers and footnotes.
        """
        blocks: list[ParsedBlock] = []
        current_section = section_title  # may be updated by in-page headers
        last_updated_section: str | None = None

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

                # Skip running headers/footers and footnotes
                if self._is_marginal_text(raw_block, page_height):
                    continue

                # Detect section headers — update current section for subsequent blocks
                if self._is_header(raw_block, header_min_size):
                    new_section = re.sub(r"\s+", " ", text.strip())
                    # Only update if not already covered by the TOC
                    # (avoids clobbering a precise TOC title with a scanned header)
                    if not use_toc:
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

        # Step 3: Append table blocks (placed after text on the same page)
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
                line_text = " ".join(
                    span["text"] for span in line.get("spans", [])
                ).strip()
                # A standalone integer = printed page number
                if re.match(r"^\d+$", line_text):
                    return line_text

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

    def _is_marginal_text(self, raw_block: dict, page_height: float) -> bool:
        """
        Return True if this block is likely a running header/footer or footnote.

        Two signals:
        1. Position in the top or bottom 12% of the page (running header/footer band)
        2. Dominant font size < 9pt AND the block is short (standalone footnote block)

        Signal 1 is the primary filter. Running headers in SIPs typically repeat the
        document title and section name on every page — we don't want these as separate
        chunks since they'd pollute retrieval with near-duplicate noise.

        Signal 2 catches standalone footnote blocks (all text is small) but deliberately
        ignores individual small spans within a larger block. Regulatory PDFs embed
        inline footnote reference numbers (e.g. superscripts ⁵⁸, ⁵⁹) and chemical
        subscripts (SO₂ → "2" at 8pt) inside body text blocks. Treating any sub-9pt
        span as marginal discards the entire block — including thousands of characters
        of legitimate content. We only apply the font-size filter when the block's
        dominant text is small, which is the signature of a true footnote block.

        12% margin edge cases observed in the Hawaii SIP:
        - 792pt pages: footer at y=728 (8.1% from bottom) — needs > 8%
        - 612pt landscape pages: footer at y=548 (10.5% from bottom) — needs > 10%
        12% safely covers both while not reaching regular content.
        """
        # Signal 1: position — top or bottom margin zone
        bbox = raw_block.get("bbox", (0, 0, 0, page_height))
        margin = page_height * 0.12
        if bbox[3] < margin or bbox[1] > (page_height - margin):
            return True

        # Signal 2: block is predominantly small text (standalone footnote block).
        # Count characters in small spans vs total — only flag if small text
        # dominates, which means this is a footnote block, not body text with
        # inline superscripts.
        small_chars = 0
        total_chars = 0
        for line in raw_block.get("lines", []):
            for span in line.get("spans", []):
                text = span.get("text", "")
                size = span.get("size", 99)
                total_chars += len(text)
                if size < 9.0:
                    small_chars += len(text)
        if total_chars > 0 and small_chars / total_chars > 0.5:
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
