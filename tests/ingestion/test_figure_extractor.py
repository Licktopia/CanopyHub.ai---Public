"""
Tests for app/ingestion/figure_extractor.py.

Structure:
  TestParseFigureJson   — unit tests for JSON parsing (no I/O)
  TestBuildPageMeta     — unit tests for page metadata extraction
  TestMakeFigureChunk   — unit tests for chunk construction
  TestExtractFigures    — unit tests with mocked LiteLLM (no PDF I/O)
  TestFigureExtractorIntegration — slow end-to-end test with real PDF + real API

Run unit tests:   uv run pytest tests/test_figure_extractor.py -v
Run integration:  uv run pytest tests/test_figure_extractor.py -m slow -v
"""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from ingestion.figure_extractor import (
    FigureExtractor,
    _build_vision_call_args,
    _is_anthropic_model,
)
from shared.observability import AnthropicUsageAdapter as _AnthropicUsageAdapter
from shared.models.schemas import (
    ChunkType,
    ParsedBlock,
    ParsedDocument,
)


# ── Helpers ────────────────────────────────────────────────────────────────────

def _make_parsed_doc(
    document_id: str = "doc1",
    blocks: list[ParsedBlock] | None = None,
) -> ParsedDocument:
    if blocks is None:
        blocks = [
            ParsedBlock(
                text="Some legal text about BART.",
                page_number=1,
                block_type="text",
                section_title="Section 1",
                doc_page_number="1",
            )
        ]
    return ParsedDocument(
        document_id=document_id,
        filename="test.pdf",
        document_name="Test SIP",
        page_count=5,
        blocks=blocks,
    )


def _make_image_block(page_number: int, doc_page_number: str | None = None) -> ParsedBlock:
    return ParsedBlock(
        text=f"[Figure, page {page_number}] Figure caption",
        page_number=page_number,
        block_type="image",
        section_title=f"Section on page {page_number}",
        doc_page_number=doc_page_number or str(page_number),
        has_figure=True,
        figure_caption="Figure caption",
    )


# ── Vision Call Args Tests ─────────────────────────────────────────────────────

class TestVisionCallArgs:
    """Unit tests for _build_vision_call_args(), _is_anthropic_model(), and _AnthropicUsageAdapter."""

    # ── _is_anthropic_model ────────────────────────────────────────────────────

    def test_anthropic_prefix_is_anthropic(self):
        assert _is_anthropic_model("anthropic/claude-haiku-4-5") is True

    def test_claude_prefix_is_anthropic(self):
        assert _is_anthropic_model("claude-sonnet-4-6") is True

    def test_openai_is_not_anthropic(self):
        assert _is_anthropic_model("openai/gpt-4o") is False

    def test_empty_string_is_not_anthropic(self):
        assert _is_anthropic_model("") is False

    # ── _AnthropicUsageAdapter ─────────────────────────────────────────────────
    # The adapter maps Anthropic SDK field names (input_tokens/output_tokens) to
    # cost_tracker's expected names (prompt_tokens/completion_tokens).

    def test_adapter_maps_token_fields(self):
        adapter = _AnthropicUsageAdapter(
            prompt_tokens=100,
            completion_tokens=50,
            cache_read_input_tokens=200,
            cache_creation_input_tokens=300,
        )
        assert adapter.prompt_tokens == 100
        assert adapter.completion_tokens == 50
        assert adapter.cache_read_input_tokens == 200
        assert adapter.cache_creation_input_tokens == 300

    def test_adapter_zero_cache_tokens_by_default(self):
        """Zero cache tokens mean no caching — should not raise."""
        adapter = _AnthropicUsageAdapter(
            prompt_tokens=100,
            completion_tokens=50,
            cache_read_input_tokens=0,
            cache_creation_input_tokens=0,
        )
        assert adapter.cache_read_input_tokens == 0
        assert adapter.cache_creation_input_tokens == 0

    # ── _build_vision_call_args — non-Anthropic (LiteLLM fallback) ───────────
    # For Anthropic models, _build_vision_call_args is bypassed entirely;
    # _call_anthropic_vision_direct is used instead. These tests cover the
    # non-Anthropic LiteLLM path.

    def test_non_anthropic_system_message_is_plain_string(self):
        msgs = _build_vision_call_args("abc", "Extract figures.", "openai/gpt-4o")
        system = msgs[0]
        assert system["role"] == "system"
        assert isinstance(system["content"], str)
        assert system["content"] == "Extract figures."

    def test_non_anthropic_user_message_contains_image(self):
        msgs = _build_vision_call_args("mybase64data", "prompt", "openai/gpt-4o")
        user = msgs[1]
        assert user["role"] == "user"
        assert user["content"][0]["type"] == "image_url"
        assert "mybase64data" in user["content"][0]["image_url"]["url"]


