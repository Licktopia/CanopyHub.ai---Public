"""
Tests for query/tools/implementations.py

All public functions are pure or have explicit dependency injection, so they
can be tested in isolation without instantiating AgentService.

Tests cover:
  - format_page_info: doc_page_numbers present, only pdf pages, no pages
  - format_query_log: empty, single query, multiple queries, query counter
  - build_result_summary: each tool name (query_documents, list_documents,
    get_document_sections, list_entities, unknown)
  - tool_list_documents: unscoped, document_id scope, bundle_id scope,
    document_ids scope, empty result
  - tool_get_document_sections: normal with sections, already-retrieved guard,
    no sections found, section count truncation
  - tool_list_entities: no entries, entries grouped by type, filtered by type,
    scoped to document, page truncation at 5 refs
"""

from unittest.mock import MagicMock

import pytest

from shared.models.schemas import (
    ChunkType,
    DocumentRecord,
    DocumentType,
    EntityIndexEntry,
    SourceChunk,
)
from query.tools.implementations import (
    build_result_summary,
    format_page_info,
    format_query_log,
    tool_get_document_sections,
    tool_list_documents,
    tool_list_entities,
    tool_query_documents,
)


# ── Fixtures ───────────────────────────────────────────────────────────────────


def _make_chunk(
    chunk_id: str = "chunk-001",
    document_name: str = "Hawaii SIP",
    page_numbers: list[int] | None = None,
    doc_page_numbers: list[str] | None = None,
    section_title: str | None = "Chapter 2",
    text: str = "BART analysis for AES Hawaii.",
    document_id: str = "doc-abc",
    chunk_type: ChunkType = ChunkType.TEXT,
) -> SourceChunk:
    return SourceChunk(
        chunk_id=chunk_id,
        document_id=document_id,
        document_name=document_name,
        page_numbers=page_numbers or [10],
        doc_page_numbers=doc_page_numbers,
        section_title=section_title,
        text=text,
        chunk_type=chunk_type,
    )


def _make_doc_record(
    document_id: str = "doc-abc",
    filename: str = "hawaii_sip.pdf",
    document_name: str = "Hawaii SIP",
    document_type: DocumentType = DocumentType.REGIONAL_HAZE_SIP,
    page_count: int = 250,
    chunk_count: int = 400,
    bundle_id: str | None = None,
    bundle_role: str | None = None,
) -> DocumentRecord:
    return DocumentRecord(
        document_id=document_id,
        filename=filename,
        document_name=document_name,
        document_type=document_type,
        page_count=page_count,
        chunk_count=chunk_count,
        bundle_id=bundle_id,
        bundle_role=bundle_role,
    )


def _make_entity_entry(
    name: str = "AES Hawaii",
    entity_type: str = "facilities",
    mention_count: int = 5,
    pages: list[str] | None = None,
    document_id: str = "doc-abc",
) -> EntityIndexEntry:
    return EntityIndexEntry(
        name=name,
        entity_type=entity_type,
        mention_count=mention_count,
        pages=pages or ["10", "23", "45"],
        document_id=document_id,
    )


# ── format_page_info ───────────────────────────────────────────────────────────


def test_format_page_info_with_doc_page_numbers():
    chunk = _make_chunk(page_numbers=[15], doc_page_numbers=["8"])
    result = format_page_info(chunk)
    assert "Page 8" in result
    assert "PDF p.15" in result


def test_format_page_info_multiple_pages():
    chunk = _make_chunk(page_numbers=[15, 16], doc_page_numbers=["8", "9"])
    result = format_page_info(chunk)
    assert "8, 9" in result
    assert "15, 16" in result


def test_format_page_info_pdf_only_when_no_doc_pages():
    chunk = _make_chunk(page_numbers=[42], doc_page_numbers=None)
    result = format_page_info(chunk)
    assert "PDF Page 42" in result
    assert "p." not in result  # no "PDF p.X" doc-page format


def test_format_page_info_empty_when_no_pages():
    # Build SourceChunk directly to avoid the _make_chunk helper defaulting page_numbers
    chunk = SourceChunk(
        chunk_id="c",
        document_id="d",
        document_name="n",
        page_numbers=[],
        doc_page_numbers=None,
        section_title=None,
        text="text",
        chunk_type=ChunkType.TEXT,
    )
    result = format_page_info(chunk)
    assert result == ""


