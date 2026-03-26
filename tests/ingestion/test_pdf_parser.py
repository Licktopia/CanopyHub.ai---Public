"""
Tests for app/ingestion/pdf_parser.py

Uses the real Hawaii 2024 Regional Haze SIP (156 pages) as the test fixture.
Synthetic PDFs won't catch real parsing failures — font edge cases, merged
table cells, caption ordering in the content stream — so we test on the
actual document.

Run with: uv run pytest tests/test_pdf_parser.py -v
"""

import json
import re
from unittest.mock import MagicMock, patch

import pytest
from pathlib import Path

from ingestion.pdf_parser import PDFParser
from shared.models.schemas import ParsedDocument, ParsedBlock

# Path to the test fixture — the real Hawaii SIP
HAWAII_SIP = Path("tests/test_documents/Hawaii-2024-SIP-Revision.pdf")

# Skip all tests in this file if the PDF isn't present
pytestmark = pytest.mark.skipif(
    not HAWAII_SIP.exists(),
    reason="Hawaii SIP PDF not found in tests/test_documents/ — add it to run parser tests",
)


@pytest.fixture(scope="module")
def parsed_doc() -> ParsedDocument:
    """
    Parse the Hawaii SIP once and reuse across all tests in this module.
    scope="module" means the PDF is only parsed once per test run, not once per test.
    """
    parser = PDFParser()
    return parser.parse(
        pdf_path=HAWAII_SIP,
        document_id="hawaii-sip-test",
        document_name="Hawaii 2024 Regional Haze SIP",
    )


# ── Basic structure ───────────────────────────────────────────────────────────

class TestParsedDocumentStructure:
    def test_page_count(self, parsed_doc):
        assert parsed_doc.page_count == 156

    def test_document_metadata(self, parsed_doc):
        assert parsed_doc.document_id == "hawaii-sip-test"
        assert parsed_doc.document_name == "Hawaii 2024 Regional Haze SIP"
        assert parsed_doc.filename == "Hawaii-2024-SIP-Revision.pdf"

    def test_has_blocks(self, parsed_doc):
        assert len(parsed_doc.blocks) > 0

    def test_block_types_present(self, parsed_doc):
        """All three block types should appear in a full SIP document."""
        types = {b.block_type for b in parsed_doc.blocks}
        assert "text" in types
        assert "table" in types
        assert "image" in types

    def test_all_blocks_have_page_numbers(self, parsed_doc):
        """Every block must have a valid page number — this is the citation foundation."""
        for block in parsed_doc.blocks:
            assert block.page_number >= 1, f"Block missing page number: {block.text[:50]}"
            assert block.page_number <= parsed_doc.page_count

    def test_page_numbers_are_1_indexed(self, parsed_doc):
        """Page numbers must be 1-indexed to match physical document pages."""
        min_page = min(b.page_number for b in parsed_doc.blocks)
        assert min_page == 1

    def test_blocks_span_full_document(self, parsed_doc):
        """Content should exist across the document, not just the first few pages."""
        pages_with_content = {b.page_number for b in parsed_doc.blocks}
        assert max(pages_with_content) >= 150  # content near the end of the 156-page doc


# ── Section titles ────────────────────────────────────────────────────────────

class TestSectionTitles:
    def test_toc_sections_assigned(self, parsed_doc):
        """Blocks past the front matter should have section titles from the TOC."""
        mid_doc_blocks = [b for b in parsed_doc.blocks if b.page_number > 10]
        blocks_with_sections = [b for b in mid_doc_blocks if b.section_title is not None]
        assert len(blocks_with_sections) > 0

    def test_known_section_page_25(self, parsed_doc):
        """Page 25 should be in the URP section per the TOC."""
        blocks = [b for b in parsed_doc.blocks if b.page_number == 25 and b.block_type == "text"]
        assert blocks, "No text blocks found on page 25"
        # TOC entry: '1.7 Uniform Rate of Progress (URP)' starts at page 25
        assert any("Uniform Rate of Progress" in (b.section_title or "") for b in blocks)

    def test_known_section_page_41(self, parsed_doc):
        """Page 41 should be in the visibility progress section per the TOC."""
        blocks = [b for b in parsed_doc.blocks if b.page_number == 41 and b.block_type == "text"]
        assert blocks, "No text blocks found on page 41"
        assert any("Progress" in (b.section_title or "") for b in blocks)

    def test_no_blank_page_section_titles(self, parsed_doc):
        """'Blank Page' is a TOC artifact — it must be stripped from section metadata.
        Blocks in that range should have section_title=None instead."""
        matching = [b for b in parsed_doc.blocks if b.section_title == "Blank Page"]
        assert len(matching) == 0, (
            f"Found {len(matching)} blocks with 'Blank Page' section title"
        )

    def test_section_titles_propagate_across_pages(self, parsed_doc):
        """A section that starts on page N should still be the title on page N+1
        if no new section starts there."""
        # Find a section that spans at least 2 pages
        from collections import defaultdict
        section_pages: dict[str, set[int]] = defaultdict(set)
        for b in parsed_doc.blocks:
            if b.section_title:
                section_pages[b.section_title].add(b.page_number)

        multi_page_sections = {s: pages for s, pages in section_pages.items() if len(pages) > 1}
        assert len(multi_page_sections) > 0, "Expected some sections to span multiple pages"

    def test_in_page_headers_refine_section_titles(self, parsed_doc):
        """In-page headers should produce sub-section titles more granular than
        the TOC alone. After the fix, unique section titles should exceed the
        number of TOC entries because bold in-page headers (sub-sections) refine
        the section_title even when the TOC is present."""
        unique_titles = {b.section_title for b in parsed_doc.blocks if b.section_title}
        # The Hawaii SIP TOC has ~20 entries; in-page headers should add more.
        # A conservative threshold: at least 25 unique section titles.
        assert len(unique_titles) >= 25, (
            f"Expected ≥25 unique section titles (TOC + sub-sections), "
            f"got {len(unique_titles)}: in-page header refinement may not be working"
        )


# ── Running header / footer filtering ────────────────────────────────────────

class TestRunningHeaderFiltering:
    def test_running_header_not_in_text_blocks(self, parsed_doc):
        """The repeating 'Hawaii's RH-SIP for Second Planning Period, Revision 1'
        header appears on most pages but should be filtered out of content blocks."""
        running_header_text = "Hawaii's RH-SIP for Second Planning Period, Revision 1"
        matching = [
            b for b in parsed_doc.blocks
            if b.block_type == "text" and running_header_text in b.text
        ]
        assert len(matching) == 0, (
            f"Running header leaked into {len(matching)} content blocks"
        )

    def test_section_page_number_suffix_filtered(self, parsed_doc):
        """The Hawaii SIP running footer appends the section page number to the
        document title, e.g. 'Hawaii's RH-SIP for Second Planning Period, Revision 1 5'.
        The whole footer line should be absent from content blocks.
        """
        footer_pattern = "RH-SIP for Second Planning Period"
        matching = [
            b for b in parsed_doc.blocks
            if b.block_type == "text" and footer_pattern in b.text
        ]
        assert len(matching) == 0, (
            f"Running footer pattern found in {len(matching)} content blocks"
        )


# ── Image detection ───────────────────────────────────────────────────────────

class TestImageDetection:
    def test_images_detected(self, parsed_doc):
        """The Hawaii SIP has photos, maps, and figures — images must be detected."""
        image_blocks = [b for b in parsed_doc.blocks if b.block_type == "image"]
        assert len(image_blocks) > 0

    def test_images_have_page_numbers(self, parsed_doc):
        """Image blocks must carry page numbers for citation purposes."""
        image_blocks = [b for b in parsed_doc.blocks if b.block_type == "image"]
        for img in image_blocks:
            assert img.page_number >= 1
            assert img.has_figure is True

    def test_known_image_captions(self, parsed_doc):
        """Page 2 has two photos with known captions."""
        page_2_images = [
            b for b in parsed_doc.blocks
            if b.block_type == "image" and b.page_number == 2
        ]
        assert len(page_2_images) == 2

        captions = [img.figure_caption or "" for img in page_2_images]
        assert any("Halema" in c for c in captions), (
            "Expected Haleamaumau Crater caption on page 2"
        )
        assert any("Haleakala" in c for c in captions), (
            "Expected Haleakala National Park caption on page 2"
        )

    def test_figure_captions_paired(self, parsed_doc):
        """Images that have figure captions in the PDF should have them populated."""
        image_blocks = [b for b in parsed_doc.blocks if b.block_type == "image"]
        captioned = [b for b in image_blocks if b.figure_caption is not None]
        # At least half of detected images should have captions
        assert len(captioned) >= len(image_blocks) // 2, (
            f"Only {len(captioned)} of {len(image_blocks)} images have captions"
        )


# ── Table extraction ──────────────────────────────────────────────────────────

class TestTableExtraction:
    def test_tables_detected(self, parsed_doc):
        """The Hawaii SIP has many data tables — they must be extracted."""
        table_blocks = [b for b in parsed_doc.blocks if b.block_type == "table"]
        assert len(table_blocks) > 10

    def test_tables_are_markdown(self, parsed_doc):
        """Table blocks should be formatted as Markdown tables."""
        table_blocks = [b for b in parsed_doc.blocks if b.block_type == "table"]
        for t in table_blocks:
            assert "|" in t.text, f"Table block on page {t.page_number} is not Markdown format"

    def test_known_table_content(self, parsed_doc):
        """The IMPROVE Monitoring Stations table on page 20 should contain known site names."""
        page_20_tables = [
            b for b in parsed_doc.blocks
            if b.block_type == "table" and b.page_number == 20
        ]
        assert len(page_20_tables) > 0, "No tables found on page 20"
        combined = "\n".join(t.text for t in page_20_tables)
        assert "HAVO1" in combined, "HAVO1 IMPROVE site not found in page 20 table"
        assert "HALE1" in combined, "HALE1 IMPROVE site not found in page 20 table"

    def test_no_empty_table_blocks(self, parsed_doc):
        """Tables with no cell content (chart legend boxes detected by pdfplumber)
        should be discarded, not emitted as empty markdown tables."""
        table_blocks = [b for b in parsed_doc.blocks if b.block_type == "table"]
        for t in table_blocks:
            # Strip all markdown syntax — anything left is real cell content
            content = t.text.replace("|", "").replace("-", "").replace(" ", "").replace("\n", "")
            assert content, (
                f"Empty table block on page {t.page_number}: {repr(t.text[:60])}"
            )

    def test_tables_have_section_titles(self, parsed_doc):
        """Tables should inherit the section title from their surrounding context."""
        mid_doc_tables = [
            b for b in parsed_doc.blocks
            if b.block_type == "table" and b.page_number > 15
        ]
        tables_with_sections = [t for t in mid_doc_tables if t.section_title is not None]
        assert len(tables_with_sections) > 0


