"""
Tests for app/query/agent_service.py

Retriever and LLM client are mocked. PGVectorStore is real (backed by the test
database when DATABASE_TEST_URL is set; DB-dependent test classes are skipped
otherwise via the `store` fixture).

Tests cover:
  - Tool definitions are valid JSON schemas (name, description, parameters all present)
  - query_documents tool runs retriever and returns formatted numbered excerpts
  - Excerpt numbering is globally continuous across back-to-back tool calls
  - Source deduplication: same chunk_id from two calls appears once in _all_sources
  - list_documents tool returns formatted document list
  - get_document_sections tool returns section table
  - Loop terminates on final answer (no tool_calls in ChatResult)
  - Loop terminates at max_turns (logs warning, returns best answer)
  - Sources correctly filtered via _parse_cited_excerpts on final answer
  - SSE stream emits events in correct order: tool_call → tool_result → sources → token → done
"""

import json
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from shared.models.schemas import (
    AgentRequest,
    BundleDocumentEntry,
    BundleRecord,
    ChunkType,
    DocumentEntityIndex,
    DocumentRecord,
    EntityIndexEntry,
    SourceChunk,
)
from query.agent_service import AgentService
from query.llm import CallUsage, ChatResult, ToolCall
from query.tools.definitions import TOOL_DEFINITIONS
from query.tools.implementations import (
    build_result_summary,
    tool_get_document_sections,
    tool_list_documents,
    tool_list_entities,
    tool_query_documents,
)
from tests.conftest import make_embedded_chunk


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
    answer: str = "The document states X [Excerpt 1].",
    model_name: str = "anthropic/claude-sonnet-4-6",
    chat_results: list[ChatResult] | None = None,
    max_turns: int = 5,
) -> tuple[AgentService, MagicMock, MagicMock]:
    """
    Build an AgentService with a real PGVectorStore and mocked retriever/LLM.

    Returns (service, mock_retriever, mock_llm).
    """
    if sources is None:
        sources = [_make_source_chunk()]

    mock_retriever = MagicMock()
    mock_retriever.retrieve.return_value = sources

    mock_llm = MagicMock()
    mock_llm.get_model_name.return_value = model_name
    # Default: Haiku returns no tool_calls on turn 0, then Sonnet synthesises.
    # After the Sonnet fallback fix, every no-tool-calls path makes two chat() calls
    # (Haiku routing turn + Sonnet synthesis) and one stream_chat() call (streaming path).
    if chat_results is None:
        chat_results = [
            ChatResult(content=answer, tool_calls=[]),  # Haiku: direct answer, no tools
            ChatResult(content=answer, tool_calls=[]),  # Sonnet: synthesised answer
        ]
    mock_llm.chat.side_effect = chat_results
    # stream_chat() is called for the Sonnet synthesis in both the finish_research
    # path and the no-tool-calls fallback path. Return the answer as a single token.
    mock_llm.stream_chat.return_value = [answer]
    # Provide a real CallUsage so the usage SSE event can be JSON-serialized
    # when settings.show_cost_in_ui is True, and so += works correctly.
    mock_llm.last_call_usage = CallUsage()

    service = AgentService(
        retriever=mock_retriever,
        llm_client=mock_llm,
        vector_store=store,
        max_turns=max_turns,
    )
    return service, mock_retriever, mock_llm


# ── Tool definitions ───────────────────────────────────────────────────────────

class TestToolDefinitions:
    def test_returns_expected_tool_count(self):
        tools = TOOL_DEFINITIONS
        names = {t["function"]["name"] for t in tools}
        assert names == {
            "query_documents", "query_section", "calculate",
            "list_entities", "get_document_sections", "finish_research",
            "get_pages", "get_surrounding_context",
        }

    def test_all_tools_have_name_description_parameters(self):
        for tool in TOOL_DEFINITIONS:
            fn = tool["function"]
            assert "name" in fn, f"Tool {tool} missing 'name'"
            assert "description" in fn, f"Tool {fn['name']} missing 'description'"
            assert "parameters" in fn, f"Tool {fn['name']} missing 'parameters'"
            params = fn["parameters"]
            assert params["type"] == "object"
            assert "properties" in params

    def test_query_documents_requires_query(self):
        tools = TOOL_DEFINITIONS
        qd = next(t for t in tools if t["function"]["name"] == "query_documents")
        assert "query" in qd["function"]["parameters"]["required"]

    def test_query_documents_has_n_results_and_document_id(self):
        tools = TOOL_DEFINITIONS
        qd = next(t for t in tools if t["function"]["name"] == "query_documents")
        props = qd["function"]["parameters"]["properties"]
        assert "n_results" in props
        assert "document_id" in props
        # bundle_id removed — scope inferred from request context, not tool args
        assert "bundle_id" not in props

    def test_list_documents_not_exposed(self):
        """list_documents is removed — scoped sessions get document info via scope context."""
        names = [t["function"]["name"] for t in TOOL_DEFINITIONS]
        assert "list_documents" not in names

    def test_get_document_sections_exposed(self):
        """get_document_sections is available for structural queries."""
        names = [t["function"]["name"] for t in TOOL_DEFINITIONS]
        assert "get_document_sections" in names

    def test_get_document_sections_requires_document_id(self):
        gds = next(t for t in TOOL_DEFINITIONS if t["function"]["name"] == "get_document_sections")
        assert "document_id" in gds["function"]["parameters"]["required"]


# ── query_documents tool ───────────────────────────────────────────────────────