# ── JSON Parsing Tests ─────────────────────────────────────────────────────────

class TestParseFigureJson:
    def test_valid_json_array(self):
        raw = '[{"figure_label": "Fig 1", "figure_type": "chart", "caption": "Title", "description": "A bar chart."}]'
        result = FigureExtractor._parse_figure_json(raw, page_num=1)
        assert len(result) == 1
        assert result[0]["figure_label"] == "Fig 1"
        assert result[0]["description"] == "A bar chart."

    def test_empty_array(self):
        result = FigureExtractor._parse_figure_json("[]", page_num=1)
        assert result == []

    def test_markdown_wrapped_json(self):
        raw = '```json\n[{"description": "A map."}]\n```'
        result = FigureExtractor._parse_figure_json(raw, page_num=2)
        assert len(result) == 1
        assert result[0]["description"] == "A map."

    def test_markdown_wrapped_no_language_tag(self):
        raw = '```\n[{"description": "A chart."}]\n```'
        result = FigureExtractor._parse_figure_json(raw, page_num=3)
        assert len(result) == 1

    def test_invalid_json_returns_empty(self):
        result = FigureExtractor._parse_figure_json("not json at all", page_num=1)
        assert result == []

    def test_non_list_json_returns_empty(self):
        result = FigureExtractor._parse_figure_json('{"description": "oops"}', page_num=1)
        assert result == []

    def test_items_without_description_are_filtered(self):
        raw = '[{"figure_label": "Fig 1"}, {"description": "Valid figure."}]'
        result = FigureExtractor._parse_figure_json(raw, page_num=1)
        assert len(result) == 1
        assert result[0]["description"] == "Valid figure."

    def test_multiple_figures(self):
        raw = '[{"description": "Chart 1."}, {"description": "Map 2."}]'
        result = FigureExtractor._parse_figure_json(raw, page_num=1)
        assert len(result) == 2


# ── Page Metadata Tests ────────────────────────────────────────────────────────