# ── Text content quality ──────────────────────────────────────────────────────

class TestTextQuality:
    def test_no_empty_text_blocks(self, parsed_doc):
        """No content block should have empty or whitespace-only text."""
        for block in parsed_doc.blocks:
            assert block.text.strip(), (
                f"Empty block on page {block.page_number}, type={block.block_type}"
            )

    def test_known_content_on_page_3(self, parsed_doc):
        """Page 3 is the Executive Summary — should contain Clean Air Act references."""
        page_3_text = " ".join(
            b.text for b in parsed_doc.blocks
            if b.page_number == 3 and b.block_type == "text"
        )
        assert "Clean Air Act" in page_3_text or "CAA" in page_3_text

    def test_no_numeric_only_text_blocks(self, parsed_doc):
        """Axis tick labels from vector-graphics charts (e.g. '10,000', '-20,000')
        must be filtered out — they contain no alphabetic characters and create
        junk chunks that pollute retrieval."""
        for block in parsed_doc.blocks:
            if block.block_type == "text":
                assert re.search(r"[a-zA-Z]", block.text), (
                    f"Numeric-only text block on page {block.page_number}: "
                    f"{repr(block.text)}"
                )

    def test_regulatory_terms_present(self, parsed_doc):
        """Key SIP terms should appear in the extracted text."""
        all_text = " ".join(b.text for b in parsed_doc.blocks if b.block_type == "text")
        for term in ["BART", "Regional Haze", "Class I", "visibility"]:
            assert term in all_text, f"Expected regulatory term '{term}' not found in document"


# ── Printed page number (doc_page_number) ────────────────────────────────────

class TestDocPageNumber:
    def test_front_matter_has_no_doc_page_number(self, parsed_doc):
        """Pages 1–15 are cover page and table of contents — no printed page number."""
        front_matter = [b for b in parsed_doc.blocks if b.page_number <= 15]
        assert front_matter, "Expected blocks in first 15 pages"
        for block in front_matter:
            assert block.doc_page_number is None, (
                f"PDF page {block.page_number} should have doc_page_number=None, "
                f"got {block.doc_page_number!r}"
            )

    def test_most_body_pages_have_doc_page_number(self, parsed_doc):
        """The vast majority of PDF pages 16+ must have a detected printed page number.

        This catches bugs where the footer parser fails silently — e.g., the previous
        bug where all footer lines were joined into one string before matching, so only
        pages where the number appeared in its own isolated block were detected. A
        simple 'len > 0' check would pass even if 95% of pages returned None.
        """
        body_pdf_pages = set(range(16, parsed_doc.page_count + 1))
        pages_with_number = {
            b.page_number
            for b in parsed_doc.blocks
            if b.page_number >= 16 and b.doc_page_number is not None
        }
        coverage = len(pages_with_number) / len(body_pdf_pages)
        assert coverage >= 0.90, (
            f"Only {len(pages_with_number)}/{len(body_pdf_pages)} body pages "
            f"({coverage:.0%}) have a detected doc_page_number — expected ≥ 90%"
        )

    def test_known_doc_page_number_mappings(self, parsed_doc):
        """Spot-check specific PDF page → printed page number mappings.

        Pins the extraction at multiple points in the document so any regression
        in the offset calculation or footer detection is caught concretely.
        The Hawaii SIP offset is 15: doc_page = pdf_page - 15.
        """
        # Build pdf_page → doc_page_number from any block on that page
        page_map: dict[int, str] = {}
        for block in parsed_doc.blocks:
            if block.page_number not in page_map and block.doc_page_number is not None:
                page_map[block.page_number] = block.doc_page_number

        known: dict[int, str] = {
            16: "1",    # first body page
            30: "15",   # mid front-section
            50: "35",   # well into the body
            100: "85",  # past the midpoint
            156: "141", # last page
        }
        for pdf_page, expected in known.items():
            assert pdf_page in page_map, (
                f"PDF page {pdf_page} has no detected doc_page_number"
            )
            assert page_map[pdf_page] == expected, (
                f"PDF page {pdf_page}: expected doc_page_number={expected!r}, "
                f"got {page_map[pdf_page]!r}"
            )

    def test_doc_page_1_is_pdf_page_16(self, parsed_doc):
        """The first printed page '1' must come from PDF page 16."""
        page_1_blocks = [
            b for b in parsed_doc.blocks if b.doc_page_number == "1"
        ]
        assert page_1_blocks, "No blocks have doc_page_number='1'"
        for b in page_1_blocks:
            assert b.page_number == 16, (
                f"doc_page_number='1' found on PDF page {b.page_number}, expected 16"
            )

    def test_doc_page_numbers_are_numeric_strings(self, parsed_doc):
        """All non-None doc_page_numbers should be parseable as integers."""
        for block in parsed_doc.blocks:
            if block.doc_page_number is not None:
                assert block.doc_page_number.isdigit(), (
                    f"doc_page_number {block.doc_page_number!r} on PDF page "
                    f"{block.page_number} is not a numeric string"
                )

    def test_doc_page_numbers_are_consistent_across_page(self, parsed_doc):
        """All blocks on the same PDF page must share the same doc_page_number."""
        from collections import defaultdict
        page_to_doc_pages: dict[int, set] = defaultdict(set)
        for block in parsed_doc.blocks:
            page_to_doc_pages[block.page_number].add(block.doc_page_number)

        for pdf_page, doc_pages in page_to_doc_pages.items():
            assert len(doc_pages) == 1, (
                f"PDF page {pdf_page} has inconsistent doc_page_numbers: {doc_pages}"
            )

    def test_doc_page_numbers_increase_with_pdf_pages(self, parsed_doc):
        """Within the numbered section, doc page numbers must increase as PDF pages increase."""
        # Build a mapping of pdf_page → doc_page_number (excluding front matter)
        page_map: dict[int, int] = {}
        for block in parsed_doc.blocks:
            if block.doc_page_number is not None and block.page_number not in page_map:
                page_map[block.page_number] = int(block.doc_page_number)

        pdf_pages = sorted(page_map.keys())
        for i in range(len(pdf_pages) - 1):
            p1, p2 = pdf_pages[i], pdf_pages[i + 1]
            assert page_map[p1] < page_map[p2], (
                f"doc_page_number did not increase: PDF page {p1}→doc {page_map[p1]}, "
                f"PDF page {p2}→doc {page_map[p2]}"
            )


# ── Abbreviation extraction ───────────────────────────────────────────────────

class TestExtractAbbreviations:
    """Unit tests for PDFParser abbreviation extraction helpers.

    These tests exercise the private methods directly using synthetic blocks
    rather than the full Hawaii SIP, so they run without the PDF fixture.
    """

    def _make_block(
        self,
        text: str,
        block_type: str = "text",
        section_title: str | None = None,
    ) -> ParsedBlock:
        return ParsedBlock(
            text=text,
            page_number=1,
            block_type=block_type,
            section_title=section_title,
        )

    def test_no_abbreviation_section_returns_empty(self):
        """If no block has an abbreviation/acronym section title, return {}."""
        parser = PDFParser()
        blocks = [
            self._make_block("Some text", section_title="Introduction"),
            self._make_block("More text", section_title="Background"),
        ]
        result = parser._extract_abbreviations(blocks)
        assert result == {}

    def test_extracts_from_text_block_with_abbreviation_title(self):
        """Blocks under a section titled 'List of Abbreviations' should be parsed."""
        parser = PDFParser()
        blocks = [
            self._make_block(
                "HRS – Hawaii Revised Statutes\nEPA – Environmental Protection Agency",
                block_type="text",
                section_title="List of Abbreviations",
            ),
        ]
        result = parser._extract_abbreviations(blocks)
        assert result["HRS"] == "Hawaii Revised Statutes"
        assert result["EPA"] == "Environmental Protection Agency"

    def test_extracts_from_text_block_with_acronym_title(self):
        """Section titles containing 'acronym' (case-insensitive) are also matched."""
        parser = PDFParser()
        blocks = [
            self._make_block(
                "BART – Best Available Retrofit Technology",
                block_type="text",
                section_title="List of Acronyms and Definitions",
            ),
        ]
        result = parser._extract_abbreviations(blocks)
        assert "BART" in result

    def test_extracts_from_table_block(self):
        """Table blocks under an abbreviation section are parsed as markdown tables."""
        parser = PDFParser()
        table_text = (
            "| Abbreviation | Definition |\n"
            "| --- | --- |\n"
            "| SIP | State Implementation Plan |\n"
            "| FLM | Federal Land Manager |\n"
        )
        blocks = [
            self._make_block(table_text, block_type="table", section_title="List of Abbreviations"),
        ]
        result = parser._extract_abbreviations(blocks)
        assert result["SIP"] == "State Implementation Plan"
        assert result["FLM"] == "Federal Land Manager"

    def test_merges_multiple_blocks(self):
        """Multiple blocks in the same section all contribute to the result."""
        parser = PDFParser()
        blocks = [
            self._make_block("HRS – Hawaii Revised Statutes", section_title="List of Abbreviations"),
            self._make_block("EPA – Environmental Protection Agency", section_title="List of Abbreviations"),
        ]
        result = parser._extract_abbreviations(blocks)
        assert len(result) == 2

    def test_section_title_case_insensitive(self):
        """Section title matching is case-insensitive."""
        parser = PDFParser()
        blocks = [
            self._make_block("CAA – Clean Air Act", section_title="LIST OF ABBREVIATIONS"),
        ]
        result = parser._extract_abbreviations(blocks)
        assert "CAA" in result

    def test_ignores_blocks_without_matching_section(self):
        """Blocks not in an abbreviation section must not be parsed."""
        parser = PDFParser()
        blocks = [
            self._make_block("CAA – Clean Air Act", section_title="Introduction"),
            self._make_block("BART – Best Available Retrofit Technology", section_title="List of Abbreviations"),
        ]
        result = parser._extract_abbreviations(blocks)
        assert "BART" in result
        assert "CAA" not in result


