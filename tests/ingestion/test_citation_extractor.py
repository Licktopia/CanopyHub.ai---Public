"""
Tests for ingestion/citation_extractor.py.

All tests mock litellm.completion — no real API calls are made.

Structure:
  TestParseResponse     — JSON parsing, fence stripping, type classification
  TestFederalRegister   — FR-specific field extraction and page offset
  TestCFR               — CFR field extraction
  TestStateSIP          — State SIP field extraction
  TestReport            — Report field extraction
  TestExtract           — Full extract() loop with mocked litellm
  TestEdgeCases         — Empty text, malformed JSON, unknown types

Run: uv run pytest tests/ingestion/test_citation_extractor.py -v
"""

import json
from datetime import date
from unittest.mock import MagicMock, patch

import pytest

from ingestion.citation_extractor import CitationExtractor
from shared.models.schemas import (
    CitationMetadata,
    CitationType,
    FederalRegisterCitation,
    CFRCitation,
    StateSIPCitation,
    ReportCitation,
)


# ── Helpers ────────────────────────────────────────────────────────────────────

def _make_litellm_response(content: str) -> MagicMock:
    """Build a minimal LiteLLM-style response object."""
    msg = MagicMock()
    msg.content = content
    choice = MagicMock()
    choice.message = msg
    resp = MagicMock()
    resp.choices = [choice]
    resp.usage = None
    return resp


# ── TestParseResponse ──────────────────────────────────────────────────────────

class TestParseResponse:
    """Test the _parse_response() method directly."""

    def setup_method(self):
        self.extractor = CitationExtractor(model="claude-haiku-4-5-20251001")

    def test_valid_fr_json(self):
        content = json.dumps({
            "citation_type": "federal_register",
            "fields": {
                "volume": 88,
                "start_page": 36654,
                "end_page": 36700,
                "date": "2023-06-05",
                "title": "Regional Haze FIP for Hawaii",
                "anchor_pdf_page": 1,
            },
        })
        result = self.extractor._parse_response(content, "test-doc")
        assert result is not None
        assert result.citation_type == CitationType.FEDERAL_REGISTER
        assert result.federal_register is not None
        assert result.federal_register.volume == 88
        assert result.federal_register.start_page == 36654
        assert result.federal_register.date == date(2023, 6, 5)

    def test_markdown_fenced_json(self):
        content = "```json\n" + json.dumps({
            "citation_type": "report",
            "fields": {
                "author": "U.S. EPA",
                "title": "Technical Support Document",
                "date": "2022-01-15",
            },
        }) + "\n```"
        result = self.extractor._parse_response(content, "test-doc")
        assert result is not None
        assert result.citation_type == CitationType.REPORT

    def test_invalid_json_returns_none(self):
        result = self.extractor._parse_response("not json at all", "test-doc")
        assert result is None

    def test_unknown_type(self):
        content = json.dumps({"citation_type": "unknown", "fields": {}})
        result = self.extractor._parse_response(content, "test-doc")
        assert result is not None
        assert result.citation_type == CitationType.UNKNOWN

    def test_unrecognized_type_returns_unknown(self):
        content = json.dumps({"citation_type": "some_weird_type", "fields": {}})
        result = self.extractor._parse_response(content, "test-doc")
        assert result is not None
        assert result.citation_type == CitationType.UNKNOWN


# ── TestFederalRegister ────────────────────────────────────────────────────────

class TestFederalRegister:
    """Test Federal Register citation extraction."""

    def setup_method(self):
        self.extractor = CitationExtractor(model="claude-haiku-4-5-20251001")

    def test_page_offset_calculation(self):
        fields = {
            "volume": 88,
            "start_page": 36654,
            "end_page": None,
            "date": "2023-06-05",
            "title": "Test Rule",
            "anchor_pdf_page": 3,
        }
        result = self.extractor._parse_federal_register(fields, "test")
        assert result.federal_register is not None
        # fr_page_offset = start_page - anchor_pdf_page = 36654 - 3 = 36651
        assert result.federal_register.fr_page_offset == 36651

    def test_no_anchor_page(self):
        fields = {
            "volume": 88,
            "start_page": 36654,
            "date": "2023-06-05",
            "title": "Test Rule",
        }
        result = self.extractor._parse_federal_register(fields, "test")
        assert result.federal_register is not None
        assert result.federal_register.fr_page_offset is None

    def test_missing_required_field_returns_unknown(self):
        fields = {"volume": 88}  # Missing start_page, date, title
        result = self.extractor._parse_federal_register(fields, "test")
        assert result.citation_type == CitationType.UNKNOWN


