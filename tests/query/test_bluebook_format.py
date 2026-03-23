"""
Tests for query/bluebook_format.py — deterministic Bluebook citation formatting.

Covers all four document types, pinpoint page logic, and fallback behavior.

Run: uv run pytest tests/query/test_bluebook_format.py -v
"""

from datetime import date

from query.bluebook_format import format_bluebook_citation
from shared.models.schemas import (
    CFRCitation,
    CitationMetadata,
    CitationType,
    FederalRegisterCitation,
    ReportCitation,
    StateSIPCitation,
)


class TestFederalRegisterFormat:
    """Test Bluebook formatting for Federal Register documents."""

    def test_basic_fr_citation(self):
        meta = CitationMetadata(
            citation_type=CitationType.FEDERAL_REGISTER,
            federal_register=FederalRegisterCitation(
                volume=88,
                start_page=36654,
                end_page=36700,
                date=date(2023, 6, 5),
                title="Regional Haze FIP for Hawaii",
            ),
        )
        result = format_bluebook_citation("Test Doc", [1], ["1"], meta)
        assert result == "88 Fed. Reg. 36,654 (June 5, 2023)"

    def test_fr_with_pinpoint_page(self):
        meta = CitationMetadata(
            citation_type=CitationType.FEDERAL_REGISTER,
            federal_register=FederalRegisterCitation(
                volume=88,
                start_page=36654,
                date=date(2023, 6, 5),
                title="Regional Haze FIP",
                fr_page_offset=36653,  # anchor_page=1, start_page=36654
            ),
        )
        # PDF page 5 → FR page 36653 + 5 = 36658
        result = format_bluebook_citation("Test Doc", [5], ["5"], meta)
        assert result == "88 Fed. Reg. 36,654, 36,658 (June 5, 2023)"

    def test_fr_pinpoint_same_as_start_omitted(self):
        meta = CitationMetadata(
            citation_type=CitationType.FEDERAL_REGISTER,
            federal_register=FederalRegisterCitation(
                volume=88,
                start_page=36654,
                date=date(2023, 6, 5),
                title="Test",
                fr_page_offset=36653,
            ),
        )
        # PDF page 1 → FR page 36654 = same as start_page → no pinpoint
        result = format_bluebook_citation("Test Doc", [1], None, meta)
        assert result == "88 Fed. Reg. 36,654 (June 5, 2023)"


class TestCFRFormat:
    """Test Bluebook formatting for CFR citations."""

    def test_cfr_with_section(self):
        meta = CitationMetadata(
            citation_type=CitationType.CFR,
            cfr=CFRCitation(title_number=40, part="51", section="308(d)(2)", year=2023),
        )
        result = format_bluebook_citation("CFR Doc", [1], None, meta)
        assert result == "40 C.F.R. § 51.308(d)(2) (2023)"

    def test_cfr_without_section(self):
        meta = CitationMetadata(
            citation_type=CitationType.CFR,
            cfr=CFRCitation(title_number=40, part="51", year=2023),
        )
        result = format_bluebook_citation("CFR Doc", [1], None, meta)
        assert result == "40 C.F.R. § 51 (2023)"


class TestStateSIPFormat:
    """Test Bluebook formatting for state SIP citations."""

    def test_basic_sip(self):
        meta = CitationMetadata(
            citation_type=CitationType.STATE_SIP,
            state_sip=StateSIPCitation(
                state="Hawaii",
                agency="Department of Health",
                title="Hawaii Regional Haze SIP",
                date=date(2023, 1, 15),
            ),
        )
        result = format_bluebook_citation("Hawaii SIP", [1], ["1"], meta)
        assert "Department of Health, Hawaii Regional Haze SIP" in result
        assert "Jan. 2023" in result

    def test_sip_with_page_offset(self):
        meta = CitationMetadata(
            citation_type=CitationType.STATE_SIP,
            state_sip=StateSIPCitation(
                state="Hawaii",
                agency="DOH",
                title="Hawaii SIP",
                date=date(2023, 1, 15),
            ),
            page_offset=2,  # PDF page 5 → printed page 3
        )
        result = format_bluebook_citation("Hawaii SIP", [5], None, meta)
        assert ", at 3" in result