def test_format_page_info_empty_doc_pages_falls_back_to_pdf():
    chunk = _make_chunk(page_numbers=[7], doc_page_numbers=[])
    # doc_page_numbers is empty list — falsy, so falls through to pdf-only branch
    result = format_page_info(chunk)
    assert "PDF Page 7" in result


# ── format_query_log ───────────────────────────────────────────────────────────


def test_format_query_log_empty_returns_empty_string():
    result = format_query_log([])
    assert result == ""


def test_format_query_log_single_query():
    result = format_query_log(["BART analysis AES Hawaii"])
    assert "BART analysis AES Hawaii" in result
    assert "1 query_documents call" in result


def test_format_query_log_multiple_queries():
    queries = ["first query", "second query", "third query"]
    result = format_query_log(queries)
    assert "3 query_documents call" in result
    for i, q in enumerate(queries, 1):
        assert f'{i}. "{q}"' in result


def test_format_query_log_includes_do_not_repeat_warning():
    result = format_query_log(["some query"])
    assert "Do NOT repeat" in result


def test_format_query_log_starts_with_newline():
    """Result starts with \n so it appends cleanly after the main content."""
    result = format_query_log(["q"])
    assert result.startswith("\n")


# ── build_result_summary ───────────────────────────────────────────────────────


def test_build_result_summary_query_documents_zero():
    result = build_result_summary("query_documents", "", 0)
    assert "0" in result
    assert "excerpt" in result


def test_build_result_summary_query_documents_one():
    result = build_result_summary("query_documents", "", 1)
    assert "1 excerpt" in result
    assert "excerpts" not in result  # singular


def test_build_result_summary_query_documents_plural():
    result = build_result_summary("query_documents", "", 3)
    assert "3 excerpts" in result


def test_build_result_summary_list_documents():
    result_str = "Documents in scope:\n\n- doc1.pdf ...\n- doc2.pdf ..."
    result = build_result_summary("list_documents", result_str, 0)
    assert "2" in result
    assert "document" in result.lower()


def test_build_result_summary_list_documents_one():
    result_str = "Documents in scope:\n\n- doc1.pdf ..."
    result = build_result_summary("list_documents", result_str, 0)
    assert "1 document" in result


def test_build_result_summary_get_document_sections():
    # Markdown table: header + separator + 3 data rows
    result_str = "...\n| Section | PDF Pages | Doc Pages |\n|---|---|---|\n| S1 | 1 | 1 |\n| S2 | 2 | 2 |\n| S3 | 3 | 3 |"
    result = build_result_summary("get_document_sections", result_str, 0)
    assert "3" in result
    assert "section" in result.lower()


def test_build_result_summary_get_document_sections_one():
    result_str = "...\n| Section | PDF Pages | Doc Pages |\n|---|---|---|\n| S1 | 1 | 1 |"
    result = build_result_summary("get_document_sections", result_str, 0)
    assert "1 section" in result


def test_build_result_summary_list_entities():
    result_str = "Named entities:\n  • AES Hawaii (5×, pages: 10)\n  • Kahe Power (3×, pages: 20)"
    result = build_result_summary("list_entities", result_str, 0)
    assert "2" in result
    assert "entit" in result.lower()


def test_build_result_summary_list_entities_one():
    result_str = "Named entities:\n  • AES Hawaii (5×, pages: 10)"
    result = build_result_summary("list_entities", result_str, 0)
    assert "1 entity" in result


def test_build_result_summary_unknown_tool():
    result = build_result_summary("finish_research", "", 0)
    assert result == "Done"


# ── tool_list_documents ────────────────────────────────────────────────────────


def _make_mock_vector_store(records: list[DocumentRecord] | None = None) -> MagicMock:
    vs = MagicMock()
    vs.list_documents.return_value = records or []
    return vs


def test_tool_list_documents_returns_all_when_unscoped():
    docs = [_make_doc_record("doc-1"), _make_doc_record("doc-2", filename="epa.pdf")]
    vs = _make_mock_vector_store(docs)
    result = tool_list_documents(document_id=None, bundle_id=None, vector_store=vs)
    assert "doc-1" in result
    assert "epa.pdf" in result