class TestBuildPageMeta:
    def test_extracts_section_and_doc_page(self):
        blocks = [
            ParsedBlock(
                text="Text",
                page_number=5,
                block_type="text",
                section_title="Section 3",
                doc_page_number="42",
            )
        ]
        doc = _make_parsed_doc(blocks=blocks)
        meta = FigureExtractor._build_page_meta(doc)
        assert meta[5]["section_title"] == "Section 3"
        assert meta[5]["doc_page_number"] == "42"

    def test_first_block_per_page_wins(self):
        """When a page has multiple blocks, the first one's metadata is used."""
        blocks = [
            ParsedBlock(text="First", page_number=1, block_type="text",
                        section_title="First Section", doc_page_number="1"),
            ParsedBlock(text="Second", page_number=1, block_type="text",
                        section_title="Second Section", doc_page_number="1"),
        ]
        doc = _make_parsed_doc(blocks=blocks)
        meta = FigureExtractor._build_page_meta(doc)
        assert meta[1]["section_title"] == "First Section"

    def test_none_doc_page_preserved(self):
        """Pages without a printed page number (front matter) return None."""
        blocks = [
            ParsedBlock(text="Cover", page_number=1, block_type="text",
                        section_title=None, doc_page_number=None)
        ]
        doc = _make_parsed_doc(blocks=blocks)
        meta = FigureExtractor._build_page_meta(doc)
        assert meta[1]["doc_page_number"] is None

    def test_collects_image_entries(self):
        """Image block bboxes and captions are collected in page_meta."""
        blocks = [
            ParsedBlock(text="[Figure, page 1]", page_number=1,
                        block_type="image", section_title="S1",
                        doc_page_number="1", bbox=(50, 100, 400, 500),
                        figure_caption="Figure 1 — Emissions"),
        ]
        doc = _make_parsed_doc(blocks=blocks)
        meta = FigureExtractor._build_page_meta(doc)
        assert len(meta[1]["image_entries"]) == 1
        assert meta[1]["image_entries"][0][0] == (50, 100, 400, 500)
        assert "Figure 1" in meta[1]["image_entries"][0][1]
        assert meta[1]["table_entries"] == []

    def test_collects_complex_table_entries(self):
        """Complex table block bboxes and text are collected in page_meta."""
        blocks = [
            ParsedBlock(text="Table data", page_number=3,
                        block_type="table", section_title="S2",
                        doc_page_number="3", bbox=(10, 200, 550, 700),
                        is_complex_table=True),
        ]
        doc = _make_parsed_doc(blocks=blocks)
        meta = FigureExtractor._build_page_meta(doc)
        assert len(meta[3]["table_entries"]) == 1
        assert meta[3]["table_entries"][0] == ((10, 200, 550, 700), "Table data")
        assert meta[3]["image_entries"] == []

    def test_ignores_simple_table_bboxes(self):
        """Non-complex tables do not contribute to table_entries."""
        blocks = [
            ParsedBlock(text="Simple table", page_number=1,
                        block_type="table", section_title="S1",
                        doc_page_number="1", bbox=(10, 200, 550, 700),
                        is_complex_table=False),
        ]
        doc = _make_parsed_doc(blocks=blocks)
        meta = FigureExtractor._build_page_meta(doc)
        assert meta[1]["table_entries"] == []

    def test_ignores_blocks_without_bbox(self):
        """Blocks with bbox=None are not collected."""
        blocks = [
            ParsedBlock(text="[Figure, page 1]", page_number=1,
                        block_type="image", section_title="S1",
                        doc_page_number="1", bbox=None),
        ]
        doc = _make_parsed_doc(blocks=blocks)
        meta = FigureExtractor._build_page_meta(doc)
        assert meta[1]["image_entries"] == []

    def test_enriches_image_entries_with_nearby_text(self):
        """Text blocks near images are appended to image_entries text."""
        blocks = [
            ParsedBlock(text="[Figure, page 1]", page_number=1,
                        block_type="image", section_title="S1",
                        doc_page_number="1", bbox=(50, 100, 400, 500),
                        figure_caption="Figure 1"),
            ParsedBlock(text="Figure 1 shows NOX emissions over time.", page_number=1,
                        block_type="text", section_title="S1",
                        doc_page_number="1", bbox=(50, 505, 400, 530)),
        ]
        doc = _make_parsed_doc(blocks=blocks)
        meta = FigureExtractor._build_page_meta(doc)
        assert "NOX emissions" in meta[1]["image_entries"][0][1]


# ── Chunk Construction Tests ───────────────────────────────────────────────────

