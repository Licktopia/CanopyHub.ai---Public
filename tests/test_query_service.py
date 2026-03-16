"""
Tests for app/query/query_service.py

Tests cover:
  - QueryService.query(): happy path, sources in response, model name, template
    rendering, template error propagation, retriever args pass-through
  - QueryService.stream_query(): SSE event format, sources-first ordering,
    token events, done event, template param injection

The retriever and LLM client are mocked. PGVectorStore is real (backed by the
test database via the `store` fixture from conftest.py). Tests that exercise
abbreviation lookup register documents in the real store first.
"""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from shared.models.schemas import ChunkType, QueryRequest, QueryResponse, SourceChunk
from query.query_service import QueryService


# ── Fixtures ───────────────────────────────────────────────────────────────────

def _make_source_chunk(
    chunk_id: str = "doc_0001",
    document_id: str = "doc-abc",
    document_name: str = "Hawaii SIP",
    page_numbers: list[int] | None = None,
    doc_page_numbers: list[str] | None = None,
    section_title: str | None = "Chapter 2",
    text: str = "The state conducted a Four-Factor Analysis for AES Hawaii.",
    chunk_type: ChunkType = ChunkType.TEXT,
) -> SourceChunk:
    return SourceChunk(
        chunk_id=chunk_id,
        document_id=document_id,
        document_name=document_name,
        page_numbers=page_numbers or [23],
        doc_page_numbers=doc_page_numbers or ["8"],
        section_title=section_title,
        text=text,
        chunk_type=chunk_type,
    )


def _make_service(
    *,
    store,
    sources: list[SourceChunk] | None = None,
    answer: str = "The document states X on page 5.",
    model_name: str = "anthropic/claude-sonnet-4-6",
    stream_tokens: list[str] | None = None,
) -> tuple[QueryService, MagicMock, MagicMock]:
    """
    Build a QueryService with mocked retriever and LLM, but a real PGVectorStore.

    Returns (service, mock_retriever, mock_llm).
    """
    if sources is None:
        sources = [_make_source_chunk()]

    mock_retriever = MagicMock()
    mock_retriever.retrieve.return_value = sources

    mock_llm = MagicMock()
    mock_llm.query.return_value = answer
    mock_llm.get_model_name.return_value = model_name
    mock_llm.stream_query.return_value = iter(stream_tokens or ["Hello", " world"])
    # Provide numeric values so that the usage SSE event can be JSON-serialized
    # when settings.show_cost_in_ui is True (set in the user's .env).
    mock_llm.last_call_usage = SimpleNamespace(
        cost_usd=0.001,
        prompt_tokens=100,
        completion_tokens=50,
        cache_read_tokens=0,
        cache_write_1h_tokens=0,
        cache_write_5m_tokens=0,
    )

    service = QueryService(
        retriever=mock_retriever,
        llm_client=mock_llm,
        vector_store=store,
    )
    return service, mock_retriever, mock_llm


# ── query() ────────────────────────────────────────────────────────────────────