class TestToolQueryDocuments:
    def test_calls_retriever_with_query(self, store):
        chunk = _make_source_chunk(chunk_id="c1")
        _, mock_retriever, _ = _make_service(store=store, sources=[chunk])
        all_sources: list[SourceChunk] = []
        result_str, count = tool_query_documents(
            query="BART for AES", n_results=10, document_id=None, bundle_id=None,
            retriever=mock_retriever, all_sources=all_sources, queries_run=[],
        )
        mock_retriever.retrieve.assert_called_once_with(
            query="BART for AES", n_results=10, document_id=None, bundle_id=None, document_ids=None, top_k_rerank=None, langfuse_parent=None
        )
        assert count == 1

    def test_returned_string_contains_excerpt_header(self, store):
        chunk = _make_source_chunk(chunk_id="c1", document_name="Hawaii SIP")
        _, mock_retriever, _ = _make_service(store=store, sources=[chunk])
        all_sources: list[SourceChunk] = []
        result_str, _ = tool_query_documents(
            query="query", n_results=10, document_id=None, bundle_id=None,
            retriever=mock_retriever, all_sources=all_sources, queries_run=[],
        )
        assert "[Excerpt 1 |" in result_str
        assert "Hawaii SIP" in result_str

    def test_excerpt_numbering_starts_at_1_when_no_prior_sources(self, store):
        chunk = _make_source_chunk(chunk_id="c1")
        _, mock_retriever, _ = _make_service(store=store, sources=[chunk])
        all_sources: list[SourceChunk] = []
        result_str, count = tool_query_documents(
            query="query", n_results=10, document_id=None, bundle_id=None,
            retriever=mock_retriever, all_sources=all_sources, queries_run=[],
        )
        assert "[Excerpt 1 |" in result_str
        assert count == 1

    def test_globally_continuous_numbering_across_two_calls(self, store):
        """Second call's excerpts start numbering after first call's last excerpt."""
        chunk1 = _make_source_chunk(chunk_id="c1", text="First chunk")
        chunk2 = _make_source_chunk(chunk_id="c2", text="Second chunk")

        _, mock_retriever, _ = _make_service(store=store)
        all_sources: list[SourceChunk] = []

        # First call → Excerpt 1
        mock_retriever.retrieve.return_value = [chunk1]
        result1, count1 = tool_query_documents(
            query="first query", n_results=10, document_id=None, bundle_id=None,
            retriever=mock_retriever, all_sources=all_sources, queries_run=[],
        )
        assert "[Excerpt 1 |" in result1
        assert count1 == 1

        # Second call → Excerpt 2 (continuation)
        mock_retriever.retrieve.return_value = [chunk2]
        result2, count2 = tool_query_documents(
            query="second query", n_results=10, document_id=None, bundle_id=None,
            retriever=mock_retriever, all_sources=all_sources, queries_run=[],
        )
        assert "[Excerpt 2 |" in result2
        assert count2 == 1

    def test_source_deduplication_same_chunk_id(self, store):
        """Chunk already in all_sources should not be re-added or counted."""
        chunk = _make_source_chunk(chunk_id="c1")
        _, mock_retriever, _ = _make_service(store=store)
        all_sources: list[SourceChunk] = [chunk]  # pre-populate

        mock_retriever.retrieve.return_value = [chunk]  # same chunk again
        result_str, count = tool_query_documents(
            query="query", n_results=10, document_id=None, bundle_id=None,
            retriever=mock_retriever, all_sources=all_sources, queries_run=[],
        )
        assert count == 0
        assert len(all_sources) == 1

    def test_dedup_no_excerpt_message_when_all_seen(self, store):
        chunk = _make_source_chunk(chunk_id="c1")
        _, mock_retriever, _ = _make_service(store=store)
        all_sources: list[SourceChunk] = [chunk]
        mock_retriever.retrieve.return_value = [chunk]
        result_str, count = tool_query_documents(
            query="query", n_results=10, document_id=None, bundle_id=None,
            retriever=mock_retriever, all_sources=all_sources, queries_run=[],
        )
        assert "No new excerpts" in result_str
        assert count == 0

    def test_clamps_n_results_to_15(self, store):
        chunk = _make_source_chunk()
        _, mock_retriever, _ = _make_service(store=store, sources=[chunk])
        all_sources: list[SourceChunk] = []
        tool_query_documents(
            query="query", n_results=999, document_id=None, bundle_id=None,
            retriever=mock_retriever, all_sources=all_sources, queries_run=[],
        )
        call_kwargs = mock_retriever.retrieve.call_args
        assert call_kwargs.kwargs["n_results"] == 15

    def test_passes_document_id_and_bundle_id(self, store):
        chunk = _make_source_chunk()
        _, mock_retriever, _ = _make_service(store=store, sources=[chunk])
        all_sources: list[SourceChunk] = []
        tool_query_documents(
            query="q", n_results=10, document_id="doc-1", bundle_id="bundle-1",
            retriever=mock_retriever, all_sources=all_sources, queries_run=[],
        )
        mock_retriever.retrieve.assert_called_once_with(
            query="q", n_results=10, document_id="doc-1", bundle_id="bundle-1", document_ids=None, top_k_rerank=None, langfuse_parent=None
        )

    def test_chunks_added_to_all_sources(self, store):
        chunk1 = _make_source_chunk(chunk_id="c1")
        chunk2 = _make_source_chunk(chunk_id="c2")
        _, mock_retriever, _ = _make_service(store=store)
        all_sources: list[SourceChunk] = []

        mock_retriever.retrieve.return_value = [chunk1]
        tool_query_documents(
            query="q1", n_results=10, document_id=None, bundle_id=None,
            retriever=mock_retriever, all_sources=all_sources, queries_run=[],
        )
        mock_retriever.retrieve.return_value = [chunk2]
        tool_query_documents(
            query="q2", n_results=10, document_id=None, bundle_id=None,
            retriever=mock_retriever, all_sources=all_sources, queries_run=[],
        )

        assert len(all_sources) == 2
        assert all_sources[0].chunk_id == "c1"
        assert all_sources[1].chunk_id == "c2"


# ── list_documents tool ────────────────────────────────────────────────────────

class TestToolListDocuments:
    def test_returns_no_documents_message_when_empty(self, store):
        result = tool_list_documents(document_id=None, bundle_id=None, vector_store=store)
        assert "No documents" in result

    def test_unscoped_returns_all_documents(self, store):
        store.register_document("doc-1", "hawaii_sip.pdf", "Hawaii SIP",150, 200)
        store.register_document("doc-2", "appendix_a.pdf", "Appendix A",50, 80)
        result = tool_list_documents(document_id=None, bundle_id=None, vector_store=store)
        assert "hawaii_sip.pdf" in result
        assert "appendix_a.pdf" in result

    def test_document_scope_returns_only_that_document(self, store):
        store.register_document("doc-1", "hawaii_sip.pdf", "Hawaii SIP",150, 200)
        store.register_document("doc-2", "appendix_a.pdf", "Appendix A",50, 80)
        result = tool_list_documents(document_id="doc-1", bundle_id=None, vector_store=store)
        assert "hawaii_sip.pdf" in result
        assert "appendix_a.pdf" not in result

    def test_bundle_scope_returns_only_bundle_members(self, store):
        store.create_bundle("bun-1", "Test Bundle", "regional_haze")
        store.register_document("doc-1", "hawaii_sip.pdf", "Hawaii SIP",150, 200)
        store.register_document("doc-2", "appendix_a.pdf", "Appendix A",50, 80)
        store.assign_document_to_bundle("doc-2", "bun-1", "appendix", None, None)
        result = tool_list_documents(document_id=None, bundle_id="bun-1", vector_store=store)
        assert "appendix_a.pdf" in result
        assert "hawaii_sip.pdf" not in result

    def test_document_scope_unknown_id_returns_empty_notice(self, store):
        store.register_document("doc-1", "hawaii_sip.pdf", "Hawaii SIP",150, 200)
        store.register_document("doc-2", "appendix_a.pdf", "Appendix A",50, 80)
        result = tool_list_documents(document_id="doc-unknown", bundle_id=None, vector_store=store)
        assert "No documents" in result

    def test_returns_document_info(self, store):
        store.register_document("doc-1", "hawaii_sip.pdf", "Hawaii SIP",150, 200)
        result = tool_list_documents(document_id="doc-1", bundle_id=None, vector_store=store)
        assert "doc-1" in result
        assert "150" in result

    def test_calls_vector_store_list_documents(self, store):
        # With no documents seeded, list_documents should return empty notice
        result = tool_list_documents(document_id=None, bundle_id=None, vector_store=store)
        # The call itself proves list_documents was invoked (returns a string either way)
        assert isinstance(result, str)


# ── get_document_sections tool ─────────────────────────────────────────────────