# ── TestCFR ────────────────────────────────────────────────────────────────────

class TestCFR:
    """Test CFR citation extraction."""

    def setup_method(self):
        self.extractor = CitationExtractor(model="claude-haiku-4-5-20251001")

    def test_valid_cfr(self):
        fields = {
            "title_number": 40,
            "part": "51",
            "section": "308(d)(2)",
            "year": 2023,
        }
        result = self.extractor._parse_cfr(fields, "test")
        assert result.citation_type == CitationType.CFR
        assert result.cfr is not None
        assert result.cfr.title_number == 40
        assert result.cfr.part == "51"
        assert result.cfr.section == "308(d)(2)"

    def test_cfr_without_section(self):
        fields = {
            "title_number": 40,
            "part": "51",
            "year": 2023,
        }
        result = self.extractor._parse_cfr(fields, "test")
        assert result.cfr is not None
        assert result.cfr.section is None


# ── TestStateSIP ───────────────────────────────────────────────────────────────

class TestStateSIP:
    """Test state SIP citation extraction."""

    def setup_method(self):
        self.extractor = CitationExtractor(model="claude-haiku-4-5-20251001")

    def test_valid_state_sip(self):
        fields = {
            "state": "Hawaii",
            "agency": "Department of Health",
            "title": "Hawaii Regional Haze SIP",
            "date": "2023-01-15",
        }
        result = self.extractor._parse_state_sip(fields, "test")
        assert result.citation_type == CitationType.STATE_SIP
        assert result.state_sip is not None
        assert result.state_sip.state == "Hawaii"
        assert result.state_sip.date == date(2023, 1, 15)

    def test_with_fr_approval(self):
        fields = {
            "state": "Hawaii",
            "agency": "Department of Health",
            "title": "Hawaii Regional Haze SIP",
            "date": "2023-01-15",
            "fr_approval_cite": "88 Fed. Reg. 36,654",
        }
        result = self.extractor._parse_state_sip(fields, "test")
        assert result.state_sip is not None
        assert result.state_sip.fr_approval_cite == "88 Fed. Reg. 36,654"


# ── TestReport ─────────────────────────────────────────────────────────────────

class TestReport:
    """Test report citation extraction."""

    def setup_method(self):
        self.extractor = CitationExtractor(model="claude-haiku-4-5-20251001")

    def test_valid_report(self):
        fields = {
            "author": "U.S. EPA",
            "title": "Technical Support Document for Regional Haze",
            "date": "2022-06-01",
        }
        result = self.extractor._parse_report(fields, "test")
        assert result.citation_type == CitationType.REPORT
        assert result.report is not None
        assert result.report.author == "U.S. EPA"
        assert result.report.url is None

    def test_with_url(self):
        fields = {
            "author": "U.S. EPA",
            "title": "Technical Support Document",
            "date": "2022-06-01",
            "url": "https://www.epa.gov/example",
        }
        result = self.extractor._parse_report(fields, "test")
        assert result.report is not None
        assert result.report.url == "https://www.epa.gov/example"


# ── TestExtract (full loop) ───────────────────────────────────────────────────