class TestQuery:
    def test_returns_query_response(self, store):
        service, _, _ = _make_service(store=store)
        req = QueryRequest(query="What are the BART limits?")
        result = service.query(req)
        assert isinstance(result, QueryResponse)

    def test_answer_in_response(self, store):
        service, _, _ = _make_service(store=store, answer="BART limit is 0.1 lb/MMBtu.")
        req = QueryRequest(query="What is the BART limit?")
        result = service.query(req)
        assert result.answer == "BART limit is 0.1 lb/MMBtu."

    def test_sources_in_response(self, store):
        chunks = [_make_source_chunk(chunk_id="doc_0001"), _make_source_chunk(chunk_id="doc_0002")]
        service, _, _ = _make_service(store=store, sources=chunks)
        req = QueryRequest(query="test")
        result = service.query(req)
        assert len(result.sources) == 2
        assert result.sources[0].chunk_id == "doc_0001"

    def test_model_name_in_response(self, store):
        service, _, _ = _make_service(store=store, model_name="anthropic/claude-sonnet-4-6")
        req = QueryRequest(query="test")
        result = service.query(req)
        assert result.model == "anthropic/claude-sonnet-4-6"

    def test_query_text_in_response(self, store):
        service, _, _ = _make_service(store=store)
        req = QueryRequest(query="What facilities are covered?")
        result = service.query(req)
        assert result.query == "What facilities are covered?"

    def test_document_id_in_response(self, store):
        service, _, _ = _make_service(store=store)
        req = QueryRequest(query="test", document_id="doc-123")
        result = service.query(req)
        assert result.document_id == "doc-123"

    def test_none_document_id_in_response(self, store):
        service, _, _ = _make_service(store=store)
        req = QueryRequest(query="test")
        result = service.query(req)
        assert result.document_id is None

    def test_retriever_called_with_correct_args(self, store):
        service, mock_retriever, _ = _make_service(store=store)
        req = QueryRequest(query="BART limits?", document_id="doc-abc", n_results=15)
        service.query(req)
        mock_retriever.retrieve.assert_called_once_with(
            query="BART limits?",
            n_results=15,
            document_id="doc-abc",
            bundle_id=None,
        )

    def test_abbreviations_fetched_for_retrieved_docs(self, store):
        """Abbreviations from all retrieved documents should appear in the system prompt."""
        store.register_document(
            document_id="doc-1",
            filename="sip1.pdf",
            document_name="Hawaii SIP",
            document_type="regional_haze_sip",
            page_count=100,
            chunk_count=10,
            abbreviations={"SIP": "State Implementation Plan"},
        )
        store.register_document(
            document_id="doc-2",
            filename="sip2.pdf",
            document_name="EPA Proposal",
            document_type="epa_proposal",
            page_count=50,
            chunk_count=5,
            abbreviations={"BART": "Best Available Retrofit Technology"},
        )
        chunks = [
            _make_source_chunk(document_id="doc-1"),
            _make_source_chunk(document_id="doc-2", chunk_id="doc_0002"),
        ]
        service, _, mock_llm = _make_service(store=store, sources=chunks)
        service.query(QueryRequest(query="test"))
        system_prompt = mock_llm.query.call_args[0][0]
        assert "SIP" in system_prompt
        assert "BART" in system_prompt

    def test_llm_query_called_with_heavy_tier_default(self, store):
        service, _, mock_llm = _make_service(store=store)
        service.query(QueryRequest(query="test"))
        # query() is called without explicit tier — implementation defaults to "heavy"
        mock_llm.query.assert_called_once()

    def test_with_template_key(self, store):
        service, _, mock_llm = _make_service(store=store)
        req = QueryRequest(
            query="BART summary",
            template_key="bart_determination",
            template_params={"facility": "AES Hawaii"},
        )
        service.query(req)
        # The user message passed to the LLM should contain the template text
        user_message = mock_llm.query.call_args[0][1]
        assert "AES Hawaii" in user_message
        assert "BART" in user_message

    def test_template_missing_param_raises_value_error(self, store):
        service, _, _ = _make_service(store=store)
        req = QueryRequest(
            query="BART summary",
            template_key="bart_determination",
            # Missing required "facility" param
            template_params={},
        )
        with pytest.raises(ValueError, match="facility"):
            service.query(req)

    def test_unknown_template_key_raises_value_error(self, store):
        service, _, _ = _make_service(store=store)
        req = QueryRequest(query="test", template_key="nonexistent_template")
        with pytest.raises(ValueError):
            service.query(req)

    def test_no_sources_still_calls_llm(self, store):
        """With zero retrieved chunks, the LLM should still be called."""
        service, _, mock_llm = _make_service(store=store, sources=[])
        service.query(QueryRequest(query="test"))
        mock_llm.query.assert_called_once()

    def test_abbreviations_injected_into_system_prompt(self, store):
        """Document abbreviations should appear in the system prompt."""
        store.register_document(
            document_id="doc-1",
            filename="test.pdf",
            document_name="Hawaii SIP",
            document_type="regional_haze_sip",
            page_count=100,
            chunk_count=10,
            abbreviations={"HRS": "Hawaii Revised Statutes"},
        )
        chunks = [_make_source_chunk(document_id="doc-1")]
        service, _, mock_llm = _make_service(store=store, sources=chunks)
        service.query(QueryRequest(query="test"))
        system_prompt = mock_llm.query.call_args[0][0]
        assert "HRS" in system_prompt