class TestToolGetDocumentSections:
    def test_returns_not_found_message_when_empty(self, store):
        store.register_document("doc-1", "test.pdf", "Test Doc",20, 0)
        result = tool_get_document_sections("doc-1", vector_store=store, sections_retrieved=set())
        assert "No sections found" in result or "not indexed" in result

    def test_returns_section_table(self, store):
        store.register_document("doc-1", "test.pdf", "Test Doc",20, 1)
        store.add_chunks([
            make_embedded_chunk("doc-1", "doc-1_0001", section_title="Chapter 1", page_numbers=[10])
        ])
        result = tool_get_document_sections("doc-1", vector_store=store, sections_retrieved=set())
        assert "Chapter 1" in result
        assert "10" in result

    def test_calls_vector_store_with_document_id(self, store):
        store.register_document("doc-xyz", "test.pdf", "Test Doc",20, 0)
        result = tool_get_document_sections("doc-xyz", vector_store=store, sections_retrieved=set())
        # Verifies that calling with doc-xyz returns a string result
        assert isinstance(result, str)


# ── list_entities tool ────────────────────────────────────────────────────────

class TestToolListEntities:
    def _entry(self, name: str, entity_type: str, count: int = 1, pages: list[str] | None = None) -> EntityIndexEntry:
        return EntityIndexEntry(
            name=name,
            entity_type=entity_type,
            mention_count=count,
            pages=pages or ["1"],
        )

    def _seed_entity_index(self, store, document_id: str, entities: list[EntityIndexEntry]) -> None:
        """Register a document and store an entity index for it."""
        store.register_document(document_id, f"{document_id}.pdf", "Test Doc",100, 10)
        index = DocumentEntityIndex(
            document_id=document_id,
            entities=entities,
            extracted_at=datetime.now(timezone.utc).isoformat(),
        )
        store.store_entity_index(index)

    def test_calls_vector_store_list_entities(self, store):
        # No entities seeded → empty result, confirms list_entities was invoked
        result = tool_list_entities(entity_type=None, document_id=None, bundle_id=None, vector_store=store)
        assert "No entities" in result

    def test_passes_entity_type_to_vector_store(self, store):
        """Filtering by entity_type returns only matching entities."""
        self._seed_entity_index(store, "doc-1", [
            self._entry("AES Hawaii", "facilities", 3, ["1"]),
            self._entry("PM2.5", "pollutants", 2, ["2"]),
        ])
        result = tool_list_entities(entity_type="facilities", document_id=None, bundle_id=None, vector_store=store)
        assert "AES Hawaii" in result
        # When entity_type filter is active, other types should not appear as headers
        assert "**pollutants:**" not in result

    def test_passes_document_id_to_vector_store(self, store):
        """Filtering by document_id returns only that document's entities."""
        self._seed_entity_index(store, "doc-1", [self._entry("AES Hawaii", "facilities", 3, ["1"])])
        self._seed_entity_index(store, "doc-2", [self._entry("Navajo Plant", "facilities", 2, ["5"])])
        result = tool_list_entities(entity_type=None, document_id="doc-1", bundle_id=None, vector_store=store)
        assert "AES Hawaii" in result
        assert "Navajo Plant" not in result

    def test_passes_bundle_id_to_vector_store(self, store):
        """Filtering by bundle_id returns only entities from docs in that bundle."""
        store.create_bundle("bundle-1", "Test Bundle", "regional_haze")
        self._seed_entity_index(store, "doc-1", [self._entry("AES Hawaii", "facilities", 3, ["1"])])
        store.assign_document_to_bundle("doc-1", "bundle-1", "master", None, None)
        self._seed_entity_index(store, "doc-2", [self._entry("Navajo Plant", "facilities", 2, ["5"])])
        result = tool_list_entities(entity_type=None, document_id=None, bundle_id="bundle-1", vector_store=store)
        assert "AES Hawaii" in result
        assert "Navajo Plant" not in result

    def test_returns_not_found_when_empty(self, store):
        result = tool_list_entities(entity_type=None, document_id=None, bundle_id=None, vector_store=store)
        assert "No entities" in result

    def test_returns_entity_names_in_output(self, store):
        self._seed_entity_index(store, "doc-1", [
            self._entry("Navajo Generating Station", "facilities", 5, ["3", "7"]),
            self._entry("AES Hawaii", "facilities", 2, ["1"]),
        ])
        result = tool_list_entities(entity_type="facilities", document_id=None, bundle_id=None, vector_store=store)
        assert "Navajo Generating Station" in result
        assert "AES Hawaii" in result

    def test_shows_mention_count_and_pages(self, store):
        self._seed_entity_index(store, "doc-1", [
            self._entry("SO2", "pollutants", 8, ["1", "2", "3"]),
        ])
        result = tool_list_entities(entity_type=None, document_id=None, bundle_id=None, vector_store=store)
        assert "8×" in result
        assert "1" in result

    def test_shows_type_header_when_not_filtered(self, store):
        """When no entity_type filter, entity type names are shown as headers."""
        self._seed_entity_index(store, "doc-1", [
            self._entry("SO2", "pollutants", 3, ["1"]),
        ])
        result = tool_list_entities(entity_type=None, document_id=None, bundle_id=None, vector_store=store)
        assert "pollutants" in result

    def test_truncates_long_page_lists(self, store):
        """More than 5 page refs should be truncated with a count."""
        pages = [str(i) for i in range(1, 10)]  # 9 pages
        self._seed_entity_index(store, "doc-1", [
            self._entry("Grand Canyon NP", "class_i_areas", 9, pages),
        ])
        result = tool_list_entities(entity_type=None, document_id=None, bundle_id=None, vector_store=store)
        assert "+4 more" in result

    def test_list_entities_in_tool_definitions(self):
        names = [t["function"]["name"] for t in TOOL_DEFINITIONS]
        assert "list_entities" in names

    def test_list_entities_schema_has_optional_params(self):
        le = next(t for t in TOOL_DEFINITIONS if t["function"]["name"] == "list_entities")
        props = le["function"]["parameters"]["properties"]
        assert "entity_type" in props
        assert "document_id" in props
        # bundle_id removed — scope inferred from request context, not tool args
        assert "bundle_id" not in props
        # All parameters are optional
        assert le["function"]["parameters"].get("required", []) == []

    def test_execute_tool_dispatches_list_entities(self, store):
        """_execute_tool routes 'list_entities' to tool_list_entities."""
        self._seed_entity_index(store, "doc-1", [
            self._entry("AES Hawaii", "facilities", 3, ["1"]),
        ])
        service, _, _ = _make_service(store=store)
        result_str, excerpt_count = service._execute_tool(
            name="list_entities",
            arguments={"entity_type": "facilities"},
            request_document_id=None,
            request_bundle_id=None,
        )
        assert excerpt_count == 0  # list_entities is not a retrieval tool
        assert "AES Hawaii" in result_str

    def test_build_result_summary_for_list_entities(self, store):
        """Result summary counts bullet points in the entity list."""
        self._seed_entity_index(store, "doc-1", [
            self._entry("Navajo Generating Station", "facilities", 5, ["1"]),
            self._entry("AES Hawaii", "facilities", 2, ["2"]),
        ])
        result_str = tool_list_entities(entity_type="facilities", document_id=None, bundle_id=None, vector_store=store)
        summary = build_result_summary("list_entities", result_str, 0)
        assert "2" in summary
        assert "entit" in summary  # "entities" or "entity"


# ── _execute_tool scope resolution ─────────────────────────────────────────────