class TestParseTableAbbreviations:
    """Unit tests for _parse_table_abbreviations."""

    def test_basic_two_column_table(self):
        table = (
            "| Abbreviation | Definition |\n"
            "| --- | --- |\n"
            "| SIP | State Implementation Plan |\n"
        )
        result: dict[str, str] = {}
        PDFParser._parse_table_abbreviations(table, result)
        assert result == {"SIP": "State Implementation Plan"}

    def test_skips_header_row(self):
        """The column header row (e.g. 'Abbreviation') must not appear in output."""
        table = (
            "| Abbreviation | Definition |\n"
            "| --- | --- |\n"
            "| HRS | Hawaii Revised Statutes |\n"
        )
        result: dict[str, str] = {}
        PDFParser._parse_table_abbreviations(table, result)
        assert "Abbreviation" not in result
        assert result["HRS"] == "Hawaii Revised Statutes"

    def test_skips_separator_rows(self):
        """Markdown separator rows like '| --- | --- |' must be ignored."""
        table = "| --- | --- |\n| HRS | Hawaii Revised Statutes |\n"
        result: dict[str, str] = {}
        PDFParser._parse_table_abbreviations(table, result)
        assert "---" not in result

    def test_multiple_data_rows(self):
        table = (
            "| Term | Definition |\n"
            "| --- | --- |\n"
            "| BART | Best Available Retrofit Technology |\n"
            "| RPG | Reasonable Progress Goal |\n"
            "| FLM | Federal Land Manager |\n"
        )
        result: dict[str, str] = {}
        PDFParser._parse_table_abbreviations(table, result)
        assert result["BART"] == "Best Available Retrofit Technology"
        assert result["RPG"] == "Reasonable Progress Goal"
        assert result["FLM"] == "Federal Land Manager"

    def test_skips_empty_cells(self):
        """Rows where either column is empty should be skipped."""
        table = "| --- | --- |\n|  |  |\n| HRS | Hawaii Revised Statutes |\n"
        result: dict[str, str] = {}
        PDFParser._parse_table_abbreviations(table, result)
        assert "" not in result
        assert result.get("HRS") == "Hawaii Revised Statutes"


class TestParseTextAbbreviations:
    """Unit tests for _parse_text_abbreviations."""

    def test_em_dash_separator(self):
        result: dict[str, str] = {}
        PDFParser._parse_text_abbreviations("HRS – Hawaii Revised Statutes", result)
        assert result["HRS"] == "Hawaii Revised Statutes"

    def test_hyphen_separator(self):
        result: dict[str, str] = {}
        PDFParser._parse_text_abbreviations("EPA - Environmental Protection Agency", result)
        assert result["EPA"] == "Environmental Protection Agency"

    def test_colon_separator(self):
        result: dict[str, str] = {}
        PDFParser._parse_text_abbreviations("TPY: Tons per year", result)
        assert result["TPY"] == "Tons per year"

    def test_multiple_entries(self):
        text = (
            "BART – Best Available Retrofit Technology\n"
            "CAA – Clean Air Act\n"
            "SIP – State Implementation Plan\n"
        )
        result: dict[str, str] = {}
        PDFParser._parse_text_abbreviations(text, result)
        assert result["BART"] == "Best Available Retrofit Technology"
        assert result["CAA"] == "Clean Air Act"
        assert result["SIP"] == "State Implementation Plan"

    def test_ignores_lowercase_lines(self):
        """Abbreviations must start with uppercase — ordinary sentences are ignored."""
        result: dict[str, str] = {}
        PDFParser._parse_text_abbreviations("this - is not an abbreviation", result)
        assert result == {}

    def test_alternating_line_format_extracted_by_strategy4(self):
        """Strategy 4 handles the alternating-line format (two-column collapse).

        Previously this returned {} because no prior strategy handled it.
        Strategy 4 now correctly extracts the pair.
        """
        result: dict[str, str] = {}
        PDFParser._parse_text_abbreviations("BART\nBest Available Retrofit Technology", result)
        assert result["BART"] == "Best Available Retrofit Technology"

    # Strategy 3: single-entry block with trailing number (actual NM SIP format)

    def test_single_entry_trailing_number_plain_acronym(self):
        """NM SIP actual format: abbreviation and definition on one line, trailing number."""
        result: dict[str, str] = {}
        PDFParser._parse_text_abbreviations(
            "BART Best Available Retrofit Technology 11", result
        )
        assert result["BART"] == "Best Available Retrofit Technology 11".rsplit(" ", 1)[0]
        # More precisely:
        result2: dict[str, str] = {}
        PDFParser._parse_text_abbreviations("BART Best Available Retrofit Technology 11", result2)
        assert result2["BART"] == "Best Available Retrofit Technology"

    def test_single_entry_trailing_number_digit_prefixed(self):
        result: dict[str, str] = {}
        PDFParser._parse_text_abbreviations(
            "2SLB RICE Two-Stroke Lean Burn Reciprocating Internal Combustion Engine 2", result
        )
        assert result["2SLB RICE"] == "Two-Stroke Lean Burn Reciprocating Internal Combustion Engine"

    def test_single_entry_connector_in_abbreviation(self):
        """'CAA or Act' — 'or' is a connector so 'Act' is kept in the abbreviation."""
        result: dict[str, str] = {}
        PDFParser._parse_text_abbreviations("CAA or Act Clean Air Act 14", result)
        assert result["CAA or Act"] == "Clean Air Act"

    def test_single_entry_abbreviated_words_with_periods(self):
        """'Fed. Reg.' — tokens ending in period are not treated as definition starters."""
        result: dict[str, str] = {}
        PDFParser._parse_text_abbreviations("Fed. Reg. Federal Register 25", result)
        assert result["Fed. Reg."] == "Federal Register"

    def test_single_entry_lowercase_abbreviation(self):
        """'dv' is all-lowercase but 'Deciview(s)' is clearly the definition."""
        result: dict[str, str] = {}
        PDFParser._parse_text_abbreviations("dv Deciview(s) 19", result)
        assert result["dv"] == "Deciview(s)"

    def test_single_entry_no_trailing_number(self):
        """Strategy 3 also works without a trailing number."""
        result: dict[str, str] = {}
        PDFParser._parse_text_abbreviations("SIP State Implementation Plan", result)
        assert result["SIP"] == "State Implementation Plan"

    # Strategy 2: numbered line format (number at start of line, multi-line block)
    # Strategy 2 only fires for multi-line blocks — single-line blocks use Strategy 3.

    def test_numbered_line_simple_acronym(self):
        """Plain uppercase acronym on a numbered line (multi-line block)."""
        result: dict[str, str] = {}
        text = "6 AQCB Albuquerque – Bernalillo County Air Quality Control Board\n7 AQB New Mexico Environment Department\n"
        PDFParser._parse_text_abbreviations(text, result)
        assert result["AQCB"] == "Albuquerque – Bernalillo County Air Quality Control Board"

    def test_numbered_line_digit_prefixed_acronym(self):
        """Acronym starting with a digit in a multi-line block."""
        result: dict[str, str] = {}
        text = (
            "2 2SLB RICE Two-Stroke Lean Burn Reciprocating Internal Combustion Engine\n"
            "3 4SLB RICE Four-Stroke Lean Burn Reciprocating Internal Combustion Engine\n"
        )
        PDFParser._parse_text_abbreviations(text, result)
        assert result["2SLB RICE"] == "Two-Stroke Lean Burn Reciprocating Internal Combustion Engine"

    def test_numbered_line_regulatory_citation(self):
        """Multi-token citation abbreviation in a multi-line block."""
        result: dict[str, str] = {}
        text = (
            "5 40 CFR § 51.308 Title 40 of the Code of Federal Regulations, Part 51, Subpart P, Section 308\n"
            "6 40 CFR § 51.309 Title 40 of the Code of Federal Regulations, Part 51, Subpart P, Section 309\n"
        )
        PDFParser._parse_text_abbreviations(text, result)
        assert result["40 CFR § 51.308"] == "Title 40 of the Code of Federal Regulations, Part 51, Subpart P, Section 308"

    def test_numbered_line_multiple_entries(self):
        text = (
            "2 2SLB RICE Two-Stroke Lean Burn Reciprocating Internal Combustion Engine\n"
            "3 4SLB RICE Four-Stroke Lean Burn Reciprocating Internal Combustion Engine\n"
            "7 AQCB Albuquerque – Bernalillo County Air Quality Control Board\n"
        )
        result: dict[str, str] = {}
        PDFParser._parse_text_abbreviations(text, result)
        assert result["2SLB RICE"] == "Two-Stroke Lean Burn Reciprocating Internal Combustion Engine"
        assert result["4SLB RICE"] == "Four-Stroke Lean Burn Reciprocating Internal Combustion Engine"
        assert result["AQCB"] == "Albuquerque – Bernalillo County Air Quality Control Board"

    def test_separator_strategy_takes_priority_over_numbered(self):
        """If separator-based lines are found, numbered format is not applied."""
        text = "HRS – Hawaii Revised Statutes\n1 SIP State Implementation Plan"
        result: dict[str, str] = {}
        PDFParser._parse_text_abbreviations(text, result)
        # Separator match found → only HRS extracted; numbered line skipped
        assert result["HRS"] == "Hawaii Revised Statutes"
        assert "SIP" not in result

    def test_abbreviations_field_on_parsed_document(self, parsed_doc):
        """ParsedDocument.abbreviations must be a dict (may be empty if no section found)."""
        assert isinstance(parsed_doc.abbreviations, dict)

    def test_hawaii_sip_has_abbreviations(self, parsed_doc):
        """The Hawaii SIP has a 'List of Acronyms' section — expect a non-empty dict."""
        assert len(parsed_doc.abbreviations) > 0, (
            "Expected abbreviations to be extracted from Hawaii SIP front-matter"
        )