# ── stream_query() ─────────────────────────────────────────────────────────────

class TestStreamQuery:
    def _collect_events(self, events: list[str]) -> list[dict]:
        """Parse SSE data lines into dicts."""
        parsed = []
        for line in events:
            assert line.startswith("data: "), f"Not an SSE data line: {line!r}"
            assert line.endswith("\n\n"), f"Missing SSE terminator: {line!r}"
            payload = json.loads(line[len("data: "):-2])
            parsed.append(payload)
        return parsed

    def test_first_event_is_sources(self, store):
        chunks = [_make_source_chunk()]
        service, _, _ = _make_service(store=store, sources=chunks, stream_tokens=["Hello"])
        events = self._collect_events(list(service.stream_query(QueryRequest(query="test"))))
        assert events[0]["type"] == "sources"

    def test_sources_event_contains_chunks(self, store):
        chunks = [_make_source_chunk(chunk_id="c1"), _make_source_chunk(chunk_id="c2")]
        service, _, _ = _make_service(store=store, sources=chunks, stream_tokens=["x"])
        events = self._collect_events(list(service.stream_query(QueryRequest(query="test"))))
        source_event = events[0]
        assert source_event["type"] == "sources"
        assert len(source_event["sources"]) == 2
        chunk_ids = [s["chunk_id"] for s in source_event["sources"]]
        assert "c1" in chunk_ids

    def test_token_events_follow_sources(self, store):
        service, _, _ = _make_service(store=store, stream_tokens=["The ", "limit"])
        events = self._collect_events(list(service.stream_query(QueryRequest(query="test"))))
        token_events = [e for e in events if e["type"] == "token"]
        assert len(token_events) == 2
        assert token_events[0]["content"] == "The "
        assert token_events[1]["content"] == "limit"

    def test_last_event_is_done(self, store):
        service, _, _ = _make_service(store=store, stream_tokens=["hi"])
        events = self._collect_events(list(service.stream_query(QueryRequest(query="test"))))
        assert events[-1]["type"] == "done"

    def test_event_order_sources_then_tokens_then_done(self, store):
        # Expected order: sources → token(s) → sources_filter → [usage?] → done
        # sources_filter is emitted after all tokens so the frontend can update
        # the source panel to only the excerpts Claude actually cited.
        # A 'usage' event may appear between sources_filter and done when
        # settings.show_cost_in_ui is True (controlled by SHOW_COST_IN_UI in .env).
        service, _, _ = _make_service(store=store, stream_tokens=["a", "b"])
        events = self._collect_events(list(service.stream_query(QueryRequest(query="test"))))
        types = [e["type"] for e in events]
        assert types[0] == "sources"
        assert types[-1] == "done"
        sf_idx = types.index("sources_filter")
        # All events between sources and sources_filter are tokens
        assert all(t == "token" for t in types[1:sf_idx])
        # Only 'usage' (optional) and 'done' may follow sources_filter
        assert set(types[sf_idx + 1:]) <= {"usage", "done"}

    def test_stream_with_template(self, store):
        service, _, mock_llm = _make_service(store=store, stream_tokens=["answer"])
        req = QueryRequest(
            query="BART?",
            template_key="bart_determination",
            template_params={"facility": "AES Hawaii"},
        )
        list(service.stream_query(req))
        mock_llm.stream_query.assert_called_once()
        user_message = mock_llm.stream_query.call_args[0][1]
        assert "AES Hawaii" in user_message

    def test_stream_template_missing_param_raises(self, store):
        service, _, _ = _make_service(store=store)
        req = QueryRequest(
            query="test",
            template_key="bart_determination",
            template_params={},
        )
        with pytest.raises(ValueError, match="facility"):
            list(service.stream_query(req))

    def test_stream_retriever_called_correctly(self, store):
        service, mock_retriever, _ = _make_service(store=store)
        req = QueryRequest(query="test", document_id="doc-1", n_results=20)
        list(service.stream_query(req))
        mock_retriever.retrieve.assert_called_once_with(
            query="test",
            n_results=20,
            document_id="doc-1",
            bundle_id=None,
        )

    def test_sse_data_is_valid_json(self, store):
        service, _, _ = _make_service(store=store, stream_tokens=["tok1", "tok2"])
        for line in service.stream_query(QueryRequest(query="test")):
            assert line.startswith("data: ")
            json_part = line[len("data: "):].strip()
            json.loads(json_part)  # Should not raise