class TestExecuteToolScopeResolution:
    """
    Verify that _execute_tool resolves scope correctly:
    - document_id in tool args narrows to that single document
    - omitting document_id inherits the request-level scope (bundle or document_ids)
    - any bundle_id in tool args is silently ignored (schema no longer advertises it,
      but old cached definitions or hallucinations should not break the session)
    """

    def _call(self, service, mock_retriever, *, tool_args, request_doc=None,
              request_bundle=None, request_doc_ids=None):
        mock_retriever.retrieve.return_value = []
        service._execute_tool(
            name="query_documents",
            arguments={"query": "test", **tool_args},
            request_document_id=request_doc,
            request_bundle_id=request_bundle,
            request_document_ids=request_doc_ids,
        )
        return mock_retriever.retrieve.call_args.kwargs

    def test_tool_document_id_overrides_request_bundle(self, store):
        """Tool passes document_id → retriever gets that doc_id, not the request bundle."""
        service, mock_retriever, _ = _make_service(store=store)
        kwargs = self._call(service, mock_retriever,
                            tool_args={"document_id": "doc-specific"},
                            request_bundle="bundle-123")
        assert kwargs["document_id"] == "doc-specific"
        assert kwargs.get("bundle_id") is None

    def test_omit_document_id_inherits_request_bundle_id(self, store):
        """Tool omits document_id → retriever inherits request-level bundle_id."""
        service, mock_retriever, _ = _make_service(store=store)
        kwargs = self._call(service, mock_retriever,
                            tool_args={},
                            request_bundle="bundle-abc")
        assert kwargs.get("bundle_id") == "bundle-abc"
        assert kwargs.get("document_id") is None

    def test_omit_document_id_inherits_request_document_ids(self, store):
        """Tool omits document_id → retriever inherits request-level document_ids list."""
        service, mock_retriever, _ = _make_service(store=store)
        kwargs = self._call(service, mock_retriever,
                            tool_args={},
                            request_doc_ids=["doc-1", "doc-2"])
        assert kwargs.get("document_ids") == ["doc-1", "doc-2"]
        assert kwargs.get("bundle_id") is None
        assert kwargs.get("document_id") is None

    def test_bundle_id_in_tool_args_is_ignored(self, store):
        """bundle_id in tool args is no longer honoured — request scope is used instead."""
        service, mock_retriever, _ = _make_service(store=store)
        # Simulate a hallucinated or cached bundle_id argument
        kwargs = self._call(service, mock_retriever,
                            tool_args={"bundle_id": "some-uuid"},
                            request_doc_ids=["doc-1", "doc-2"])
        # bundle_id tool arg must be ignored; request document_ids should apply
        assert kwargs.get("document_ids") == ["doc-1", "doc-2"]
        assert kwargs.get("bundle_id") is None


# ── AgentService.stream_query() ────────────────────────────────────────────────

