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

from app.ingestion.pdf_parser import PDFParser
from app.models.schemas import DocumentType, ParsedDocument, ParsedBlock

# Path to the test fixture — the real Hawaii SIP
HAWAII_SIP = Path("data/documents/Hawaii-2024-SIP-Revision.pdf")

# Skip all tests in this file if the PDF isn't present
pytestmark = pytest.mark.skipif(
    not HAWAII_SIP.exists(),
    reason="Hawaii SIP PDF not found in data/documents/ — add it to run parser tests",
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