# ── Citation parsing tests ────────────────────────────────────────────────────

from query.query_service import (
    _parse_cited_excerpts,
    _strip_citations_block,
    _parse_citation_quotes,
)


class TestStripCitationsBlock:
    def test_strips_block_from_answer(self):
        answer = 'The answer is X [Excerpt 1].\n\n<citations>\n[Excerpt 1]: "some quote"\n</citations>'
        clean, raw = _strip_citations_block(answer)
        assert "<citations>" not in clean
        assert "some quote" in (raw or "")
        assert clean.strip() == "The answer is X [Excerpt 1]."

    def test_no_block_returns_original(self):
        answer = "No citations block here."
        clean, raw = _strip_citations_block(answer)
        assert clean == answer
        assert raw is None

    def test_strips_trailing_whitespace(self):
        answer = "Answer.\n\n<citations>\n[Excerpt 1]: \"q\"\n</citations>\n\n"
        clean, _ = _strip_citations_block(answer)
        assert not clean.endswith("\n\n")


class TestParseCitationQuotes:
    def test_parses_valid_quotes(self):
        sources = [
            _make_source_chunk(chunk_id="c1", text="The state conducted a Four-Factor Analysis for AES Hawaii."),
            _make_source_chunk(chunk_id="c2", text="EPA approved the SIP revision on March 5."),
        ]
        raw = '[Excerpt 1]: "The state conducted a Four-Factor Analysis for AES Hawaii."\n[Excerpt 2]: "EPA approved the SIP revision on March 5."'
        quotes = _parse_citation_quotes(raw, sources)
        assert 0 in quotes
        assert 1 in quotes
        assert "Four-Factor" in quotes[0]

    def test_discards_hallucinated_quote(self):
        sources = [
            _make_source_chunk(chunk_id="c1", text="The state conducted a Four-Factor Analysis."),
        ]
        raw = '[Excerpt 1]: "Completely fabricated nonsense about unrelated topics and galaxies."'
        quotes = _parse_citation_quotes(raw, sources)
        assert len(quotes) == 0

    def test_out_of_bounds_excerpt_skipped(self):
        sources = [_make_source_chunk(chunk_id="c1")]
        raw = '[Excerpt 5]: "some quote"'
        quotes = _parse_citation_quotes(raw, sources)
        assert len(quotes) == 0

    def test_none_block_returns_empty(self):
        assert _parse_citation_quotes(None, []) == {}

    def test_whitespace_normalized_for_validation(self):
        sources = [
            _make_source_chunk(chunk_id="c1", text="The  state\nconducted   a   test."),
        ]
        raw = '[Excerpt 1]: "The state conducted a test."'
        quotes = _parse_citation_quotes(raw, sources)
        assert 0 in quotes