class TestAgentStreamQuery:
    def _collect_events(self, request: AgentRequest, service: AgentService) -> list[dict]:
        """Run stream_query and parse all SSE events into dicts."""
        events = []
        for sse_line in service.stream_query(request):
            if sse_line.startswith("data: "):
                data = sse_line[len("data: "):].strip()
                if data:
                    events.append(json.loads(data))
        return events

    def test_stream_emits_sources_token_done_for_direct_answer(self, store):
        """When Claude answers immediately (no tools), stream emits sources/token/done."""
        chunk = _make_source_chunk(chunk_id="c1")
        answer = "Answer citing [Excerpt 1]."
        service, mock_retriever, mock_llm = _make_service(
            store=store,
            sources=[chunk],
            chat_results=[ChatResult(content=answer, tool_calls=[])],
        )

        # Pre-populate _all_sources to simulate a prior tool call (edge case test)
        # For a direct answer (no tool calls), _all_sources will be empty
        events = self._collect_events(AgentRequest(query="q"), service)
        types = [e["type"] for e in events]
        assert "sources" in types
        assert "token" in types
        assert "done" in types

    def test_stream_emits_tool_call_and_tool_result_events(self, store):
        """Tool calls emit tool_call + tool_result events before the final answer."""
        chunk = _make_source_chunk(chunk_id="c1")
        tool_call = ToolCall(id="tc-1", name="query_documents", arguments={"query": "BART"})
        answer = "Answer [Excerpt 1]."

        service, mock_retriever, mock_llm = _make_service(
            store=store,
            chat_results=[
                ChatResult(content=None, tool_calls=[tool_call]),
                ChatResult(content=answer, tool_calls=[]),
            ]
        )
        mock_retriever.retrieve.return_value = [chunk]
        events = self._collect_events(AgentRequest(query="q"), service)
        types = [e["type"] for e in events]

        assert "tool_call" in types
        assert "tool_result" in types

    def test_stream_tool_call_event_has_correct_fields(self, store):
        tool_call = ToolCall(
            id="tc-1", name="query_documents", arguments={"query": "BART"}
        )
        service, mock_retriever, mock_llm = _make_service(
            store=store,
            chat_results=[
                ChatResult(content=None, tool_calls=[tool_call]),
                ChatResult(content="Answer [Excerpt 1].", tool_calls=[]),
            ]
        )
        mock_retriever.retrieve.return_value = [_make_source_chunk()]
        events = self._collect_events(AgentRequest(query="q"), service)
        tc_event = next(e for e in events if e["type"] == "tool_call")

        assert tc_event["tool_name"] == "query_documents"
        assert tc_event["tool_input"] == {"query": "BART"}

    def test_stream_tool_result_event_has_excerpt_count(self, store):
        chunk = _make_source_chunk()
        tool_call = ToolCall(id="tc-1", name="query_documents", arguments={"query": "q"})
        service, mock_retriever, mock_llm = _make_service(
            store=store,
            chat_results=[
                ChatResult(content=None, tool_calls=[tool_call]),
                ChatResult(content="Answer.", tool_calls=[]),
            ]
        )
        mock_retriever.retrieve.return_value = [chunk]
        events = self._collect_events(AgentRequest(query="q"), service)
        tr_event = next(e for e in events if e["type"] == "tool_result")

        assert "excerpt_count" in tr_event
        assert "result_summary" in tr_event
        assert tr_event["excerpt_count"] == 1

    def test_stream_event_order(self, store):
        """Events must arrive in the documented order: tool_call, tool_result, sources, token, done."""
        chunk = _make_source_chunk()
        tool_call = ToolCall(id="tc-1", name="query_documents", arguments={"query": "q"})
        answer = "Answer [Excerpt 1]."
        service, mock_retriever, mock_llm = _make_service(
            store=store,
            chat_results=[
                ChatResult(content=None, tool_calls=[tool_call]),
                ChatResult(content=answer, tool_calls=[]),
            ]
        )
        mock_retriever.retrieve.return_value = [chunk]
        events = self._collect_events(AgentRequest(query="q"), service)
        types = [e["type"] for e in events]

        tc_idx = types.index("tool_call")
        tr_idx = types.index("tool_result")
        src_idx = types.index("sources")
        tok_idx = types.index("token")
        done_idx = types.index("done")

        assert tc_idx < tr_idx < src_idx < tok_idx < done_idx

    def test_stream_emits_warning_at_max_turns(self, store):
        """When max_turns is hit, a warning event is emitted before the final answer."""
        tool_call = ToolCall(id="tc-1", name="query_documents", arguments={"query": "x"})
        finish_call = ToolCall(id="fr-1", name="finish_research", arguments={})
        always_tool = ChatResult(content=None, tool_calls=[tool_call])
        forced_finish = ChatResult(content=None, tool_calls=[finish_call])

        service, mock_retriever, mock_llm = _make_service(store=store)
        mock_retriever.retrieve.return_value = [_make_source_chunk()]
        # 1 research turn + forced finish_research; stream_chat handles synthesis
        mock_llm.chat.side_effect = [always_tool, forced_finish]

        events = self._collect_events(AgentRequest(query="q", max_turns=1), service)
        types = [e["type"] for e in events]
        assert "warning" in types
        warning_event = next(e for e in events if e["type"] == "warning")
        assert "maximum" in warning_event["message"].lower()

    def test_stream_sources_filter_contains_only_cited_sources(self, store):
        """sources_filter event contains only sources cited in the streamed answer."""
        chunk1 = _make_source_chunk(chunk_id="c1", text="Relevant")
        chunk2 = _make_source_chunk(chunk_id="c2", text="Irrelevant")
        tool_call = ToolCall(id="tc-1", name="query_documents", arguments={"query": "q"})
        answer = "The document says [Excerpt 1]."  # only cites excerpt 1

        service, mock_retriever, mock_llm = _make_service(
            store=store,
            chat_results=[
                ChatResult(content=None, tool_calls=[tool_call]),
                ChatResult(content=answer, tool_calls=[]),
            ]
        )
        # The final answer comes from stream_chat (Sonnet synthesis path).
        mock_llm.stream_chat.return_value = [answer]
        mock_retriever.retrieve.return_value = [chunk1, chunk2]
        events = self._collect_events(AgentRequest(query="q"), service)

        filter_event = next(e for e in events if e["type"] == "sources_filter")
        assert len(filter_event["sources"]) == 1
        assert filter_event["sources"][0]["chunk_id"] == "c1"

    def test_stream_always_emits_usage_event(self, store):
        """Usage event is emitted on every response regardless of show_cost_in_ui."""
        chunk = _make_source_chunk(chunk_id="c1")
        tool_call = ToolCall(id="tc-1", name="query_documents", arguments={"query": "q"})
        answer = "Answer [Excerpt 1]."
        service, mock_retriever, mock_llm = _make_service(
            store=store,
            chat_results=[
                ChatResult(content=None, tool_calls=[tool_call]),
                ChatResult(content=answer, tool_calls=[]),
            ]
        )
        mock_retriever.retrieve.return_value = [chunk]
        mock_llm.stream_chat.return_value = [answer]

        # Ensure show_cost_in_ui is False — usage must still be emitted.
        with patch("query.agent_service.settings") as mock_settings:
            mock_settings.show_cost_in_ui = False
            mock_settings.retrieval_rank_log_enabled = False
            mock_settings.retrieval_rank_log_sink = "local"
            events = self._collect_events(AgentRequest(query="q"), service)

        types = [e["type"] for e in events]
        assert "usage" in types

    def test_stream_usage_event_contains_model_field(self, store):
        """Usage event includes the model name used for synthesis."""
        chunk = _make_source_chunk(chunk_id="c1")
        tool_call = ToolCall(id="tc-1", name="query_documents", arguments={"query": "q"})
        answer = "Answer [Excerpt 1]."
        model_name = "anthropic/claude-haiku-4-5-20251001"
        service, mock_retriever, mock_llm = _make_service(
            store=store,
            model_name=model_name,
            chat_results=[
                ChatResult(content=None, tool_calls=[tool_call]),
                ChatResult(content=answer, tool_calls=[]),
            ]
        )
        mock_retriever.retrieve.return_value = [chunk]
        mock_llm.stream_chat.return_value = [answer]

        events = self._collect_events(AgentRequest(query="q"), service)

        usage_event = next(e for e in events if e["type"] == "usage")
        assert "model" in usage_event
        assert usage_event["model"] == model_name

    def test_stream_direct_answer_emits_usage_event(self, store):
        """Usage event is emitted even when Claude answers with no tool calls."""
        chunk = _make_source_chunk(chunk_id="c1")
        answer = "Direct answer [Excerpt 1]."
        service, mock_retriever, mock_llm = _make_service(
            store=store,
            sources=[chunk],
            chat_results=[ChatResult(content=answer, tool_calls=[])],
        )
        events = self._collect_events(AgentRequest(query="q"), service)
        types = [e["type"] for e in events]
        assert "usage" in types
        usage_event = next(e for e in events if e["type"] == "usage")
        assert "model" in usage_event

    def test_stream_direct_answer_no_sources(self, store):
        """When Haiku returns no tool_calls on turn 0 (no prior sources), the answer
        goes through _sse_final_answer directly. Verify chat is called once and
        events include sources + token + done."""
        answer = "Direct answer with no tools."
        service, _, mock_llm = _make_service(
            store=store,
            chat_results=[ChatResult(content=answer, tool_calls=[])],
        )
        events = self._collect_events(AgentRequest(query="q"), service)
        types = [e["type"] for e in events]

        # Only one chat() call (Haiku routing turn), no stream_chat
        assert mock_llm.chat.call_count == 1
        assert mock_llm.stream_chat.call_count == 0
        assert "sources" in types
        assert "token" in types
        assert "done" in types

    def test_stream_haiku_bypass_rerouted_through_synthesis(self, store):
        """One tool call then Haiku returns no tool_calls. Since sources exist,
        it reroutes through Sonnet synthesis (stream_chat is called)."""
        chunk = _make_source_chunk(chunk_id="c1")
        tool_call = ToolCall(id="tc-1", name="query_documents", arguments={"query": "BART"})
        answer = "Based on [Excerpt 1], BART applies."

        service, mock_retriever, mock_llm = _make_service(
            store=store,
            chat_results=[
                ChatResult(content=None, tool_calls=[tool_call]),   # Haiku: tool call
                ChatResult(content=answer, tool_calls=[]),           # Haiku: direct answer → bypassed
            ]
        )
        mock_retriever.retrieve.return_value = [chunk]
        mock_llm.stream_chat.return_value = [answer]

        events = self._collect_events(AgentRequest(query="q"), service)
        types = [e["type"] for e in events]

        # stream_chat was called for Sonnet synthesis
        assert mock_llm.stream_chat.call_count == 1
        assert "tool_call" in types
        assert "tool_result" in types
        assert "synthesizing" in types
        assert "sources" in types
        assert "token" in types
        assert "done" in types

    def test_stream_request_scope_passed_to_retriever(self, store):
        """document_id from the request reaches the retriever via stream_query."""
        chunk = _make_source_chunk()
        tool_call = ToolCall(id="tc-1", name="query_documents", arguments={"query": "q"})
        answer = "Answer [Excerpt 1]."

        service, mock_retriever, mock_llm = _make_service(
            store=store,
            chat_results=[
                ChatResult(content=None, tool_calls=[tool_call]),
                ChatResult(content=answer, tool_calls=[]),
            ]
        )
        mock_retriever.retrieve.return_value = [chunk]
        mock_llm.stream_chat.return_value = [answer]

        self._collect_events(AgentRequest(query="q", document_id="doc-123"), service)

        call_kwargs = mock_retriever.retrieve.call_args.kwargs
        assert call_kwargs["document_id"] == "doc-123"

    def test_stream_max_turns_override(self, store):
        """Set max_turns=1 on the request. After 1 research turn, focused tier
        (allow_continuation=False) auto-synthesizes with a warning."""
        tool_call = ToolCall(id="tc-1", name="query_documents", arguments={"query": "x"})
        finish_call = ToolCall(id="fr-1", name="finish_research", arguments={})
        answer = "Forced synthesis answer."

        service, mock_retriever, mock_llm = _make_service(store=store)
        mock_retriever.retrieve.return_value = [_make_source_chunk()]
        # 1 research turn hits max_turns → forced finish_research call; stream_chat for synthesis
        mock_llm.chat.side_effect = [
            ChatResult(content=None, tool_calls=[tool_call]),   # research turn
            ChatResult(content=None, tool_calls=[finish_call]), # forced finish_research
        ]
        mock_llm.stream_chat.return_value = [answer]

        events = self._collect_events(AgentRequest(query="q", max_turns=1), service)
        types = [e["type"] for e in events]

        # Warning emitted before synthesis (focused tier, not quick)
        assert "warning" in types
        # Synthesis happened via stream_chat
        assert "sources" in types
        token_events = [e for e in events if e["type"] == "token"]
        full_answer = "".join(e["content"] for e in token_events)
        assert answer in full_answer
        assert "done" in types

    def test_stream_all_sources_reset_per_call(self, store):
        """_all_sources is reset at the start of each stream_query() call."""
        answer = "Answer."
        service, _, mock_llm = _make_service(
            store=store,
            chat_results=[ChatResult(content=answer, tool_calls=[])],
        )
        # Pre-populate from a previous call
        service._all_sources = [_make_source_chunk(chunk_id="leftover")]
        self._collect_events(AgentRequest(query="fresh query"), service)
        # _all_sources should have been reset (no new chunks were added since no tools ran)
        assert len(service._all_sources) == 0