class TestReportFormat:
    """Test Bluebook formatting for report citations."""

    def test_basic_report(self):
        meta = CitationMetadata(
            citation_type=CitationType.REPORT,
            report=ReportCitation(
                author="U.S. EPA",
                title="Technical Support Document for Regional Haze",
                date=date(2022, 6, 1),
            ),
        )
        result = format_bluebook_citation("TSD", [1], ["1"], meta)
        assert result == "U.S. EPA, Technical Support Document for Regional Haze, at 1 (Jun. 2022)"

    def test_report_with_no_pages(self):
        meta = CitationMetadata(
            citation_type=CitationType.REPORT,
            report=ReportCitation(
                author="U.S. EPA",
                title="TSD",
                date=date(2022, 6, 1),
            ),
        )
        result = format_bluebook_citation("TSD", [], None, meta)
        assert result == "U.S. EPA, TSD (Jun. 2022)"


class TestFallback:
    """Test fallback behavior when citation_metadata is missing or unknown."""

    def test_no_metadata(self):
        result = format_bluebook_citation("My Document", [5], ["12"], None)
        assert result == "My Document, at 12"

    def test_unknown_type(self):
        meta = CitationMetadata(citation_type=CitationType.UNKNOWN)
        result = format_bluebook_citation("My Document", [5], ["12"], meta)
        assert result == "My Document, at 12"

    def test_no_metadata_no_doc_pages(self):
        result = format_bluebook_citation("My Document", [5], None, None)
        assert result == "My Document, at 5"

    def test_no_metadata_no_pages_at_all(self):
        result = format_bluebook_citation("My Document", [], None, None)
        assert result == "My Document"


class TestExportIntegration:
    """Test _resolve_excerpt_tags adds bluebook_citation to sources."""

    def test_resolve_adds_bluebook_citation(self):
        from query.conversation_service import _resolve_excerpt_tags

        sources = [
            {
                "document_name": "EPA Proposal",
                "page_numbers": [5],
                "doc_page_numbers": ["12"],
                "text": "Some text here",
                "citation_metadata": {
                    "citation_type": "report",
                    "federal_register": None,
                    "cfr": None,
                    "state_sip": None,
                    "report": {
                        "author": "U.S. EPA",
                        "title": "Proposal for Hawaii",
                        "date": "2023-06-01",
                        "url": None,
                    },
                    "verified": False,
                    "page_offset": None,
                },
            },
        ]
        answer, inline = _resolve_excerpt_tags("See [Excerpt 1] for details.", sources)
        assert answer == "See (1) for details."
        assert 1 in inline
        assert "bluebook_citation" in inline[1]
        assert "U.S. EPA" in inline[1]["bluebook_citation"]

    def test_resolve_without_citation_metadata(self):
        from query.conversation_service import _resolve_excerpt_tags

        sources = [
            {
                "document_name": "Some Document",
                "page_numbers": [3],
                "doc_page_numbers": ["3"],
                "text": "Content",
            },
        ]
        answer, inline = _resolve_excerpt_tags("See [Excerpt 1].", sources)
        assert answer == "See (1)."
        assert 1 in inline
        assert "bluebook_citation" not in inline[1]

    def test_resolve_with_invalid_citation_metadata(self):
        from query.conversation_service import _resolve_excerpt_tags

        sources = [
            {
                "document_name": "Bad Doc",
                "page_numbers": [1],
                "text": "Content",
                "citation_metadata": {"invalid": "data"},
            },
        ]
        # Should not crash — graceful fallback
        answer, inline = _resolve_excerpt_tags("See [Excerpt 1].", sources)
        assert answer == "See (1)."
        assert 1 in inline
        assert "bluebook_citation" not in inline[1]