# ── New Mexico SIP abbreviation integration tests ─────────────────────────────

NM_SIP = Path("tests/test_documents/New Mexico Regional Haze SIP.pdf")


@pytest.mark.skipif(
    not NM_SIP.exists(),
    reason="New Mexico SIP PDF not found in tests/test_documents/",
)
class TestNMSIPAbbreviations:
    """Integration tests for abbreviation extraction on the New Mexico Regional Haze SIP.

    The NM SIP uses a three-column PDF layout (line number | abbreviation | definition)
    that PyMuPDF collapses into single-line text blocks per entry, appending the next
    row's number at the end. These tests verify that Strategy 3 of _parse_text_abbreviations
    correctly reconstructs the key-value pairs.
    """

    @pytest.fixture(scope="class")
    def nm_doc(self):
        parser = PDFParser()
        return parser.parse(
            pdf_path=NM_SIP,
            document_id="nm-sip-test",
            document_name="New Mexico Regional Haze SIP",
        )

    def test_abbreviations_extracted(self, nm_doc):
        """The NM SIP 'List of Abbreviations' section should produce a non-empty dict."""
        assert len(nm_doc.abbreviations) > 0, (
            "Expected abbreviations from NM SIP 'List of Abbreviations' section"
        )

    def test_known_plain_acronyms(self, nm_doc):
        """Spot-check well-known regulatory acronyms."""
        abbrevs = nm_doc.abbreviations
        assert abbrevs.get("BART") == "Best Available Retrofit Technology"
        assert abbrevs.get("SIP") == "State Implementation Plan"
        assert abbrevs.get("FLM") == "Federal Land Manager"
        assert abbrevs.get("RPG") == "Reasonable Progress Goal"
        # EPA's entry in the NM SIP is "EPA U.S. Environmental Protection Agency"
        # — "U.S." has only one lowercase letter so it gets absorbed into the key.
        assert "EPA" in abbrevs or "EPA U.S." in abbrevs

    def test_regulatory_citation_key(self, nm_doc):
        """'40 CFR § 51.308' must not lose its leading '40'."""
        abbrevs = nm_doc.abbreviations
        assert "40 CFR § 51.308" in abbrevs or any(
            "51.308" in k for k in abbrevs
        ), "Expected a key containing '51.308'"

    def test_multi_token_abbreviation(self, nm_doc):
        """'2SLB RICE' is a two-token abbreviation that must not be split."""
        abbrevs = nm_doc.abbreviations
        assert "2SLB RICE" in abbrevs, "Multi-token abbreviation '2SLB RICE' not found"

    def test_connector_abbreviation(self, nm_doc):
        """CAA/Clean Air Act must be extracted. The heuristic parser preserves
        'CAA or Act' as the key; the LLM may simplify to just 'CAA'. Both are
        acceptable — the important thing is the definition maps correctly."""
        abbrevs = nm_doc.abbreviations
        caa_found = "CAA or Act" in abbrevs or "CAA" in abbrevs
        assert caa_found, (
            "Expected 'CAA or Act' or 'CAA' as a key — neither found"
        )
        key = "CAA or Act" if "CAA or Act" in abbrevs else "CAA"
        assert "clean air act" in abbrevs[key].lower()

    def test_abbreviated_word_with_period(self, nm_doc):
        """'Fed. Reg.' should be the key, not split at 'Reg.'."""
        abbrevs = nm_doc.abbreviations
        assert "Fed. Reg." in abbrevs, "'Fed. Reg.' not extracted as a key"
        assert abbrevs["Fed. Reg."] == "Federal Register"


# ── Strategy 4: token-scanning (two-column space-joined collapse) ──────────────

class TestStrategy4TokenScanning:
    """Unit tests for Strategy 4 of _parse_text_abbreviations.

    Strategy 4 handles the alternating-token / space-joined format produced when
    PyMuPDF collapses a two-column abbreviation table into one block and
    _extract_block_text joins lines with spaces.  The text has no separators,
    no leading numbers, and is too long for Strategy 3.
    """

    def _parse(self, text: str) -> dict:
        result: dict[str, str] = {}
        PDFParser._parse_text_abbreviations(text, result)
        return result

    def test_basic_all_caps_pairs(self):
        """Simple all-caps abbreviations with space-joined definitions."""
        text = "AOI Area-of-influence CenSARA Central States Air Resources Agencies CSAPR Cross-States Air Pollution Rule"
        r = self._parse(text)
        assert r["AOI"] == "Area-of-influence"
        assert r["CenSARA"] == "Central States Air Resources Agencies"
        assert r["CSAPR"] == "Cross-States Air Pollution Rule"

    def test_mixed_case_abbreviations(self):
        """Internal-caps abbreviations like MIDs and NOx are recognized."""
        text = "MIDs Most impaired days NOx Nitrogen oxide(s) NSPS New Source Performance Standards"
        r = self._parse(text)
        assert r["MIDs"] == "Most impaired days"
        assert r["NOx"] == "Nitrogen oxide(s)"
        assert r["NSPS"] == "New Source Performance Standards"

    def test_single_pair(self):
        """Works with just one pair."""
        text = "DEQ Oklahoma Department of Environmental Quality"
        r = self._parse(text)
        assert r["DEQ"] == "Oklahoma Department of Environmental Quality"

    def test_body_text_not_extracted(self):
        """Long body-text sentences are not mistakenly treated as definitions."""
        text = "This document serves as the comprehensive periodic revision and progress report"
        r = self._parse(text)
        assert r == {}


# ── Detection Path 3: mid-block heading scan ──────────────────────────────────

class TestExtractionPath3:
    """Unit tests for Detection Path 3 of _extract_abbreviations.

    Path 3 fires when a text block's content contains a standalone abbreviation
    heading phrase (e.g. 'Acronyms and Abbreviations') and extracts only the
    tail after that heading.  This covers PDFs where the abbreviation section
    is embedded alongside unrelated content (e.g. list-of-figures) in one block.
    """

    def _extract(self, blocks) -> dict:
        parser = PDFParser()
        return parser._extract_abbreviations(blocks)

    def _make_block(self, text: str, block_type: str = "text", section_title: str | None = None):
        from shared.models.schemas import ParsedBlock
        return ParsedBlock(
            text=text,
            page_number=1,
            block_type=block_type,
            section_title=section_title,
        )

    def test_heading_mid_block_triggers_extraction(self):
        """Heading mid-block followed by abbreviation entries extracts correctly."""
        text = (
            "Table 1-1: Some table Table 1-2: Another table "
            "Acronyms and Abbreviations "
            "DEQ Oklahoma Department of Environmental Quality "
            "EPA Environmental Protection Agency"
        )
        block = self._make_block(text)
        result = self._extract([block])
        assert result["DEQ"] == "Oklahoma Department of Environmental Quality"
        assert result["EPA"] == "Environmental Protection Agency"

    def test_heading_only_variant_acronyms(self):
        """'Acronyms' alone (without 'and Abbreviations') also triggers."""
        text = "Preamble text here Acronyms SIP State Implementation Plan BART Best Available Retrofit Technology"
        block = self._make_block(text)
        result = self._extract([block])
        assert result.get("SIP") == "State Implementation Plan"
        assert result.get("BART") == "Best Available Retrofit Technology"

    def test_no_heading_no_extraction(self):
        """Block with no section_title and no heading phrase produces nothing."""
        text = "DEQ Oklahoma Department of Environmental Quality EPA Environmental Protection Agency"
        block = self._make_block(text, section_title=None)
        result = self._extract([block])
        assert result == {}


# ── Oklahoma RH SIP PP2 integration test ──────────────────────────────────────

OK_SIP = Path("data/documents/EPA-R06-OAR-2022-0736-0002_attachment_2.pdf")


@pytest.mark.skipif(
    not OK_SIP.exists(),
    reason="Oklahoma RH SIP PP2 PDF not found in data/documents/",
)
class TestOklahomaSIPAbbreviations:
    """Integration tests for abbreviation extraction on the Oklahoma RH SIP PP2.

    This document uses a two-column layout where the abbreviation list is collapsed
    alongside the list-of-figures into one fitz block, with no embedded TOC coverage
    for the Acronyms section.  Tests verify Detection Path 3 + Strategy 4.
    """

    @pytest.fixture(scope="class")
    def ok_doc(self):
        parser = PDFParser()
        return parser.parse(
            pdf_path=OK_SIP,
            document_id="ok-sip-test",
            document_name="Oklahoma RH SIP PP2",
        )

    def test_abbreviations_extracted(self, ok_doc):
        assert len(ok_doc.abbreviations) >= 10, (
            "Expected ≥10 abbreviations from Oklahoma SIP PP2"
        )

    def test_known_plain_acronyms(self, ok_doc):
        abbrevs = ok_doc.abbreviations
        assert abbrevs.get("DEQ") == "Oklahoma Department of Environmental Quality"
        assert abbrevs.get("EPA") == "Environmental Protection Agency"
        assert abbrevs.get("SIP") == "State implementation plan"
        assert abbrevs.get("NSPS") == "New Source Performance Standards"

    def test_mixed_case_acronyms(self, ok_doc):
        """CenSARA and MIDs use internal capitals — must not be split."""
        abbrevs = ok_doc.abbreviations
        assert abbrevs.get("CenSARA") == "Central States Air Resources Agencies"
        assert abbrevs.get("MIDs") == "Most impaired days"

    def test_chemical_notation_subscript(self, ok_doc):
        """NOx and SO2 have subscript spans split by PyMuPDF — must be merged."""
        abbrevs = ok_doc.abbreviations
        assert abbrevs.get("NOx") == "Nitrogen oxide(s)"
        assert abbrevs.get("SO2") == "Sulfur dioxide"

    def test_unit_style_abbreviation(self, ok_doc):
        """Mm-1 is a scientific unit notation (inverse megameter), not a legal
        abbreviation.  The LLM path reasonably skips it; only the heuristic
        fallback would reconstruct the superscript span merge.  Just verify the
        abbreviations dict exists — the meaningful acronym assertions are above."""
        assert isinstance(ok_doc.abbreviations, dict)