class TestMakeFigureChunk:
    def test_chunk_type_is_figure_description(self):
        doc = _make_parsed_doc()
        figure = {"figure_label": "Fig 1", "caption": "Title", "description": "A chart."}
        chunk = FigureExtractor._make_figure_chunk(
            figure=figure, page_num=5, doc_page_number="5",
            section_title="Section A", parsed_doc=doc, chunk_index=0,
        )
        assert chunk.metadata.chunk_type == ChunkType.FIGURE_DESCRIPTION

    def test_chunk_id_encodes_page_and_index(self):
        doc = _make_parsed_doc(document_id="abc")
        figure = {"description": "A map."}
        chunk = FigureExtractor._make_figure_chunk(
            figure=figure, page_num=17, doc_page_number="17",
            section_title=None, parsed_doc=doc, chunk_index=3,
        )
        assert chunk.metadata.chunk_id == "abc_fig_0017_03"

    def test_chunk_text_includes_label_caption_description(self):
        doc = _make_parsed_doc()
        figure = {
            "figure_label": "Figure 3.0-1",
            "caption": "Clearest Days Visibility",
            "description": "A stacked bar chart showing deciview values.",
        }
        chunk = FigureExtractor._make_figure_chunk(
            figure=figure, page_num=36, doc_page_number="36",
            section_title=None, parsed_doc=doc, chunk_index=0,
        )
        assert "Figure 3.0-1" in chunk.text
        assert "Clearest Days Visibility" in chunk.text
        assert "stacked bar chart" in chunk.text

    def test_caption_not_duplicated_when_same_as_label(self):
        doc = _make_parsed_doc()
        figure = {
            "figure_label": "Figure 1",
            "caption": "Figure 1",  # same as label
            "description": "A map.",
        }
        chunk = FigureExtractor._make_figure_chunk(
            figure=figure, page_num=1, doc_page_number="1",
            section_title=None, parsed_doc=doc, chunk_index=0,
        )
        # "Figure 1" should appear only once
        assert chunk.text.count("Figure 1") == 1

    def test_page_numbers_set_correctly(self):
        doc = _make_parsed_doc()
        figure = {"description": "A chart."}
        chunk = FigureExtractor._make_figure_chunk(
            figure=figure, page_num=42, doc_page_number="42",
            section_title=None, parsed_doc=doc, chunk_index=0,
        )
        assert chunk.metadata.page_numbers == [42]
        assert chunk.metadata.doc_page_numbers == ["42"]

    def test_none_doc_page_number(self):
        doc = _make_parsed_doc()
        figure = {"description": "A chart."}
        chunk = FigureExtractor._make_figure_chunk(
            figure=figure, page_num=1, doc_page_number=None,
            section_title=None, parsed_doc=doc, chunk_index=0,
        )
        assert chunk.metadata.doc_page_numbers is None

    def test_has_figure_is_true(self):
        doc = _make_parsed_doc()
        figure = {"description": "A chart.", "caption": "Some caption"}
        chunk = FigureExtractor._make_figure_chunk(
            figure=figure, page_num=1, doc_page_number="1",
            section_title=None, parsed_doc=doc, chunk_index=0,
        )
        assert chunk.metadata.has_figure is True
        assert chunk.metadata.figure_caption == "Some caption"

    def test_page_bboxes_passed_through(self):
        doc = _make_parsed_doc()
        figure = {"description": "A chart."}
        bboxes = {"5": (50.0, 100.0, 400.0, 500.0)}
        chunk = FigureExtractor._make_figure_chunk(
            figure=figure, page_num=5, doc_page_number="5",
            section_title=None, parsed_doc=doc, chunk_index=0,
            page_bboxes=bboxes,
        )
        assert chunk.metadata.page_bboxes == bboxes

    def test_page_bboxes_defaults_to_none(self):
        doc = _make_parsed_doc()
        figure = {"description": "A chart."}
        chunk = FigureExtractor._make_figure_chunk(
            figure=figure, page_num=5, doc_page_number="5",
            section_title=None, parsed_doc=doc, chunk_index=0,
        )
        assert chunk.metadata.page_bboxes is None


# ── extract_figures() with mocked Anthropic SDK ────────────────────────────────

_ZERO_USAGE = _AnthropicUsageAdapter(
    prompt_tokens=10, completion_tokens=5,
    cache_read_input_tokens=0, cache_creation_input_tokens=0,
)