def test_tool_list_documents_scoped_to_document_id():
    docs = [_make_doc_record("doc-1"), _make_doc_record("doc-2", filename="other.pdf")]
    vs = _make_mock_vector_store(docs)
    result = tool_list_documents(document_id="doc-1", bundle_id=None, vector_store=vs)
    assert "doc-1" in result
    assert "other.pdf" not in result


def test_tool_list_documents_scoped_to_bundle_id():
    doc_in = _make_doc_record("doc-1", bundle_id="bundle-x")
    doc_out = _make_doc_record("doc-2", filename="out.pdf")
    vs = _make_mock_vector_store([doc_in, doc_out])
    vs.get_bundle_document_ids.return_value = ["doc-1"]

    result = tool_list_documents(document_id=None, bundle_id="bundle-x", vector_store=vs)
    vs.get_bundle_document_ids.assert_called_once_with("bundle-x")
    assert "doc-1" in result
    assert "out.pdf" not in result


def test_tool_list_documents_scoped_to_document_ids_list():
    docs = [
        _make_doc_record("doc-1"),
        _make_doc_record("doc-2", filename="b.pdf"),
        _make_doc_record("doc-3", filename="c.pdf"),
    ]
    vs = _make_mock_vector_store(docs)
    result = tool_list_documents(
        document_id=None, bundle_id=None, vector_store=vs, document_ids=["doc-1", "doc-3"]
    )
    assert "doc-1" in result
    assert "c.pdf" in result
    assert "b.pdf" not in result


def test_tool_list_documents_empty_returns_notice():
    vs = _make_mock_vector_store([])
    result = tool_list_documents(document_id=None, bundle_id=None, vector_store=vs)
    assert "No documents" in result


def test_tool_list_documents_includes_bundle_info_when_present():
    doc = _make_doc_record("doc-1", bundle_id="bundle-xyz", bundle_role="master")
    vs = _make_mock_vector_store([doc])
    result = tool_list_documents(document_id=None, bundle_id=None, vector_store=vs)
    assert "bundle-xyz"[:8] in result or "Bundle" in result


# ── tool_get_document_sections ─────────────────────────────────────────────────


def _make_section(title: str, start: int, end: int) -> dict:
    return {
        "section_title": title,
        "start_page": start,
        "end_page": end,
        "start_doc_page": None,
        "end_doc_page": None,
    }


def test_tool_get_document_sections_returns_table():
    vs = MagicMock()
    vs.get_document_sections.return_value = [
        _make_section("Introduction", 1, 5),
        _make_section("Four-Factor Analysis", 6, 50),
    ]
    sections_retrieved: set[str] = set()
    result = tool_get_document_sections("doc-abc", vs, sections_retrieved)
    assert "Introduction" in result
    assert "Four-Factor Analysis" in result
    assert "doc-abc" in sections_retrieved


def test_tool_get_document_sections_table_has_header():
    vs = MagicMock()
    vs.get_document_sections.return_value = [_make_section("S1", 1, 2)]
    result = tool_get_document_sections("doc-abc", MagicMock(get_document_sections=vs.get_document_sections), set())
    assert "| Section |" in result
    assert "| PDF Pages |" in result


def test_tool_get_document_sections_duplicate_guard():
    """Calling get_document_sections twice for the same doc returns a reminder."""
    vs = MagicMock()
    vs.get_document_sections.return_value = [_make_section("S1", 1, 2)]
    already_retrieved = {"doc-abc"}
    result = tool_get_document_sections("doc-abc", vs, already_retrieved)
    assert "already retrieved" in result
    # Should NOT call the vector store again
    vs.get_document_sections.assert_not_called()


def test_tool_get_document_sections_no_sections():
    vs = MagicMock()
    vs.get_document_sections.return_value = []
    result = tool_get_document_sections("doc-abc", vs, set())
    assert "No sections found" in result