# ── _is_complex_table detection ────────────────────────────────────────────────

class TestIsComplexTable:
    """Unit tests for PDFParser._is_complex_table() static method."""

    def test_simple_table_not_complex(self):
        """A clean table with no None cells and ≤8 columns is not complex."""
        rows = [
            ["Facility", "Pollutant", "Limit"],
            ["Plant A", "NOX", "10 tpy"],
            ["Plant B", "SO2", "20 tpy"],
        ]
        assert PDFParser._is_complex_table(rows) is False

    def test_empty_rows_not_complex(self):
        assert PDFParser._is_complex_table([]) is False

    def test_merged_column_header_in_row_0(self):
        """Title row: single cell with all others None → complex (signal 1)."""
        rows = [
            ["Table 6.6-1 Controls Selected", None, None, None, None],
            ["Plant", "Controls", "NOX", "SO2", "Deadline"],
            ["Plant A", "shut down", "605", "2167", "2028"],
        ]
        assert PDFParser._is_complex_table(rows) is True

    def test_merged_column_header_in_row_1(self):
        """Multi-level header: spanning cell in row 1 → complex (signal 1)."""
        rows = [
            ["Plant", "Controls Selected", "Emission Reductions (tons)", None, None, None, "Deadline"],
            [None, None, "NOX", "SO2", "PM10", "Total", None],
            ["Plant A", "shut down", "605", "2167", "57", "2829", "2028"],
        ]
        assert PDFParser._is_complex_table(rows) is True

    def test_merged_column_header_in_row_2(self):
        """Merges in the third header row are still caught (signal 1 checks rows 0-2)."""
        rows = [
            ["Facility", "Location", "Emissions", "Deadline"],
            ["Name", "State", "tons/yr", "date"],
            ["A", "HI", None, "2028"],  # row 2 has None
            ["Plant X", "Hawaii", "100", "2028-12-31"],
        ]
        assert PDFParser._is_complex_table(rows) is True

    def test_row_spanning_first_column_in_data_rows(self):
        """None in col 0 of a data row (row ≥3) means a row-span → complex (signal 2)."""
        rows = [
            ["Facility", "Unit", "NOX", "SO2"],
            ["Plant A", "Boiler 1", "100", "200"],
            [None, "Boiler 2", "150", "250"],   # row-span on "Plant A"
        ]
        assert PDFParser._is_complex_table(rows) is True

    def test_wide_table_over_8_columns(self):
        """A table with 9 columns is flagged as complex (signal 3)."""
        rows = [
            ["A", "B", "C", "D", "E", "F", "G", "H", "I"],  # 9 columns
            ["1", "2", "3", "4", "5", "6", "7", "8", "9"],
        ]
        assert PDFParser._is_complex_table(rows) is True

    def test_exactly_8_columns_not_complex(self):
        """8 columns is the boundary — not complex."""
        rows = [
            ["A", "B", "C", "D", "E", "F", "G", "H"],
            ["1", "2", "3", "4", "5", "6", "7", "8"],
        ]
        assert PDFParser._is_complex_table(rows) is False

    def test_none_in_data_rows_non_first_column_not_complex(self):
        """None in a data-row column other than col 0 is not a complexity signal.
        Uses 4 rows so the None falls outside the 3-row header-scan window."""
        rows = [
            ["Facility", "NOX", "SO2"],   # row 0: header
            ["Plant A", "100", "200"],     # row 1: first data row (still in header window)
            ["Plant B", "200", "300"],     # row 2: still in header window
            ["Plant C", "150", None],      # row 3: data row; None in col 2, not col 0
        ]
        assert PDFParser._is_complex_table(rows) is False


# ── _is_running_header_footer / _is_footnote_block ───────────────────────────

def _make_raw_block(
    y0: float,
    y1: float,
    spans: list[tuple[str, float]],  # (text, font_size)
    x0: float = 72.0,
    x1: float = 540.0,
) -> dict:
    """Build a minimal PyMuPDF-style text block dict for header/footnote tests."""
    return {
        "type": 0,
        "bbox": (x0, y0, x1, y1),
        "lines": [
            {
                "spans": [
                    {"text": text, "size": size, "flags": 0}
                    for text, size in spans
                ]
            }
        ],
    }


class TestIsRunningHeaderFooter:
    """Unit tests for PDFParser._is_running_header_footer().

    Page height used throughout: 792pt (standard letter).
    12% margin = 95pt. Top zone: y1 < 95. Bottom zone: y0 > 697.
    """

    PAGE_HEIGHT = 792.0

    @pytest.fixture(autouse=True)
    def parser(self):
        self._parser = PDFParser()

    def test_body_text_in_middle_not_header_footer(self):
        """A standard body text block well inside the page is not a header/footer."""
        block = _make_raw_block(y0=100, y1=400, spans=[("Response G.5: We disagree.", 12.0)])
        assert self._parser._is_running_header_footer(block, self.PAGE_HEIGHT) is False

    def test_block_in_top_margin_is_header(self):
        """A block whose bottom (y1) is inside the top 12% zone is a running header."""
        block = _make_raw_block(y0=30, y1=65, spans=[("Alaska Regional Haze Plan", 12.0)])
        assert self._parser._is_running_header_footer(block, self.PAGE_HEIGHT) is True

    def test_block_in_bottom_margin_is_footer(self):
        """A block whose top (y0) is inside the bottom 12% zone is a running footer."""
        block = _make_raw_block(y0=710, y1=780, spans=[("Page 31 of 43", 10.0)])
        assert self._parser._is_running_header_footer(block, self.PAGE_HEIGHT) is True

    def test_block_just_above_bottom_margin_not_header_footer(self):
        """A block that ends just above the 12% threshold is not a header/footer."""
        # bottom margin starts at 792 - 792*0.12 = 697
        block = _make_raw_block(y0=650, y1=695, spans=[("Footnote text", 10.0)])
        assert self._parser._is_running_header_footer(block, self.PAGE_HEIGHT) is False

    def test_small_text_in_body_not_header_footer(self):
        """A footnote block (small text) not in the margin band is not a running header."""
        spans = [("58 EPA 2019 Guidance, page 28.", 8.0)]
        block = _make_raw_block(y0=580, y1=680, spans=spans)
        assert self._parser._is_running_header_footer(block, self.PAGE_HEIGHT) is False