class TestExtractFigures:
    """Unit tests for FigureExtractor.extract_figures() with mocked dependencies.

    Anthropic models (the default) bypass LiteLLM entirely — all mocks target
    _call_anthropic_vision_direct rather than litellm.completion.
    """

    def _sdk_return(self, content: str) -> tuple[str, _AnthropicUsageAdapter]:
        """Build a minimal return value for a mocked _call_anthropic_vision_direct."""
        return content, _ZERO_USAGE

    def test_returns_empty_when_no_image_pages(self, tmp_path):
        """Documents without image blocks should return [] without any API calls."""
        doc = _make_parsed_doc(blocks=[
            ParsedBlock(text="Text", page_number=1, block_type="text")
        ])
        pdf = tmp_path / "empty.pdf"
        pdf.write_bytes(b"%PDF placeholder")

        extractor = FigureExtractor()
        with patch("ingestion.figure_extractor._call_anthropic_vision_direct") as mock_sdk:
            chunks, error_count = extractor.extract_figures(pdf, doc)

        assert chunks == []
        assert error_count == 0
        mock_sdk.assert_not_called()

    def test_skips_pages_on_api_failure(self, tmp_path):
        """If the Vision API call raises, that page is skipped without failing ingestion."""
        image_block = _make_image_block(page_number=1)
        doc = _make_parsed_doc(blocks=[image_block])

        # Write a minimal valid PDF so fitz can open it
        import fitz
        fitz_doc = fitz.open()
        fitz_doc.new_page()
        pdf = tmp_path / "test.pdf"
        fitz_doc.save(str(pdf))
        fitz_doc.close()

        extractor = FigureExtractor()
        with patch("ingestion.figure_extractor._call_anthropic_vision_direct",
                   side_effect=Exception("API error")):
            chunks, error_count = extractor.extract_figures(pdf, doc)

        # Should return empty rather than raising; error counted
        assert chunks == []
        assert error_count == 1

    def test_skips_non_data_bearing_pages(self, tmp_path):
        """Pages where Vision returns [] produce no chunks."""
        image_block = _make_image_block(page_number=1)
        doc = _make_parsed_doc(blocks=[image_block])

        import fitz as fitz_lib
        fitz_doc = fitz_lib.open()
        fitz_doc.new_page()
        pdf = tmp_path / "test.pdf"
        fitz_doc.save(str(pdf))
        fitz_doc.close()

        extractor = FigureExtractor()
        with patch("ingestion.figure_extractor._call_anthropic_vision_direct",
                   return_value=self._sdk_return("[]")):
            chunks, error_count = extractor.extract_figures(pdf, doc)

        assert chunks == []
        assert error_count == 0

    def test_produces_one_chunk_per_figure(self, tmp_path):
        """Two figures on one page should produce two chunks."""
        image_block = _make_image_block(page_number=1, doc_page_number="1")
        doc = _make_parsed_doc(blocks=[image_block])

        import fitz as fitz_lib
        fitz_doc = fitz_lib.open()
        fitz_doc.new_page()
        pdf = tmp_path / "test.pdf"
        fitz_doc.save(str(pdf))
        fitz_doc.close()

        two_figures_json = (
            '[{"figure_label": "Fig 1", "figure_type": "chart", "description": "Bar chart."}, '
            '{"figure_label": "Fig 2", "figure_type": "map", "description": "Map of area."}]'
        )
        extractor = FigureExtractor()
        with patch("ingestion.figure_extractor._call_anthropic_vision_direct",
                   return_value=self._sdk_return(two_figures_json)):
            chunks, error_count = extractor.extract_figures(pdf, doc)

        assert len(chunks) == 2
        assert error_count == 0
        assert chunks[0].metadata.chunk_type == ChunkType.FIGURE_DESCRIPTION
        assert chunks[1].metadata.chunk_type == ChunkType.FIGURE_DESCRIPTION
        assert "Bar chart" in chunks[0].text
        assert "Map of area" in chunks[1].text

    def test_progress_callback_called(self, tmp_path):
        """on_progress should be called once per image page."""
        image_block = _make_image_block(page_number=1)
        doc = _make_parsed_doc(blocks=[image_block])

        import fitz as fitz_lib
        fitz_doc = fitz_lib.open()
        fitz_doc.new_page()
        pdf = tmp_path / "test.pdf"
        fitz_doc.save(str(pdf))
        fitz_doc.close()

        calls = []
        extractor = FigureExtractor()
        with patch("ingestion.figure_extractor._call_anthropic_vision_direct",
                   return_value=self._sdk_return("[]")):
            extractor.extract_figures(pdf, doc, on_progress=lambda p, t: calls.append((p, t)))

        assert calls == [(1, 1)]


# ── Integration Test ───────────────────────────────────────────────────────────

HAWAII_SIP = Path("data/documents/Hawaii-2024-SIP-Revision.pdf")