def test_tool_get_document_sections_truncates_at_25():
    """More than 25 sections should be capped and a notice appended."""
    vs = MagicMock()
    vs.get_document_sections.return_value = [
        _make_section(f"Section {i}", i, i + 1) for i in range(30)
    ]
    result = tool_get_document_sections("doc-abc", vs, set())
    assert "Section 0" in result
    assert "Section 24" in result
    assert "Section 25" not in result
    assert "Showing first 25" in result


def test_tool_get_document_sections_no_truncation_notice_under_cap():
    vs = MagicMock()
    vs.get_document_sections.return_value = [
        _make_section(f"Section {i}", i, i + 1) for i in range(10)
    ]
    result = tool_get_document_sections("doc-abc", vs, set())
    assert "Showing first" not in result


def test_tool_get_document_sections_single_page_range():
    """Section on a single page should show just the page number, not a range."""
    vs = MagicMock()
    vs.get_document_sections.return_value = [_make_section("Intro", 5, 5)]
    result = tool_get_document_sections("doc-abc", vs, set())
    # Should show "5" not "5–5"
    assert "5–5" not in result
    assert "| 5 |" in result or "| 5" in result


def test_tool_get_document_sections_with_doc_page_range():
    vs = MagicMock()
    section = {
        "section_title": "BART Analysis",
        "start_page": 10,
        "end_page": 20,
        "start_doc_page": "3",
        "end_doc_page": "13",
    }
    vs.get_document_sections.return_value = [section]
    result = tool_get_document_sections("doc-abc", vs, set())
    assert "3–13" in result


# ── tool_list_entities ─────────────────────────────────────────────────────────


def test_tool_list_entities_no_entries_returns_notice():
    vs = MagicMock()
    vs.list_entities.return_value = []
    result = tool_list_entities(entity_type=None, document_id=None, bundle_id=None, vector_store=vs)
    assert "No entities" in result


def test_tool_list_entities_no_entries_with_type_filter():
    vs = MagicMock()
    vs.list_entities.return_value = []
    result = tool_list_entities(entity_type="facilities", document_id=None, bundle_id=None, vector_store=vs)
    assert "facilities" in result
    assert "No entities" in result


def test_tool_list_entities_no_entries_with_doc_scope():
    vs = MagicMock()
    vs.list_entities.return_value = []
    result = tool_list_entities(entity_type=None, document_id="doc-abc", bundle_id=None, vector_store=vs)
    assert "doc-abc" in result


def test_tool_list_entities_returns_entity_names():
    vs = MagicMock()
    vs.list_entities.return_value = [
        _make_entity_entry("AES Hawaii", "facilities"),
        _make_entity_entry("Kahe Power", "facilities"),
    ]
    result = tool_list_entities(entity_type=None, document_id=None, bundle_id=None, vector_store=vs)
    assert "AES Hawaii" in result
    assert "Kahe Power" in result


def test_tool_list_entities_groups_by_type():
    vs = MagicMock()
    vs.list_entities.return_value = [
        _make_entity_entry("AES Hawaii", "facilities"),
        _make_entity_entry("PM2.5", "pollutants"),
    ]
    result = tool_list_entities(entity_type=None, document_id=None, bundle_id=None, vector_store=vs)
    assert "**facilities:**" in result
    assert "**pollutants:**" in result


def test_tool_list_entities_filtered_by_type_no_section_headers():
    """When filtering by a single type, section headers should not appear."""
    vs = MagicMock()
    vs.list_entities.return_value = [
        _make_entity_entry("AES Hawaii", "facilities"),
    ]
    result = tool_list_entities(entity_type="facilities", document_id=None, bundle_id=None, vector_store=vs)
    # Type-filtered: no "**facilities:**" header, but entity should appear
    assert "AES Hawaii" in result
    assert "**facilities:**" not in result


def test_tool_list_entities_passes_filters_to_vector_store():
    vs = MagicMock()
    vs.list_entities.return_value = []
    tool_list_entities(entity_type="pollutants", document_id="doc-1", bundle_id=None, vector_store=vs)
    vs.list_entities.assert_called_once_with(
        document_id="doc-1", bundle_id=None, entity_type="pollutants"
    )