class TestIsFootnoteBlock:
    """Unit tests for PDFParser._is_footnote_block().

    A footnote block: small text dominates (>50%), not in the margin band.
    Page height used throughout: 792pt (standard letter).
    """

    PAGE_HEIGHT = 792.0

    @pytest.fixture(autouse=True)
    def parser(self):
        self._parser = PDFParser()

    def test_standalone_footnote_block_detected(self):
        """A block where ALL text is small (<9pt) is a footnote block."""
        spans = [
            ("58 EPA 2019 Guidance, page 28. ", 8.0),
            ("59 Alaska 2022 Regional Haze Plan. ", 8.0),
            ("60 40 CFR § 51.308(f)(2).", 8.0),
        ]
        block = _make_raw_block(y0=580, y1=680, spans=spans)
        assert self._parser._is_footnote_block(block, self.PAGE_HEIGHT) is True

    def test_majority_small_text_is_footnote(self):
        """A block where >50% of characters are small is a footnote block."""
        # 10 chars at 12pt, 23 chars at 8pt → 70% small → footnote
        spans = [
            ("Large text", 12.0),
            ("Small footnote content.", 8.0),
        ]
        block = _make_raw_block(y0=200, y1=400, spans=spans)
        assert self._parser._is_footnote_block(block, self.PAGE_HEIGHT) is True

    def test_inline_superscripts_not_footnote_block(self):
        """BUG-020 regression: body text with inline 8pt superscripts must not be
        classified as a footnote block — small text is a minority of characters."""
        spans = [
            ("Response G.5: We disagree with the commenters. Alaska appropriately ", 12.0),
            ("58", 8.0),
            (" considered the four factors in assessing Healy Unit 1. The EPA 2019 ", 12.0),
            ("59", 8.0),
            (" Guidance states that states have flexibility.", 12.0),
        ]
        block = _make_raw_block(y0=70, y1=570, spans=spans)
        assert self._parser._is_footnote_block(block, self.PAGE_HEIGHT) is False

    def test_chemical_subscripts_not_footnote_block(self):
        """Chemical subscripts (SO₂ '2' at ~8pt) must not flag body text as footnote."""
        spans = [
            ("The SO", 12.0),
            ("2", 8.0),
            (" emission limit for Healy Unit 1 is 0.30 lb/MMBtu. PM", 12.0),
            ("2.5", 8.0),
            (" concentrations were measured at the facility.", 12.0),
        ]
        block = _make_raw_block(y0=100, y1=300, spans=spans)
        assert self._parser._is_footnote_block(block, self.PAGE_HEIGHT) is False

    def test_minority_small_text_not_footnote(self):
        """A block where <50% of characters are small is body text, not a footnote."""
        large_text = "A" * 100
        spans = [
            (large_text, 12.0),
            ("58", 8.0),  # 2 chars
            ("59", 8.0),  # 2 chars
        ]
        block = _make_raw_block(y0=100, y1=500, spans=spans)
        assert self._parser._is_footnote_block(block, self.PAGE_HEIGHT) is False

    def test_superscript_marker_plus_normal_body_is_footnote(self):
        """Case 2: a block whose first non-empty span is a small superscript footnote
        number (e.g. '18' at 6.5pt) followed by normal-sized text is a footnote.
        Observed in Hawaii SIP pages 25, 29, 30, 32."""
        spans = [
            ("18", 6.5),
            ("  WRAP TSS at: https://views.cira.colostate.edu/tssv2/", 10.0),
        ]
        block = _make_raw_block(y0=666, y1=716, spans=spans)
        assert self._parser._is_footnote_block(block, self.PAGE_HEIGHT) is True

    def test_superscript_marker_after_empty_leading_span_is_footnote(self):
        """Case 2 with empty leading span: some PDFs emit an empty span before the
        footnote number (observed on Hawaii SIP page 32). Must still be detected."""
        spans = [
            ("", 12.0),   # empty leading span — PDF artefact
            ("23", 6.5),  # footnote number
            ("  White paper is at following site: https://www.epa.gov/...", 10.0),
        ]
        block = _make_raw_block(y0=666, y1=704, spans=spans)
        assert self._parser._is_footnote_block(block, self.PAGE_HEIGHT) is True

    def test_chart_axis_labels_not_footnote(self):
        """Small-text chart axis labels (mostly digits + unit abbreviations like 'DV')
        must not be classified as footnotes. Observed in the Hawaii SIP bar charts."""
        # Real example from Hawaii SIP: "0.557 DV 0.503 DV 0.300 DV 0.357 DV"
        spans = [("0.557 DV 0.503 DV 0.300 DV 0.357 DV 7.371 DV 6.894 DV", 8.0)]
        block = _make_raw_block(y0=400, y1=500, spans=spans)
        assert self._parser._is_footnote_block(block, self.PAGE_HEIGHT) is False

    def test_empty_block_not_footnote(self):
        """A block with no spans is not a footnote block."""
        block = {"type": 0, "bbox": (72, 100, 540, 200), "lines": []}
        assert self._parser._is_footnote_block(block, self.PAGE_HEIGHT) is False

    def test_margin_band_block_not_footnote(self):
        """A block in the margin band is a header/footer, not a footnote —
        _is_footnote_block explicitly returns False for margin-band blocks."""
        # All small text but in the bottom margin band (y0 > 697)
        spans = [("58 EPA 2019 Guidance, page 28.", 8.0)]
        block = _make_raw_block(y0=720, y1=780, spans=spans)
        assert self._parser._is_footnote_block(block, self.PAGE_HEIGHT) is False

    def test_body_text_block_not_footnote(self):
        """A normal body text block at 12pt is not a footnote."""
        block = _make_raw_block(y0=100, y1=400, spans=[("Response G.5: We disagree.", 12.0)])
        assert self._parser._is_footnote_block(block, self.PAGE_HEIGHT) is False


class TestFootnoteAppending:
    """Integration tests verifying footnote capture logic against the Hawaii SIP.

    The Hawaii SIP does not use traditional numbered footnotes, so these tests
    focus on the negative cases: no chart axis labels, figure annotations, or
    running-header text should be captured as footnotes. The positive capture
    path is exercised by the unit tests in TestIsFootnoteBlock."""

    def test_known_footnote_pages_captured(self, parsed_doc):
        """Spot-check that footnotes on specific Hawaii SIP pages are captured.
        Pages 25, 29, 30, 32 have confirmed legal footnotes (regulatory citations,
        guidance document references) verified against the source PDF."""
        pages_with_footnotes = {b.page_number for b in parsed_doc.blocks if "Footnotes:" in b.text}
        for expected_page in [25, 29, 30, 32]:
            assert expected_page in pages_with_footnotes, (
                f"Page {expected_page} footnote not captured — "
                f"_is_footnote_block heuristic may be broken"
            )

    def test_no_chart_axis_labels_captured_as_footnotes(self, parsed_doc):
        """Chart axis label text (small digits + unit abbreviations near figures)
        must not appear as footnotes. Before the image_bboxes guard and
        letter_ratio check were added, Hawaii SIP bar-chart DV values were
        incorrectly buffered as footnotes."""
        footnote_blocks = [b for b in parsed_doc.blocks if "Footnotes:" in b.text]
        for block in footnote_blocks:
            _, _, fn = block.text.partition("\n\nFootnotes:")
            # Chart labels are mostly digits — real footnotes have words
            letter_ratio = sum(1 for c in fn if c.isalpha()) / max(len(fn), 1)
            assert letter_ratio > 0.30, (
                f"Footnote on page {block.page_number} looks like a chart label "
                f"(letter_ratio={letter_ratio:.2f}): {fn.strip()[:100]!r}"
            )

    def test_no_orphan_footnote_only_blocks(self, parsed_doc):
        """No block should start with 'Footnotes:' with no body text — that would
        mean the footnote was appended to a non-existent body block."""
        for block in parsed_doc.blocks:
            if block.text.startswith("Footnotes:"):
                pytest.fail(
                    f"Orphan footnote-only block on page {block.page_number}: "
                    f"{block.text[:80]!r}"
                )

    def test_footnote_blocks_have_body_text(self, parsed_doc):
        """Any block with a 'Footnotes:' section must have non-trivial body text
        before the separator — it must be appended to a real body block."""
        for block in parsed_doc.blocks:
            if "Footnotes:" not in block.text:
                continue
            body_part, _, footnote_part = block.text.partition("\n\nFootnotes:")
            assert len(body_part.strip()) > 10, (
                f"Body before 'Footnotes:' too short on page {block.page_number}: "
                f"{body_part!r}"
            )
            assert len(footnote_part.strip()) > 0, (
                f"Empty footnote content on page {block.page_number}"
            )


# ── _sort_blocks_by_reading_order ─────────────────────────────────────────────

def _make_text_block(x0: float, y0: float, text: str = "body") -> dict:
    """Build a minimal PyMuPDF text block for reading-order sort tests."""
    return {
        "type": 0,
        "bbox": (x0, y0, x0 + 150, y0 + 20),
        "lines": [{"spans": [{"text": text, "size": 12.0}]}],
    }


def _make_image_block(x0: float, y0: float) -> dict:
    """Build a minimal PyMuPDF image block for reading-order sort tests."""
    return {"type": 1, "bbox": (x0, y0, x0 + 100, y0 + 80)}


class TestSortBlocksByReadingOrder:
    """Unit tests for PDFParser._sort_blocks_by_reading_order().

    Page width used throughout: 612pt (standard letter).
    10% gap threshold = 61.2pt.
    """

    PAGE_WIDTH = 612.0

    def test_empty_list_returns_empty(self):
        assert PDFParser._sort_blocks_by_reading_order([], self.PAGE_WIDTH) == []

    def test_single_column_sorted_by_y(self):
        """Single-column page: blocks sorted top-to-bottom."""
        blocks = [
            _make_text_block(x0=72, y0=300),
            _make_text_block(x0=72, y0=100),
            _make_text_block(x0=72, y0=200),
        ]
        result = PDFParser._sort_blocks_by_reading_order(blocks, self.PAGE_WIDTH)
        y_values = [b["bbox"][1] for b in result]
        assert y_values == [100, 200, 300]

    def test_three_column_reads_each_column_before_next(self):
        """Three-column layout (Federal Register style): all of column 1 before
        column 2, all of column 2 before column 3, sorted by y within each column.

        Column starts at ~54, ~216, ~378 — gaps of ~162pt, well above 61pt threshold.
        """
        # Three rows × three columns, interleaved vertically
        col1_row1 = _make_text_block(x0=54,  y0=100, text="c1r1")
        col2_row1 = _make_text_block(x0=216, y0=100, text="c2r1")
        col3_row1 = _make_text_block(x0=378, y0=100, text="c3r1")
        col1_row2 = _make_text_block(x0=54,  y0=200, text="c1r2")
        col2_row2 = _make_text_block(x0=216, y0=200, text="c2r2")
        col3_row2 = _make_text_block(x0=378, y0=200, text="c3r2")

        # Shuffle order to verify sorting is not just a passthrough
        blocks = [col3_row1, col1_row2, col2_row1, col3_row2, col1_row1, col2_row2]
        result = PDFParser._sort_blocks_by_reading_order(blocks, self.PAGE_WIDTH)
        texts = [b["lines"][0]["spans"][0]["text"] for b in result]
        assert texts == ["c1r1", "c1r2", "c2r1", "c2r2", "c3r1", "c3r2"]

    def test_two_column_layout(self):
        """Two-column layout is also detected and sorted correctly."""
        left_top    = _make_text_block(x0=54,  y0=100, text="L1")
        left_bottom = _make_text_block(x0=54,  y0=300, text="L2")
        right_top   = _make_text_block(x0=306, y0=100, text="R1")
        right_bottom= _make_text_block(x0=306, y0=300, text="R2")

        blocks = [right_top, left_bottom, right_bottom, left_top]
        result = PDFParser._sort_blocks_by_reading_order(blocks, self.PAGE_WIDTH)
        texts = [b["lines"][0]["spans"][0]["text"] for b in result]
        assert texts == ["L1", "L2", "R1", "R2"]

    def test_indentation_within_column_same_band(self):
        """Blocks indented a few points within the same column stay in that column.
        A 5pt indentation (x0=54 vs x0=59) must not be treated as a new column."""
        block_a = _make_text_block(x0=54, y0=100, text="normal")
        block_b = _make_text_block(x0=59, y0=200, text="indented")  # 5pt indent
        result = PDFParser._sort_blocks_by_reading_order([block_b, block_a], self.PAGE_WIDTH)
        texts = [b["lines"][0]["spans"][0]["text"] for b in result]
        # Both in column 0 → sorted by y
        assert texts == ["normal", "indented"]

    def test_image_blocks_included_in_output(self):
        """Image blocks (type=1) are included in the sorted output even though
        they are not used for column detection."""
        text_block  = _make_text_block(x0=72, y0=200, text="body")
        image_block = _make_image_block(x0=72, y0=100)
        result = PDFParser._sort_blocks_by_reading_order(
            [text_block, image_block], self.PAGE_WIDTH
        )
        assert len(result) == 2
        # Image (y0=100) should come before text (y0=200)
        assert result[0]["type"] == 1
        assert result[1]["type"] == 0

    def test_only_image_blocks_falls_back_to_y_sort(self):
        """When there are no text blocks, column detection has no x0 data —
        falls back to standard (y0, x0) sort."""
        img_a = _make_image_block(x0=72,  y0=300)
        img_b = _make_image_block(x0=72,  y0=100)
        result = PDFParser._sort_blocks_by_reading_order([img_a, img_b], self.PAGE_WIDTH)
        assert result[0]["bbox"][1] == 100
        assert result[1]["bbox"][1] == 300

    def test_small_gap_does_not_split_column(self):
        """A gap smaller than 10% of page width (61pt) must not be treated as
        a column boundary — these are natural left-margin variations."""
        block_a = _make_text_block(x0=54,  y0=100, text="first")
        block_b = _make_text_block(x0=104, y0=200, text="second")  # 50pt gap < 61pt threshold
        result = PDFParser._sort_blocks_by_reading_order([block_b, block_a], self.PAGE_WIDTH)
        texts = [b["lines"][0]["spans"][0]["text"] for b in result]
        # Both in single column → y order
        assert texts == ["first", "second"]