@pytest.mark.slow
class TestFigureExtractorIntegration:
    """
    End-to-end test: extract figures from the real Hawaii SIP using live Vision API.

    Requires ANTHROPIC_API_KEY in the environment and the Hawaii SIP PDF in
    data/documents/. Skipped if either is missing.

    Run with: uv run pytest tests/test_figure_extractor.py -m slow -v
    """

    @pytest.fixture(scope="class")
    def figure_chunks(self):
        if not HAWAII_SIP.exists():
            pytest.skip(f"Test PDF not found: {HAWAII_SIP}")

        from ingestion.pdf_parser import PDFParser

        parser = PDFParser()
        parsed_doc = parser.parse(
            pdf_path=HAWAII_SIP,
            document_id="hawaii_test",
            document_name="Hawaii 2024 SIP",
        )

        extractor = FigureExtractor()
        chunks = extractor.extract_figures(HAWAII_SIP, parsed_doc)
        return chunks

    def test_returns_multiple_chunks(self, figure_chunks):
        """The Hawaii SIP has 27 image pages — we should get at least several figure chunks."""
        assert len(figure_chunks) > 0, "Expected at least one figure chunk from the Hawaii SIP"

    def test_all_chunks_are_figure_description_type(self, figure_chunks):
        for chunk in figure_chunks:
            assert chunk.metadata.chunk_type == ChunkType.FIGURE_DESCRIPTION

    def test_all_chunks_have_page_numbers(self, figure_chunks):
        for chunk in figure_chunks:
            assert chunk.metadata.page_numbers, (
                f"Chunk {chunk.metadata.chunk_id} has empty page_numbers"
            )

    def test_all_chunks_have_non_empty_text(self, figure_chunks):
        for chunk in figure_chunks:
            assert chunk.text.strip(), (
                f"Chunk {chunk.metadata.chunk_id} has empty text"
            )

    def test_chunk_ids_are_unique(self, figure_chunks):
        ids = [c.metadata.chunk_id for c in figure_chunks]
        assert len(ids) == len(set(ids)), "Duplicate chunk IDs found"

    def test_chunks_reference_known_figures(self, figure_chunks):
        """Spot-check: Hawaii SIP page 36 has visibility bar charts — should be described."""
        page_36_chunks = [c for c in figure_chunks if 36 in c.metadata.page_numbers]
        assert page_36_chunks, "Expected figure chunks from page 36 (visibility charts)"
        combined_text = " ".join(c.text.lower() for c in page_36_chunks)
        # The charts on page 36 show deciview values and visibility data
        assert any(kw in combined_text for kw in ["deciview", "visibility", "chart", "extinction"]), (
            f"Expected visibility-related content from page 36 charts, got: {combined_text[:300]}"
        )


# ── Table JSON Parsing Tests ───────────────────────────────────────────────────

class TestParseTableJson:
    def test_valid_json_array(self):
        raw = '[{"table_label": "Table 6.6-1", "caption": "Controls", "data": "Plant A: NOX: 100"}]'
        result = FigureExtractor._parse_table_json(raw, page_num=112)
        assert len(result) == 1
        assert result[0]["table_label"] == "Table 6.6-1"
        assert result[0]["data"] == "Plant A: NOX: 100"

    def test_empty_array(self):
        result = FigureExtractor._parse_table_json("[]", page_num=112)
        assert result == []

    def test_markdown_wrapped_json(self):
        raw = "```json\n[{\"data\": \"Plant A: NOX: 100\"}]\n```"
        result = FigureExtractor._parse_table_json(raw, page_num=112)
        assert len(result) == 1

    def test_invalid_json_returns_empty(self):
        result = FigureExtractor._parse_table_json("not json", page_num=112)
        assert result == []

    def test_non_list_json_returns_empty(self):
        result = FigureExtractor._parse_table_json('{"data": "oops"}', page_num=112)
        assert result == []

    def test_items_without_data_are_filtered(self):
        """Items missing the data key are not valid table descriptions."""
        raw = '[{"table_label": "Table 1"}, {"data": "Plant A: NOX: 100"}]'
        result = FigureExtractor._parse_table_json(raw, page_num=112)
        assert len(result) == 1
        assert result[0]["data"] == "Plant A: NOX: 100"

    def test_multiple_tables(self):
        raw = '[{"data": "Table 1 data"}, {"data": "Table 2 data"}]'
        result = FigureExtractor._parse_table_json(raw, page_num=112)
        assert len(result) == 2


# ── Table Chunk Construction Tests ─────────────────────────────────────────────