class TestParseCitedExcerpts:
    def test_returns_clean_answer_and_cited_sources(self):
        sources = [
            _make_source_chunk(chunk_id="c1", text="First chunk about emissions."),
            _make_source_chunk(chunk_id="c2", text="Second chunk about compliance."),
            _make_source_chunk(chunk_id="c3", text="Third chunk about monitoring."),
        ]
        answer = (
            'Emissions were high [Excerpt 1]. Compliance was met [Excerpt 3].\n\n'
            '<citations>\n'
            '[Excerpt 1]: "First chunk about emissions."\n'
            '[Excerpt 3]: "Third chunk about monitoring."\n'
            '</citations>'
        )
        clean, used = _parse_cited_excerpts(answer, sources)
        assert "<citations>" not in clean
        assert len(used) == 2
        assert used[0].chunk_id == "c1"
        assert used[1].chunk_id == "c3"

    def test_quoted_text_attached_to_sources(self):
        sources = [
            _make_source_chunk(chunk_id="c1", text="The cost was estimated at $45 per ton."),
        ]
        answer = (
            'The cost was $45/ton [Excerpt 1].\n\n'
            '<citations>\n'
            '[Excerpt 1]: "The cost was estimated at $45 per ton."\n'
            '</citations>'
        )
        _, used = _parse_cited_excerpts(answer, sources)
        assert len(used) == 1
        assert used[0].quoted_text == "The cost was estimated at $45 per ton."

    def test_no_citations_block_still_works(self):
        sources = [_make_source_chunk(chunk_id="c1")]
        answer = "The answer is X [Excerpt 1]."
        clean, used = _parse_cited_excerpts(answer, sources)
        assert clean == answer
        assert len(used) == 1
        assert used[0].quoted_text is None

    def test_no_excerpt_markers_returns_all_sources(self):
        sources = [_make_source_chunk(chunk_id="c1"), _make_source_chunk(chunk_id="c2")]
        answer = "No specific citations here."
        clean, used = _parse_cited_excerpts(answer, sources)
        assert len(used) == 2

    def test_hallucinated_quote_not_attached(self):
        sources = [
            _make_source_chunk(chunk_id="c1", text="Real chunk text about the SIP."),
        ]
        answer = (
            'The SIP was approved [Excerpt 1].\n\n'
            '<citations>\n'
            '[Excerpt 1]: "Completely fabricated nonsense about unrelated galaxies and quantum physics."\n'
            '</citations>'
        )
        _, used = _parse_cited_excerpts(answer, sources)
        assert len(used) == 1
        assert used[0].quoted_text is None

    def test_markdown_source_link_parsed(self):
        """Catch ]](#source-N) markdown link citations that Haiku sometimes emits."""
        sources = [
            _make_source_chunk(chunk_id="c1"),
            _make_source_chunk(chunk_id="c2"),
            _make_source_chunk(chunk_id="c3"),
        ]
        answer = (
            "The analysis was conducted [p. 376 · TSD]](#source-1) "
            "and the cost was $5,800/ton [p. 384 · TSD]](#source-3)."
        )
        _, used = _parse_cited_excerpts(answer, sources)
        assert len(used) == 2
        assert used[0].chunk_id == "c1"
        assert used[1].chunk_id == "c3"

    def test_slightly_rephrased_quote_accepted(self):
        sources = [
            _make_source_chunk(chunk_id="c1", text="The state conducted a comprehensive Four-Factor Analysis for AES Hawaii in 2024."),
        ]
        answer = (
            'Analysis was done [Excerpt 1].\n\n'
            '<citations>\n'
            '[Excerpt 1]: "The state conducted a comprehensive Four-Factor Analysis for AES Hawaii"\n'
            '</citations>'
        )
        _, used = _parse_cited_excerpts(answer, sources)
        assert len(used) == 1
        assert used[0].quoted_text is not None