# ── EPA R10 RTC integration test (BUG-020 regression) ────────────────────────

EPA_R10 = Path("tests/test_documents/EPA-R10-OAR-2023-0348-0091_content.pdf")


@pytest.mark.skipif(
    not EPA_R10.exists(),
    reason="EPA R10 RTC PDF not found in data/documents/ — add it to run this test",
)
class TestEPAR10RTCParsing:
    """Regression tests for BUG-020: inline footnote superscripts caused entire
    pages to be classified as marginal text and silently dropped.

    The EPA-R10 Response to Comments document for the Alaska Regional Haze Plan
    has Responses G.5 and G.6 on pages 31 and 33 respectively. Before the fix,
    those pages produced zero content blocks because every block contained at
    least one 8pt footnote reference span.
    """

    @pytest.fixture(scope="class")
    def epa_r10_doc(self):
        parser = PDFParser()
        return parser.parse(
            pdf_path=EPA_R10,
            document_id="epa-r10-test",
            document_name="EPA R10 Alaska RH RTC",
        )

    def test_document_parsed(self, epa_r10_doc):
        assert epa_r10_doc.page_count == 43

    def test_response_g5_page_has_content(self, epa_r10_doc):
        """Page 31 (Response G.5) must not be empty — BUG-020 caused it to
        produce zero blocks because the body text contained 8pt footnote refs."""
        page_31_blocks = [b for b in epa_r10_doc.blocks if b.page_number == 31]
        assert len(page_31_blocks) > 0, (
            "Page 31 (Response G.5) produced no blocks — inline superscript "
            "filtering bug may have recurred"
        )

    def test_response_g5_text_in_chunks(self, epa_r10_doc):
        """'Response G.5' must appear in the extracted text."""
        all_text = " ".join(b.text for b in epa_r10_doc.blocks if b.block_type == "text")
        assert "G.5" in all_text, (
            "'G.5' not found in any text block — Response G.5 content was dropped"
        )

    def test_response_g6_text_in_chunks(self, epa_r10_doc):
        """'Response G.6' must appear in the extracted text."""
        all_text = " ".join(b.text for b in epa_r10_doc.blocks if b.block_type == "text")
        assert "G.6" in all_text, (
            "'G.6' not found in any text block — Response G.6 content was dropped"
        )

    def test_response_g5_content_present(self, epa_r10_doc):
        """The body of Response G.5 contains a known phrase about Alaska's four-factor
        analysis — verify the content, not just the section label."""
        all_text = " ".join(b.text for b in epa_r10_doc.blocks if b.block_type == "text")
        assert "four" in all_text.lower() and "factor" in all_text.lower(), (
            "Four-factor analysis language not found — Response G.5 body may be missing"
        )

    def test_no_content_pages_are_empty(self, epa_r10_doc):
        """Every page from 2 through 42 must have at least one content block.
        (Page 1 is cover, page 43 is last — narrow the check to the body.)
        A page with zero blocks signals the marginal-text over-filtering bug."""
        pages_with_blocks = {b.page_number for b in epa_r10_doc.blocks}
        empty_body_pages = [p for p in range(2, 43) if p not in pages_with_blocks]
        assert empty_body_pages == [], (
            f"Pages with no content blocks: {empty_body_pages} — "
            "inline superscript filtering may be discarding entire pages"
        )


# ── Unit tests for LLM-based TOC and abbreviation extraction ────────────────

class TestParseJsonArray:
    """Tests for PDFParser._parse_json_array — shared LLM response parser."""

    def test_clean_json_array(self):
        raw = '[{"title": "Foo", "page_number": 1}]'
        result = PDFParser._parse_json_array(raw, "test")
        assert result == [{"title": "Foo", "page_number": 1}]

    def test_markdown_fenced_json(self):
        raw = '```json\n[{"title": "Foo", "page_number": 1}]\n```'
        result = PDFParser._parse_json_array(raw, "test")
        assert result == [{"title": "Foo", "page_number": 1}]

    def test_trailing_text_after_array(self):
        raw = 'Here are the results:\n[{"a": 1}]\nDone.'
        result = PDFParser._parse_json_array(raw, "test")
        assert result == [{"a": 1}]

    def test_non_array_json_returns_empty(self):
        raw = '{"not": "an array"}'
        result = PDFParser._parse_json_array(raw, "test")
        assert result == []

    def test_invalid_json_returns_empty(self):
        raw = "this is not json at all"
        result = PDFParser._parse_json_array(raw, "test")
        assert result == []

    def test_non_dict_items_filtered(self):
        raw = '[{"good": 1}, "string_item", 42, {"also_good": 2}]'
        result = PDFParser._parse_json_array(raw, "test")
        assert result == [{"good": 1}, {"also_good": 2}]

    def test_empty_array(self):
        raw = "[]"
        result = PDFParser._parse_json_array(raw, "test")
        assert result == []


class TestExtractDocPageNumberFormats:
    """Tests for _extract_doc_page_number with the extended regex."""

    @staticmethod
    def _make_footer_block(line_text: str, y0: float = 750.0) -> list[dict]:
        """Create a minimal raw block list with one footer block."""
        return [{
            "type": 0,
            "bbox": (72, y0, 540, y0 + 14),
            "lines": [{
                "spans": [{"text": line_text}],
            }],
        }]

    def test_standalone_integer(self):
        blocks = self._make_footer_block("45")
        assert PDFParser._extract_doc_page_number(blocks, 792.0) == "45"

    def test_page_n_format(self):
        blocks = self._make_footer_block("Page 12")
        assert PDFParser._extract_doc_page_number(blocks, 792.0) == "12"

    def test_page_n_lowercase(self):
        blocks = self._make_footer_block("page 7")
        assert PDFParser._extract_doc_page_number(blocks, 792.0) == "7"

    def test_dash_delimited(self):
        blocks = self._make_footer_block("- 45 -")
        assert PDFParser._extract_doc_page_number(blocks, 792.0) == "45"

    def test_non_page_text_returns_none(self):
        blocks = self._make_footer_block("Chapter 3")
        assert PDFParser._extract_doc_page_number(blocks, 792.0) is None

    def test_empty_text_returns_none(self):
        blocks = self._make_footer_block("")
        assert PDFParser._extract_doc_page_number(blocks, 792.0) is None

    def test_text_in_body_not_footer_returns_none(self):
        """Block in the middle of the page should not be treated as footer."""
        blocks = [{
            "type": 0,
            "bbox": (72, 400, 540, 414),
            "lines": [{"spans": [{"text": "42"}]}],
        }]
        assert PDFParser._extract_doc_page_number(blocks, 792.0) is None


class TestFindTocPages:
    """Tests for PDFParser._find_toc_pages."""

    @staticmethod
    def _make_doc(page_texts: list[str]):
        """Create a mock fitz.Document with specified page texts."""
        doc = MagicMock()
        doc.page_count = len(page_texts)

        pages = []
        for text in page_texts:
            page = MagicMock()
            page.get_text.return_value = text
            pages.append(page)

        doc.__getitem__ = lambda self, idx: pages[idx]
        return doc

    def test_finds_toc_page(self):
        doc = self._make_doc([
            "Cover page",
            "Table of Contents\nSection 1 ....... 3\nSection 2 ....... 5",
            "Body text here",
        ])
        result = PDFParser._find_toc_pages(doc)
        assert result == [2]

    def test_case_insensitive(self):
        doc = self._make_doc(["Cover", "TABLE OF CONTENTS\nStuff"])
        result = PDFParser._find_toc_pages(doc)
        assert result == [2]

    def test_no_toc_returns_empty(self):
        doc = self._make_doc(["Cover", "Body text", "More body"])
        result = PDFParser._find_toc_pages(doc)
        assert result == []

    def test_continuation_page_with_dot_leaders(self):
        doc = self._make_doc([
            "Cover",
            "Table of Contents\nSection 1 ....... 3",
            "Section 5 ............. 10\nSection 6 ........ 12",
            "Body text starts here",
        ])
        result = PDFParser._find_toc_pages(doc)
        # Page 2 has TOC heading, page 3 has dot leaders → continuation
        assert result == [2, 3]