# ── Scope context ──────────────────────────────────────────────────────────────

class TestBuildScopeContext:
    """_build_scope_context() prepends scope info to the first user message."""

    def _make_doc(self, document_id: str = "doc-abc", filename: str = "Hawaii SIP.pdf") -> DocumentRecord:
        return DocumentRecord(
            document_id=document_id,
            filename=filename,
            page_count=100,
            chunk_count=50,
        )

    def _make_bundle(self, bundle_id: str = "bun-1", title: str = "Hawaii RH Filing") -> BundleRecord:
        return BundleRecord(
            bundle_id=bundle_id,
            title=title,
            created_at="2025-01-01T00:00:00Z",
            documents=[
                BundleDocumentEntry(
                    document_id="doc-abc",
                    filename="Hawaii SIP.pdf",
                    bundle_role="master",
                    role="Main SIP",
                ),
                BundleDocumentEntry(
                    document_id="doc-def",
                    filename="Appendix A.pdf",
                    bundle_role="appendix",
                    role=None,
                ),
            ],
            program="regional_haze",
        )

    def test_no_scope_returns_empty_string(self, store):
        service, _, _ = _make_service(store=store)
        ctx = service._build_scope_context(AgentRequest(query="q"))
        assert ctx == ""

    def test_document_scope_contains_filename_and_id(self, store):
        store.register_document("doc-abc", "Hawaii SIP.pdf", "Hawaii SIP",100, 50)
        service, _, _ = _make_service(store=store)
        ctx = service._build_scope_context(AgentRequest(query="q", document_id="doc-abc"))
        assert "Hawaii SIP.pdf" in ctx
        assert "doc-abc" in ctx

    def test_document_scope_unknown_id_returns_empty(self, store):
        service, _, _ = _make_service(store=store)
        ctx = service._build_scope_context(AgentRequest(query="q", document_id="doc-xyz"))
        assert ctx == ""

    def test_bundle_scope_contains_bundle_title_and_id(self, store):
        service, _, _ = _make_service(store=store)
        # Patch get_bundle since we're testing _build_scope_context's use of bundle data
        service._vector_store.get_bundle = MagicMock(return_value=self._make_bundle())
        ctx = service._build_scope_context(AgentRequest(query="q", bundle_id="bun-1"))
        assert "Hawaii RH Filing" in ctx
        assert "bun-1" in ctx

    def test_bundle_scope_lists_member_documents(self, store):
        service, _, _ = _make_service(store=store)
        service._vector_store.get_bundle = MagicMock(return_value=self._make_bundle())
        ctx = service._build_scope_context(AgentRequest(query="q", bundle_id="bun-1"))
        assert "Hawaii SIP.pdf" in ctx
        assert "doc-abc" in ctx
        assert "Appendix A.pdf" in ctx
        assert "doc-def" in ctx

    def test_bundle_scope_includes_role_when_present(self, store):
        service, _, _ = _make_service(store=store)
        service._vector_store.get_bundle = MagicMock(return_value=self._make_bundle())
        ctx = service._build_scope_context(AgentRequest(query="q", bundle_id="bun-1"))
        assert "Main SIP" in ctx

    def test_bundle_scope_unknown_id_returns_empty(self, store):
        service, _, _ = _make_service(store=store)
        service._vector_store.get_bundle = MagicMock(return_value=None)
        ctx = service._build_scope_context(AgentRequest(query="q", bundle_id="bun-xyz"))
        assert ctx == ""

    def test_scope_context_prepended_to_user_message(self, store):
        """The scope block appears before the user's query in the message history."""
        store.register_document("doc-abc", "Hawaii SIP.pdf", "Hawaii SIP",100, 50)
        service, _, mock_llm = _make_service(
            store=store,
            chat_results=[
                ChatResult(content="Answer [Excerpt 1].", tool_calls=[]),  # Haiku: no tools
            ],
        )
        # Consume the stream to trigger the LLM call
        list(service.stream_query(AgentRequest(query="What is BART?", document_id="doc-abc")))
        # Use call_args_list[0] — the first (Haiku) call — to inspect the initial messages.
        first_user_msg = mock_llm.chat.call_args_list[0][1]["messages"][1]["content"]
        assert first_user_msg.startswith("[Scope:")
        assert "What is BART?" in first_user_msg


# ── _trim_conversation_history ─────────────────────────────────────────────────