class TestMakeTableChunk:
    def test_chunk_type_is_table_description(self):
        doc = _make_parsed_doc()
        table = {"table_label": "Table 6.6-1", "caption": "Controls", "data": "Plant A: NOX: 100"}
        chunk = FigureExtractor._make_table_chunk(
            table=table, page_num=112, doc_page_number="97",
            section_title="Section 6.6", parsed_doc=doc, chunk_index=0,
        )
        assert chunk.metadata.chunk_type == ChunkType.TABLE_DESCRIPTION

    def test_chunk_id_encodes_page_and_index(self):
        doc = _make_parsed_doc(document_id="abc")
        table = {"data": "some data"}
        chunk = FigureExtractor._make_table_chunk(
            table=table, page_num=112, doc_page_number="97",
            section_title=None, parsed_doc=doc, chunk_index=2,
        )
        assert chunk.metadata.chunk_id == "abc_tbl_0112_02"

    def test_chunk_text_includes_label_caption_data(self):
        doc = _make_parsed_doc()
        table = {
            "table_label": "Table 6.6-1",
            "caption": "Controls Selected for Hawaii Island Sources",
            "data": "Kanoelehua-Hill Power Plant: Controls Selected: shut down | NOX: 605",
        }
        chunk = FigureExtractor._make_table_chunk(
            table=table, page_num=112, doc_page_number="97",
            section_title=None, parsed_doc=doc, chunk_index=0,
        )
        assert "Table 6.6-1" in chunk.text
        assert "Controls Selected for Hawaii Island Sources" in chunk.text
        assert "Kanoelehua-Hill Power Plant" in chunk.text

    def test_caption_not_duplicated_when_same_as_label(self):
        doc = _make_parsed_doc()
        table = {"table_label": "Table 1", "caption": "Table 1", "data": "some data"}
        chunk = FigureExtractor._make_table_chunk(
            table=table, page_num=1, doc_page_number="1",
            section_title=None, parsed_doc=doc, chunk_index=0,
        )
        assert chunk.text.count("Table 1") == 1

    def test_page_numbers_set_correctly(self):
        doc = _make_parsed_doc()
        table = {"data": "some data"}
        chunk = FigureExtractor._make_table_chunk(
            table=table, page_num=112, doc_page_number="97",
            section_title=None, parsed_doc=doc, chunk_index=0,
        )
        assert chunk.metadata.page_numbers == [112]
        assert chunk.metadata.doc_page_numbers == ["97"]

    def test_none_doc_page_number(self):
        doc = _make_parsed_doc()
        table = {"data": "some data"}
        chunk = FigureExtractor._make_table_chunk(
            table=table, page_num=1, doc_page_number=None,
            section_title=None, parsed_doc=doc, chunk_index=0,
        )
        assert chunk.metadata.doc_page_numbers is None

    def test_has_figure_is_false(self):
        """Table description chunks are not figures."""
        doc = _make_parsed_doc()
        table = {"data": "some data"}
        chunk = FigureExtractor._make_table_chunk(
            table=table, page_num=1, doc_page_number="1",
            section_title=None, parsed_doc=doc, chunk_index=0,
        )
        assert chunk.metadata.has_figure is False

    def test_page_bboxes_passed_through(self):
        doc = _make_parsed_doc()
        table = {"data": "some data"}
        bboxes = {"112": (10.0, 200.0, 550.0, 700.0)}
        chunk = FigureExtractor._make_table_chunk(
            table=table, page_num=112, doc_page_number="97",
            section_title=None, parsed_doc=doc, chunk_index=0,
            page_bboxes=bboxes,
        )
        assert chunk.metadata.page_bboxes == bboxes

    def test_page_bboxes_defaults_to_none(self):
        doc = _make_parsed_doc()
        table = {"data": "some data"}
        chunk = FigureExtractor._make_table_chunk(
            table=table, page_num=1, doc_page_number="1",
            section_title=None, parsed_doc=doc, chunk_index=0,
        )
        assert chunk.metadata.page_bboxes is None


# ── extract_complex_tables() with mocked LiteLLM ──────────────────────────────

def _make_complex_table_block(page_number: int, doc_page_number: str | None = None) -> ParsedBlock:
    return ParsedBlock(
        text="| Complex | Table | With | Merged | Headers |",
        page_number=page_number,
        block_type="table",
        section_title=f"Section on page {page_number}",
        doc_page_number=doc_page_number or str(page_number),
        is_complex_table=True,
    )