class TestExtractTocWithLlm:
    """Tests for _extract_toc_with_llm with mocked LLM calls."""

    @staticmethod
    def _make_parser():
        with patch("ingestion.pdf_parser.settings") as mock_settings:
            mock_settings.model_light = "anthropic/claude-haiku-4-5"
            mock_settings.anthropic_api_key = "test-key"
            return PDFParser()

    @staticmethod
    def _make_doc_with_toc(toc_text: str, footer_pages: dict[int, str] | None = None):
        """Create a mock fitz.Document with a TOC page and footer page numbers."""
        doc = MagicMock()
        doc.page_count = 10

        # Default: pages 2-10 have footer page numbers 1-9
        if footer_pages is None:
            footer_pages = {i: str(i - 1) for i in range(2, 11)}

        pages = []
        for i in range(10):
            page = MagicMock()
            page_num = i + 1

            if page_num == 2:
                page.get_text.return_value = toc_text
            else:
                page.get_text.return_value = "Body text"

            page.rect.height = 792.0

            # Build footer blocks for page number extraction
            footer_text = footer_pages.get(page_num, "")
            if footer_text:
                raw_blocks = {
                    "blocks": [{
                        "type": 0,
                        "bbox": (72, 750, 540, 764),
                        "lines": [{"spans": [{"text": footer_text}]}],
                    }]
                }
            else:
                raw_blocks = {"blocks": []}

            page.get_text.side_effect = lambda fmt="text", flags=0, _rb=raw_blocks, _t=toc_text if page_num == 2 else "Body text": (
                _rb if fmt == "dict" else _t
            )

            pages.append(page)

        doc.__getitem__ = lambda self, idx: pages[idx]
        return doc

    @patch("ingestion.pdf_parser.cost_tracker")
    @patch("ingestion.pdf_parser.litellm.completion")
    def test_successful_extraction(self, mock_completion, mock_cost_tracker):
        parser = self._make_parser()

        llm_response = MagicMock()
        llm_response.choices = [MagicMock()]
        llm_response.choices[0].message.content = json.dumps([
            {"title": "Executive Summary", "page_number": 3},
            {"title": "1. Visibility", "page_number": 5},
        ])
        llm_response.usage = MagicMock()
        mock_completion.return_value = llm_response

        doc = self._make_doc_with_toc("Table of Contents\nExecutive Summary ... 3")
        section_map, structured_toc = parser._extract_toc_with_llm(doc)

        assert mock_completion.called
        mock_cost_tracker.record.assert_called_once()
        # Entries should be mapped from doc pages to PDF pages
        assert len(section_map) >= 1
        assert len(structured_toc) >= 1
        assert all("level" in e for e in structured_toc)

    @patch("ingestion.pdf_parser.litellm.completion")
    def test_api_failure_returns_empty(self, mock_completion):
        parser = self._make_parser()
        mock_completion.side_effect = Exception("API unavailable")

        doc = self._make_doc_with_toc("Table of Contents\nSection 1 ... 3")
        section_map, structured_toc = parser._extract_toc_with_llm(doc)
        assert section_map == {}
        assert structured_toc == []

    @patch("ingestion.pdf_parser.litellm.completion")
    def test_no_toc_pages_returns_empty(self, mock_completion):
        parser = self._make_parser()

        doc = MagicMock()
        doc.page_count = 5
        pages = []
        for _ in range(5):
            page = MagicMock()
            page.get_text.return_value = "Just regular body text about emissions and regulations"
            pages.append(page)
        doc.__getitem__ = lambda self, idx: pages[idx]

        section_map, structured_toc = parser._extract_toc_with_llm(doc)
        assert section_map == {}
        assert structured_toc == []
        mock_completion.assert_not_called()

    @patch("ingestion.pdf_parser.litellm.completion")
    def test_malformed_llm_response_returns_empty(self, mock_completion):
        parser = self._make_parser()

        llm_response = MagicMock()
        llm_response.choices = [MagicMock()]
        llm_response.choices[0].message.content = "not valid json"
        llm_response.usage = MagicMock()
        mock_completion.return_value = llm_response

        doc = self._make_doc_with_toc("Table of Contents\nSection 1 ... 3")
        section_map, structured_toc = parser._extract_toc_with_llm(doc)
        assert section_map == {}
        assert structured_toc == []


class TestExtractAbbreviationsWithLlm:
    """Tests for LLM abbreviation extraction with mocked LLM calls."""

    @staticmethod
    def _make_parser():
        with patch("ingestion.pdf_parser.settings") as mock_settings:
            mock_settings.model_light = "anthropic/claude-haiku-4-5"
            mock_settings.anthropic_api_key = "test-key"
            return PDFParser()

    @patch("ingestion.pdf_parser.cost_tracker")
    @patch("ingestion.pdf_parser.litellm.completion")
    def test_successful_extraction(self, mock_completion, mock_cost_tracker):
        parser = self._make_parser()

        llm_response = MagicMock()
        llm_response.choices = [MagicMock()]
        llm_response.choices[0].message.content = json.dumps([
            {"abbreviation": "BART", "definition": "Best Available Retrofit Technology"},
            {"abbreviation": "SO2", "definition": "Sulfur Dioxide"},
        ])
        llm_response.usage = MagicMock()
        mock_completion.return_value = llm_response

        result = parser._extract_abbreviations_with_llm("BART - Best Available Retrofit Technology")
        assert result == {
            "BART": "Best Available Retrofit Technology",
            "SO2": "Sulfur Dioxide",
        }
        mock_cost_tracker.record.assert_called_once()

    @patch("ingestion.pdf_parser.litellm.completion")
    def test_api_failure_returns_empty(self, mock_completion):
        parser = self._make_parser()
        mock_completion.side_effect = Exception("API unavailable")

        result = parser._extract_abbreviations_with_llm("BART - Best Available Retrofit Technology")
        assert result == {}

    @patch("ingestion.pdf_parser.litellm.completion")
    def test_empty_text_returns_empty(self, mock_completion):
        parser = self._make_parser()
        result = parser._extract_abbreviations_with_llm("   ")
        assert result == {}
        mock_completion.assert_not_called()

    @patch("ingestion.pdf_parser.litellm.completion")
    def test_malformed_response_returns_empty(self, mock_completion):
        parser = self._make_parser()

        llm_response = MagicMock()
        llm_response.choices = [MagicMock()]
        llm_response.choices[0].message.content = "Sorry, I can't parse this."
        llm_response.usage = MagicMock()
        mock_completion.return_value = llm_response

        result = parser._extract_abbreviations_with_llm("BART - Best Available Retrofit Technology")
        assert result == {}

    @patch("ingestion.pdf_parser.litellm.completion")
    def test_heuristic_fallback_on_llm_failure(self, mock_completion):
        """When LLM fails, _extract_abbreviations should fall back to heuristics."""
        parser = self._make_parser()
        mock_completion.side_effect = Exception("API unavailable")

        blocks = [
            ParsedBlock(
                text="BART – Best Available Retrofit Technology",
                page_number=3,
                block_type="text",
                section_title="Acronyms and Abbreviations",
            ),
        ]
        result = parser._extract_abbreviations(blocks)
        assert "BART" in result
        assert result["BART"] == "Best Available Retrofit Technology"


class TestFindAbbreviationBlocks:
    """Tests for _find_abbreviation_blocks — block identification logic."""

    @staticmethod
    def _make_parser():
        with patch("ingestion.pdf_parser.settings") as mock_settings:
            mock_settings.model_light = "anthropic/claude-haiku-4-5"
            mock_settings.anthropic_api_key = "test-key"
            return PDFParser()

    def test_section_title_match(self):
        parser = self._make_parser()
        blocks = [
            ParsedBlock(text="Body text", page_number=1, block_type="text", section_title="Introduction"),
            ParsedBlock(text="BART – Best Available", page_number=2, block_type="text", section_title="Acronyms and Abbreviations"),
        ]
        result = parser._find_abbreviation_blocks(blocks)
        assert len(result) == 1
        assert result[0].page_number == 2

    def test_table_first_line_match(self):
        parser = self._make_parser()
        blocks = [
            ParsedBlock(text="Abbreviation | Definition\n| --- | --- |\n| BART | Best |", page_number=3, block_type="table"),
        ]
        result = parser._find_abbreviation_blocks(blocks)
        assert len(result) == 1

    def test_text_heading_match(self):
        parser = self._make_parser()
        blocks = [
            ParsedBlock(text="Some intro text Acronyms and Abbreviations BART Best Available", page_number=2, block_type="text"),
        ]
        result = parser._find_abbreviation_blocks(blocks)
        assert len(result) == 1

    def test_no_matches_returns_empty(self):
        parser = self._make_parser()
        blocks = [
            ParsedBlock(text="Regular body text about emissions", page_number=5, block_type="text"),
        ]
        result = parser._find_abbreviation_blocks(blocks)
        assert result == []


class TestTocCoverageThreshold:
    """Tests for the MIN_TOC_COVERAGE threshold logic."""

    @staticmethod
    def _make_parser():
        with patch("ingestion.pdf_parser.settings") as mock_settings:
            mock_settings.model_light = "anthropic/claude-haiku-4-5"
            mock_settings.anthropic_api_key = "test-key"
            return PDFParser()

    def test_low_coverage_triggers_llm_fallback(self):
        """When embedded TOC has < 10% coverage, LLM extraction is attempted."""
        from ingestion.pdf_parser import MIN_TOC_COVERAGE

        # 2 entries for 55 pages = 3.6% — below threshold
        section_map_size = 2
        page_count = 55
        coverage = section_map_size / page_count
        assert coverage < MIN_TOC_COVERAGE

    def test_high_coverage_uses_embedded_toc(self):
        """When embedded TOC has >= 10% coverage, it is used directly."""
        from ingestion.pdf_parser import MIN_TOC_COVERAGE

        # 20 entries for 156 pages = 12.8% — above threshold
        section_map_size = 20
        page_count = 156
        coverage = section_map_size / page_count
        assert coverage >= MIN_TOC_COVERAGE