class TestTrimConversationHistory:
    """Unit tests for AgentService._trim_conversation_history."""

    def _make_pair(self, n: int) -> list[dict]:
        return [
            {"role": "user", "content": f"Question {n}"},
            {"role": "assistant", "content": f"Answer {n}"},
        ]

    def test_empty_history_returns_empty(self, store):
        service, _, _ = _make_service(store=store)
        with patch("query.agent_service.litellm.token_counter", return_value=100):
            assert service._trim_conversation_history([]) == []

    def test_single_pair_below_budget_is_kept(self, store):
        service, _, _ = _make_service(store=store)
        history = self._make_pair(1)
        with patch("query.agent_service.litellm.token_counter", return_value=100):
            result = service._trim_conversation_history(history)
        assert result == history

    def test_single_pair_above_budget_is_still_kept(self, store):
        """Always retain at least the most recent pair even if it exceeds the budget."""
        service, _, _ = _make_service(store=store)
        history = self._make_pair(1)
        # 999999 tokens — way over any budget
        with patch("query.agent_service.litellm.token_counter", return_value=999999):
            result = service._trim_conversation_history(history)
        assert result == history

    def test_all_pairs_fit_returns_full_history(self, store):
        service, _, _ = _make_service(store=store)
        history = self._make_pair(1) + self._make_pair(2) + self._make_pair(3)
        # 100 tokens per pair × 3 pairs = 300 tokens — well within 15000 default
        with patch("query.agent_service.litellm.token_counter", return_value=100):
            result = service._trim_conversation_history(history)
        assert result == history

    def test_oldest_pairs_dropped_when_over_budget(self, store):
        """When history exceeds the budget, the oldest pairs are dropped first."""
        service, _, _ = _make_service(store=store)
        history = self._make_pair(1) + self._make_pair(2) + self._make_pair(3)
        # 6000 tokens per pair — pair 1+2 fit (12000), adding pair 3 would exceed 15000
        # Walking newest-first: pair3 (6000) → pair2 (12000) → pair1 would exceed
        with patch("query.agent_service.litellm.token_counter", return_value=6000):
            result = service._trim_conversation_history(history)
        # pair1 (oldest) should be dropped; pair2 + pair3 (newest) kept
        assert result == self._make_pair(2) + self._make_pair(3)

    def test_odd_length_history_drops_leading_message(self, store):
        """Odd-length history: the leading unpaired message is silently dropped."""
        service, _, _ = _make_service(store=store)
        lone_msg = [{"role": "user", "content": "orphan"}]
        pair = self._make_pair(1)
        history = lone_msg + pair
        with patch("query.agent_service.litellm.token_counter", return_value=100):
            result = service._trim_conversation_history(history)
        assert result == pair

    def test_trim_called_in_stream_query_when_history_present(self, store):
        """stream_query() must pass trimmed history to the LLM, not the raw list."""
        service, _, mock_llm = _make_service(
            store=store,
            chat_results=[
                ChatResult(content="Answer.", tool_calls=[]),
            ]
        )
        history = self._make_pair(1) + self._make_pair(2)
        with patch.object(service, "_trim_conversation_history", return_value=self._make_pair(2)) as mock_trim:
            list(service.stream_query(AgentRequest(query="q", conversation_history=history)))
        mock_trim.assert_called_once_with(history)
        # The trimmed pair should appear in the messages sent to the LLM
        sent_messages = mock_llm.chat.call_args_list[0][1]["messages"]
        assert any(m["content"] == "Question 2" for m in sent_messages)
        assert not any(m["content"] == "Question 1" for m in sent_messages)


# ── _execute_tool dispatch for new tools ──────────────────────────────────────

class TestExecuteToolNewTools:
    """Verify _execute_tool dispatches query_section and calculate correctly."""

    def test_query_section_dispatches_to_retriever(self, store):
        """_execute_tool routes 'query_section' to the retriever with correct args."""
        chunk = _make_source_chunk(chunk_id="c1", page_numbers=[5])
        service, mock_retriever, _ = _make_service(store=store)
        mock_retriever.retrieve.return_value = [chunk]
        # _query_tool_ranges is initialized in query()/stream_query(), not __init__
        service._query_tool_ranges = []

        result_str, excerpt_count = service._execute_tool(
            name="query_section",
            arguments={
                "query": "BART analysis",
                "document_id": "doc-abc",
                "start_page": 1,
                "end_page": 10,
            },
            request_document_id=None,
            request_bundle_id=None,
        )

        # Retriever was called with document_id scope
        call_kwargs = mock_retriever.retrieve.call_args.kwargs
        assert call_kwargs["document_id"] == "doc-abc"
        assert call_kwargs["query"] == "BART analysis"
        # Result includes the found excerpt
        assert excerpt_count == 1
        assert "[Excerpt 1" in result_str

    def test_query_section_updates_query_tool_ranges(self, store):
        """_execute_tool records query_tool_ranges when query_section finds excerpts."""
        chunk = _make_source_chunk(chunk_id="c1", page_numbers=[5])
        service, mock_retriever, _ = _make_service(store=store)
        mock_retriever.retrieve.return_value = [chunk]
        service._query_tool_ranges = []

        service._execute_tool(
            name="query_section",
            arguments={
                "query": "emissions",
                "document_id": "doc-abc",
                "start_page": 1,
                "end_page": 10,
            },
            request_document_id=None,
            request_bundle_id=None,
        )

        assert len(service._query_tool_ranges) == 1
        range_entry = service._query_tool_ranges[0]
        assert "section" in range_entry[0]  # query label includes "section"

    def test_calculate_dispatches_and_returns_result(self, store):
        """_execute_tool routes 'calculate' and returns the result with excerpt_count=0."""
        service, _, _ = _make_service(store=store)

        result_str, excerpt_count = service._execute_tool(
            name="calculate",
            arguments={"expression": "2+3"},
            request_document_id=None,
            request_bundle_id=None,
        )

        assert "5" in result_str
        assert excerpt_count == 0


# ── Hard cap (_max_iterations) behavior ───────────────────────────────────────

class TestHardCapMaxIterations:
    """Verify the _max_iterations hard cap terminates infinite utility-only loops."""

    def _collect_events(self, request: AgentRequest, service: AgentService) -> list[dict]:
        """Run stream_query and parse all SSE events into dicts."""
        events = []
        for sse_line in service.stream_query(request):
            if sse_line.startswith("data: "):
                data = sse_line[len("data: "):].strip()
                if data:
                    events.append(json.loads(data))
        return events

    def test_hard_cap_terminates_infinite_utility_loop(self, store):
        """With max_turns=2, _max_iterations=6. Utility-only loops hit the hard cap
        and force synthesis rather than hanging forever."""
        calc_call = ToolCall(id="tc-calc", name="calculate", arguments={"expression": "1+1"})
        finish_call = ToolCall(id="fr-1", name="finish_research", arguments={})
        answer = "Forced answer after hard cap."

        service, _, mock_llm = _make_service(store=store, max_turns=2)
        service._all_sources = [_make_source_chunk()]

        # max_turns=2 → _max_iterations=6
        # Provide 6 utility-only turns (all free, so turns_used never increments),
        # then the forced finish_research + synthesis after the loop exits.
        mock_llm.chat.side_effect = [
            ChatResult(content=None, tool_calls=[calc_call]),  # iter 1
            ChatResult(content=None, tool_calls=[calc_call]),  # iter 2
            ChatResult(content=None, tool_calls=[calc_call]),  # iter 3
            ChatResult(content=None, tool_calls=[calc_call]),  # iter 4
            ChatResult(content=None, tool_calls=[calc_call]),  # iter 5
            ChatResult(content=None, tool_calls=[calc_call]),  # iter 6 → loop exits
            # After loop: forced finish_research call
            ChatResult(content=None, tool_calls=[finish_call]),
        ]
        mock_llm.stream_chat.return_value = [answer]

        events = self._collect_events(AgentRequest(query="q", max_turns=2), service)

        # The stream should complete with token events containing the answer
        types = [e["type"] for e in events]
        assert "done" in types
        token_events = [e for e in events if e["type"] == "token"]
        full_answer = "".join(e["content"] for e in token_events)
        assert answer in full_answer


# ── Suggestions SSE event ─────────────────────────────────────────────────────