class TestExtractComplexTables:
    """Unit tests for FigureExtractor.extract_complex_tables() with mocked dependencies.

    Anthropic models (the default) bypass LiteLLM entirely — all mocks target
    _call_anthropic_vision_direct rather than litellm.completion.
    """

    def _sdk_return(self, content: str) -> tuple[str, _AnthropicUsageAdapter]:
        """Build a minimal return value for a mocked _call_anthropic_vision_direct."""
        return content, _ZERO_USAGE

    def test_returns_empty_when_no_complex_tables(self, tmp_path):
        """Documents without complex table blocks return [] without API calls."""
        doc = _make_parsed_doc(blocks=[
            ParsedBlock(text="Text", page_number=1, block_type="text")
        ])
        pdf = tmp_path / "empty.pdf"
        pdf.write_bytes(b"%PDF placeholder")

        extractor = FigureExtractor()
        with patch("ingestion.figure_extractor._call_anthropic_vision_direct") as mock_sdk:
            chunks, error_count = extractor.extract_complex_tables(pdf, doc)

        assert chunks == []
        assert error_count == 0
        mock_sdk.assert_not_called()

    def test_skips_pages_on_api_failure(self, tmp_path):
        """API failure on a page skips that page without failing ingestion."""
        tbl_block = _make_complex_table_block(page_number=1)
        doc = _make_parsed_doc(blocks=[tbl_block])

        import fitz
        fitz_doc = fitz.open()
        fitz_doc.new_page()
        pdf = tmp_path / "test.pdf"
        fitz_doc.save(str(pdf))
        fitz_doc.close()

        extractor = FigureExtractor()
        with patch("ingestion.figure_extractor._call_anthropic_vision_direct",
                   side_effect=Exception("API error")):
            chunks, error_count = extractor.extract_complex_tables(pdf, doc)

        assert chunks == []
        assert error_count == 1

    def test_produces_one_chunk_per_table(self, tmp_path):
        """Two tables on one page should produce two TABLE_DESCRIPTION chunks."""
        tbl_block = _make_complex_table_block(page_number=1, doc_page_number="1")
        doc = _make_parsed_doc(blocks=[tbl_block])

        import fitz as fitz_lib
        fitz_doc = fitz_lib.open()
        fitz_doc.new_page()
        pdf = tmp_path / "test.pdf"
        fitz_doc.save(str(pdf))
        fitz_doc.close()

        two_tables_json = (
            '[{"table_label": "Table 1", "caption": "First table", "data": "Plant A: NOX: 100"}, '
            '{"table_label": "Table 2", "caption": "Second table", "data": "Plant B: SO2: 200"}]'
        )
        extractor = FigureExtractor()
        with patch("ingestion.figure_extractor._call_anthropic_vision_direct",
                   return_value=self._sdk_return(two_tables_json)):
            chunks, error_count = extractor.extract_complex_tables(pdf, doc)

        assert len(chunks) == 2
        assert error_count == 0
        assert chunks[0].metadata.chunk_type == ChunkType.TABLE_DESCRIPTION
        assert chunks[1].metadata.chunk_type == ChunkType.TABLE_DESCRIPTION
        assert "Plant A" in chunks[0].text
        assert "Plant B" in chunks[1].text

    def test_only_processes_complex_table_pages(self, tmp_path):
        """Simple table blocks (is_complex_table=False) must not trigger a Vision call."""
        simple_block = ParsedBlock(
            text="| A | B |", page_number=1, block_type="table", is_complex_table=False
        )
        doc = _make_parsed_doc(blocks=[simple_block])
        pdf = tmp_path / "test.pdf"
        pdf.write_bytes(b"%PDF placeholder")

        extractor = FigureExtractor()
        with patch("ingestion.figure_extractor._call_anthropic_vision_direct") as mock_sdk:
            chunks, error_count = extractor.extract_complex_tables(pdf, doc)

        assert chunks == []
        assert error_count == 0
        mock_sdk.assert_not_called()

    def test_progress_callback_called(self, tmp_path):
        """on_progress should be called once per complex-table page."""
        tbl_block = _make_complex_table_block(page_number=1)
        doc = _make_parsed_doc(blocks=[tbl_block])

        import fitz as fitz_lib
        fitz_doc = fitz_lib.open()
        fitz_doc.new_page()
        pdf = tmp_path / "test.pdf"
        fitz_doc.save(str(pdf))
        fitz_doc.close()

        calls = []
        extractor = FigureExtractor()
        with patch("ingestion.figure_extractor._call_anthropic_vision_direct",
                   return_value=self._sdk_return("[]")):
            extractor.extract_complex_tables(pdf, doc, on_progress=lambda p, t: calls.append((p, t)))

        assert calls == [(1, 1)]