class TestExtract:
    """Test the full extract() method with mocked LiteLLM."""

    @patch("ingestion.citation_extractor.litellm.completion")
    def test_extract_federal_register(self, mock_completion):
        mock_completion.return_value = _make_litellm_response(json.dumps({
            "citation_type": "federal_register",
            "fields": {
                "volume": 88,
                "start_page": 36654,
                "end_page": 36700,
                "date": "2023-06-05",
                "title": "Regional Haze Federal Implementation Plan for Hawaii",
                "anchor_pdf_page": 1,
            },
        }))
        extractor = CitationExtractor(model="claude-haiku-4-5-20251001")
        result = extractor.extract(
            first_pages_text="Federal Register / Vol. 88, No. 107...",
            document_name="88 FR 36654",
        )
        assert result is not None
        assert result.citation_type == CitationType.FEDERAL_REGISTER
        assert result.federal_register.volume == 88
        mock_completion.assert_called_once()

    @patch("ingestion.citation_extractor.litellm.completion")
    def test_extract_empty_text_returns_none(self, mock_completion):
        extractor = CitationExtractor(model="claude-haiku-4-5-20251001")
        result = extractor.extract(
            first_pages_text="   ",
            document_name="Empty Doc",
        )
        assert result is None
        mock_completion.assert_not_called()

    @patch("ingestion.citation_extractor.litellm.completion")
    def test_extract_llm_exception_returns_none(self, mock_completion):
        mock_completion.side_effect = RuntimeError("API down")
        extractor = CitationExtractor(model="claude-haiku-4-5-20251001")
        result = extractor.extract(
            first_pages_text="Some text",
            document_name="Broken Doc",
        )
        assert result is None

    @patch("ingestion.citation_extractor.litellm.completion")
    def test_extract_invalid_json_returns_none(self, mock_completion):
        mock_completion.return_value = _make_litellm_response("I don't know what this is")
        extractor = CitationExtractor(model="claude-haiku-4-5-20251001")
        result = extractor.extract(
            first_pages_text="Some document text",
            document_name="Confusing Doc",
        )
        assert result is None

    @patch("ingestion.citation_extractor.litellm.completion")
    def test_verified_defaults_to_false(self, mock_completion):
        mock_completion.return_value = _make_litellm_response(json.dumps({
            "citation_type": "report",
            "fields": {
                "author": "EPA",
                "title": "Test Report",
                "date": "2023-01-01",
            },
        }))
        extractor = CitationExtractor(model="claude-haiku-4-5-20251001")
        result = extractor.extract(
            first_pages_text="EPA Technical Report...",
            document_name="Test Report",
        )
        assert result is not None
        assert result.verified is False


# ── TestCitationMetadata serialization ─────────────────────────────────────────

class TestCitationMetadataSerialization:
    """Test that CitationMetadata round-trips through JSON (for DB storage)."""

    def test_federal_register_round_trip(self):
        meta = CitationMetadata(
            citation_type=CitationType.FEDERAL_REGISTER,
            federal_register=FederalRegisterCitation(
                volume=88,
                start_page=36654,
                end_page=36700,
                date=date(2023, 6, 5),
                title="Regional Haze FIP for Hawaii",
                fr_page_offset=36653,
            ),
        )
        dumped = meta.model_dump(mode="json")
        restored = CitationMetadata(**dumped)
        assert restored.citation_type == CitationType.FEDERAL_REGISTER
        assert restored.federal_register.volume == 88
        assert restored.federal_register.date == date(2023, 6, 5)
        assert restored.federal_register.fr_page_offset == 36653

    def test_unknown_type_round_trip(self):
        meta = CitationMetadata(citation_type=CitationType.UNKNOWN)
        dumped = meta.model_dump(mode="json")
        restored = CitationMetadata(**dumped)
        assert restored.citation_type == CitationType.UNKNOWN
        assert restored.federal_register is None

    def test_page_offset_round_trip(self):
        meta = CitationMetadata(
            citation_type=CitationType.REPORT,
            report=ReportCitation(
                author="U.S. EPA",
                title="Technical Support Document",
                date=date(2022, 6, 1),
            ),
            page_offset=3,
        )
        dumped = meta.model_dump(mode="json")
        restored = CitationMetadata(**dumped)
        assert restored.page_offset == 3

    def test_page_offset_defaults_to_none(self):
        meta = CitationMetadata(citation_type=CitationType.UNKNOWN)
        assert meta.page_offset is None


# ── TestDateParsing ────────────────────────────────────────────────────────────

class TestDateParsing:
    """Test the flexible _parse_date function."""

    def test_iso_format(self):
        from ingestion.citation_extractor import _parse_date
        assert _parse_date("2023-06-05") == date(2023, 6, 5)

    def test_long_month_day_year(self):
        from ingestion.citation_extractor import _parse_date
        assert _parse_date("June 5, 2023") == date(2023, 6, 5)

    def test_long_month_year_only(self):
        from ingestion.citation_extractor import _parse_date
        assert _parse_date("January 2023") == date(2023, 1, 1)

    def test_short_month_year(self):
        from ingestion.citation_extractor import _parse_date
        assert _parse_date("Jan 2023") == date(2023, 1, 1)

    def test_short_month_dot_year(self):
        from ingestion.citation_extractor import _parse_date
        assert _parse_date("Jan. 2023") == date(2023, 1, 1)

    def test_year_only(self):
        from ingestion.citation_extractor import _parse_date
        assert _parse_date("2023") == date(2023, 1, 1)

    def test_invalid_raises(self):
        from ingestion.citation_extractor import _parse_date
        with pytest.raises(ValueError):
            _parse_date("not a date")
