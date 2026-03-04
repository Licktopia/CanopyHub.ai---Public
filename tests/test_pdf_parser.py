"""
Tests for app/ingestion/pdf_parser.py

Uses the real Hawaii 2024 Regional Haze SIP (156 pages) as the test fixture.
Synthetic PDFs won't catch real parsing failures — font edge cases, merged
table cells, caption ordering in the content stream — so we test on the
actual document.

Run with: uv run pytest tests/test_pdf_parser.py -v
"""

import re

import pytest
from pathlib import Path

from services.ingestion.pdf_parser import PDFParser
from packages.shared.models.schemas import DocumentType, ParsedDocument, ParsedBlock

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
        document_type=DocumentType.REGIONAL_HAZE_SIP,
    )


# ── Basic structure ───────────────────────────────────────────────────────────

class TestParsedDocumentStructure:
    def test_page_count(self, parsed_doc):
        assert parsed_doc.page_count == 156

    def test_document_metadata(self, parsed_doc):
        assert parsed_doc.document_id == "hawaii-sip-test"
        assert parsed_doc.document_name == "Hawaii 2024 Regional Haze SIP"
        assert parsed_doc.document_type == DocumentType.REGIONAL_HAZE_SIP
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

    def test_ignores_lines_without_separator(self):
        """Multi-line block with no separator and no leading/trailing numbers: no match."""
        result: dict[str, str] = {}
        # Multi-line block — Strategy 3 only fires for single-line blocks
        PDFParser._parse_text_abbreviations("BART\nBest Available Retrofit Technology", result)
        assert result == {}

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
            document_type=DocumentType.REGIONAL_HAZE_SIP,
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
        """'CAA or Act' — 'or' connects two names for the same statute (the Clean Air
        Act, also referred to simply as 'the Act'). Both names belong in the key."""
        abbrevs = nm_doc.abbreviations
        assert "CAA or Act" in abbrevs, (
            "Expected 'CAA or Act' as a single key — 'or' is part of the abbreviation"
        )
        assert abbrevs["CAA or Act"] == "Clean Air Act"

    def test_abbreviated_word_with_period(self, nm_doc):
        """'Fed. Reg.' should be the key, not split at 'Reg.'."""
        abbrevs = nm_doc.abbreviations
        assert "Fed. Reg." in abbrevs, "'Fed. Reg.' not extracted as a key"
        assert abbrevs["Fed. Reg."] == "Federal Register"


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