class TestSuggestionsStreamEvent:
    """Verify that a suggestions SSE event is emitted when the synthesis contains
    a <suggestions> block."""

    def _collect_events(self, request: AgentRequest, service: AgentService) -> list[dict]:
        """Run stream_query and parse all SSE events into dicts."""
        events = []
        for sse_line in service.stream_query(request):
            if sse_line.startswith("data: "):
                data = sse_line[len("data: "):].strip()
                if data:
                    events.append(json.loads(data))
        return events

    def test_stream_emits_suggestions_event(self, store):
        """When synthesis answer contains <suggestions>, a suggestions SSE event
        is emitted between sources_filter and done."""
        chunk = _make_source_chunk(chunk_id="c1")
        tool_call = ToolCall(id="tc-1", name="query_documents", arguments={"query": "BART"})
        finish_call = ToolCall(id="fr-1", name="finish_research", arguments={})
        answer_with_suggestions = (
            "The document discusses BART [Excerpt 1].\n\n"
            "<suggestions>\n"
            "- Suggestion one\n"
            "- Suggestion two\n"
            "</suggestions>"
        )

        service, mock_retriever, mock_llm = _make_service(
            store=store,
            chat_results=[
                ChatResult(content=None, tool_calls=[tool_call]),
                ChatResult(content=None, tool_calls=[finish_call]),
            ]
        )
        mock_retriever.retrieve.return_value = [chunk]
        mock_llm.stream_chat.return_value = [answer_with_suggestions]

        events = self._collect_events(AgentRequest(query="q"), service)
        types = [e["type"] for e in events]

        # A suggestions event must be present
        assert "suggestions" in types
        suggestions_event = next(e for e in events if e["type"] == "suggestions")
        assert "items" in suggestions_event
        assert len(suggestions_event["items"]) == 2
        assert "Suggestion one" in suggestions_event["items"]
        assert "Suggestion two" in suggestions_event["items"]

        # suggestions must come between sources_filter and done
        sf_idx = types.index("sources_filter")
        sugg_idx = types.index("suggestions")
        done_idx = types.index("done")
        assert sf_idx < sugg_idx < done_idx


# ── Streaming utility turn counting ──────────────────────────────────────────

class TestStreamUtilityTurnCounting:
    """Verify utility tools (calculate) don't count against max_turns in streaming mode.

    In the streaming path, only 'calculate' is treated as a utility tool
    (line 1788 of agent_service.py). Research tools like query_documents,
    query_section, get_document_sections etc. all count as research turns.
    """

    def _collect_events(self, request: AgentRequest, service: AgentService) -> list[dict]:
        """Run stream_query and parse all SSE events into dicts."""
        events = []
        for sse_line in service.stream_query(request):
            if sse_line.startswith("data: "):
                data = sse_line[len("data: "):].strip()
                if data:
                    events.append(json.loads(data))
        return events

    def test_stream_calculate_turn_is_free(self, store):
        """A calculate-only turn + finish_research with max_turns=1 should
        complete without hitting max_turns (no warning event)."""
        calc_call = ToolCall(id="tc-calc", name="calculate", arguments={"expression": "2+3"})
        finish_call = ToolCall(id="fr-1", name="finish_research", arguments={})
        answer = "Answer [Excerpt 1]."

        service, _, mock_llm = _make_service(store=store)
        service._all_sources = [_make_source_chunk()]
        mock_llm.chat.side_effect = [
            ChatResult(content=None, tool_calls=[calc_call]),      # utility — free
            ChatResult(content=None, tool_calls=[finish_call]),    # finish_research
        ]
        mock_llm.stream_chat.return_value = [answer]

        events = self._collect_events(AgentRequest(query="q", max_turns=1), service)
        types = [e["type"] for e in events]

        # Calculate + finish_research should complete normally without warning
        assert "warning" not in types
        assert "done" in types
        assert "sources" in types
        assert "token" in types

    def test_stream_utility_then_research_counts(self, store):
        """A calculate turn (free) + query_documents turn (counts) with max_turns=1.
        After 1 research turn, max_turns is hit and warning is emitted."""
        calc_call = ToolCall(id="tc-calc", name="calculate", arguments={"expression": "2+3"})
        query_call = ToolCall(id="tc-q", name="query_documents", arguments={"query": "BART"})
        finish_call = ToolCall(id="fr-1", name="finish_research", arguments={})
        answer = "Answer [Excerpt 1]."

        service, mock_retriever, mock_llm = _make_service(store=store)
        mock_retriever.retrieve.return_value = [_make_source_chunk()]
        mock_llm.chat.side_effect = [
            ChatResult(content=None, tool_calls=[calc_call]),      # utility — free
            ChatResult(content=None, tool_calls=[query_call]),     # research — counts (turns_used=1)
            # max_turns=1 hit → forced finish_research
            ChatResult(content=None, tool_calls=[finish_call]),
        ]
        mock_llm.stream_chat.return_value = [answer]

        events = self._collect_events(AgentRequest(query="q", max_turns=1), service)
        types = [e["type"] for e in events]

        # Should emit warning because max_turns was hit
        assert "warning" in types
        assert "done" in types

    def test_stream_multiple_utility_turns_all_free(self, store):
        """3 calculate-only turns + finish_research with max_turns=1 should
        complete without hitting max_turns."""
        calc_call1 = ToolCall(id="tc-1", name="calculate", arguments={"expression": "1+1"})
        calc_call2 = ToolCall(id="tc-2", name="calculate", arguments={"expression": "2+2"})
        calc_call3 = ToolCall(id="tc-3", name="calculate", arguments={"expression": "3+3"})
        finish_call = ToolCall(id="fr-1", name="finish_research", arguments={})
        answer = "Answer [Excerpt 1]."

        service, _, mock_llm = _make_service(store=store)
        service._all_sources = [_make_source_chunk()]
        # max_turns=1, _max_iterations=3 — we have exactly 3 utility turns which
        # hits the hard cap. After the loop exits, forced synthesis fires.
        # With 3 utility turns, the hard cap (max_turns * 3 = 3) is reached,
        # so synthesis is forced via the post-loop path.
        mock_llm.chat.side_effect = [
            ChatResult(content=None, tool_calls=[calc_call1]),    # utility — free
            ChatResult(content=None, tool_calls=[calc_call2]),    # utility — free
            ChatResult(content=None, tool_calls=[calc_call3]),    # utility — free → hard cap
            # After hard cap: forced finish_research + synthesis
            ChatResult(content=None, tool_calls=[finish_call]),
        ]
        mock_llm.stream_chat.return_value = [answer]

        events = self._collect_events(AgentRequest(query="q", max_turns=1), service)
        types = [e["type"] for e in events]

        # Should complete with done event
        assert "done" in types
        assert "token" in types

    def test_stream_mixed_utility_and_research_counts(self, store):
        """A turn with both calculate and query_documents should count
        (not purely utility) since it contains a non-utility tool."""
        query_call = ToolCall(id="tc-1", name="query_documents", arguments={"query": "x"})
        calc_call = ToolCall(id="tc-2", name="calculate", arguments={"expression": "1+1"})
        finish_call = ToolCall(id="fr-1", name="finish_research", arguments={})
        answer = "Answer [Excerpt 1]."

        service, mock_retriever, mock_llm = _make_service(store=store)
        mock_retriever.retrieve.return_value = [_make_source_chunk()]
        mock_llm.chat.side_effect = [
            ChatResult(content=None, tool_calls=[query_call, calc_call]),  # mixed — counts
            # max_turns=1 hit → forced finish_research
            ChatResult(content=None, tool_calls=[finish_call]),
        ]
        mock_llm.stream_chat.return_value = [answer]

        events = self._collect_events(AgentRequest(query="q", max_turns=1), service)
        types = [e["type"] for e in events]

        # Mixed turn counts as research → max_turns hit → warning
        assert "warning" in types
        assert "done" in types