def test_tool_list_entities_truncates_pages_at_five():
    """When an entity has more than 5 page refs, only 5 are shown with a '+N more' suffix."""
    vs = MagicMock()
    vs.list_entities.return_value = [
        _make_entity_entry("AES Hawaii", "facilities", pages=["1", "2", "3", "4", "5", "6", "7"])
    ]
    result = tool_list_entities(entity_type=None, document_id=None, bundle_id=None, vector_store=vs)
    assert "+2 more" in result


def test_tool_list_entities_no_truncation_when_five_or_fewer_pages():
    vs = MagicMock()
    vs.list_entities.return_value = [
        _make_entity_entry("AES Hawaii", "facilities", pages=["1", "2", "3"])
    ]
    result = tool_list_entities(entity_type=None, document_id=None, bundle_id=None, vector_store=vs)
    assert "more" not in result


def test_tool_list_entities_shows_mention_count():
    vs = MagicMock()
    vs.list_entities.return_value = [
        _make_entity_entry("AES Hawaii", "facilities", mention_count=12)
    ]
    result = tool_list_entities(entity_type=None, document_id=None, bundle_id=None, vector_store=vs)
    assert "12×" in result


# ── tool_query_documents ───────────────────────────────────────────────────────


def test_tool_query_documents_appends_sources():
    chunk = _make_chunk("chunk-1")
    retriever = MagicMock()
    retriever.retrieve.return_value = [chunk]
    all_sources: list = []
    queries_run: list = []

    result_text, count = tool_query_documents(
        query="BART analysis",
        n_results=5,
        document_id=None,
        bundle_id=None,
        retriever=retriever,
        all_sources=all_sources,
        queries_run=queries_run,
    )
    assert count == 1
    assert len(all_sources) == 1
    assert all_sources[0].chunk_id == "chunk-1"
    assert "chunk-1" not in result_text or "Excerpt 1" in result_text


def test_tool_query_documents_deduplicates_chunks():
    chunk = _make_chunk("chunk-1")
    retriever = MagicMock()
    retriever.retrieve.return_value = [chunk]
    all_sources = [chunk]  # Already in sources
    queries_run: list = []

    result_text, count = tool_query_documents(
        query="repeat query",
        n_results=5,
        document_id=None,
        bundle_id=None,
        retriever=retriever,
        all_sources=all_sources,
        queries_run=queries_run,
    )
    assert count == 0
    assert "No new excerpts" in result_text
    assert len(all_sources) == 1  # Not extended


def test_tool_query_documents_clamps_n_results():
    retriever = MagicMock()
    retriever.retrieve.return_value = []
    queries_run: list = []
    tool_query_documents(
        query="test",
        n_results=100,  # Should be clamped to 15
        document_id=None,
        bundle_id=None,
        retriever=retriever,
        all_sources=[],
        queries_run=queries_run,
    )
    call_kwargs = retriever.retrieve.call_args
    assert call_kwargs.kwargs.get("n_results", call_kwargs.args[1] if len(call_kwargs.args) > 1 else None) <= 15


def test_tool_query_documents_global_excerpt_numbering():
    """Excerpt numbers must be globally continuous across calls."""
    chunk1 = _make_chunk("chunk-1")
    chunk2 = _make_chunk("chunk-2", text="Second chunk.")
    retriever = MagicMock()
    all_sources: list = []
    queries_run: list = []

    retriever.retrieve.return_value = [chunk1]
    _, _ = tool_query_documents("q1", 5, None, None, retriever, all_sources, queries_run)

    retriever.retrieve.return_value = [chunk2]
    result_text, count = tool_query_documents("q2", 5, None, None, retriever, all_sources, queries_run)

    assert "Excerpt 2" in result_text
    assert count == 1


def test_tool_query_documents_records_query_in_queries_run():
    retriever = MagicMock()
    retriever.retrieve.return_value = []
    queries_run: list = []
    tool_query_documents("my query", 5, None, None, retriever, [], queries_run)
    assert "my query" in queries_run


def test_tool_query_documents_includes_query_log_in_result():
    chunk = _make_chunk("chunk-1")
    retriever = MagicMock()
    retriever.retrieve.return_value = []
    queries_run = ["previous query"]
    result_text, _ = tool_query_documents("new query", 5, None, None, retriever, [], queries_run)
    # Query log is appended to the result
    assert "previous query" in result_text or "SESSION QUERY LOG" in result_text
