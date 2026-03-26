"""
Tests for query/tools/implementations.py

Public functions are pure or use explicit dependency injection.
PGVectorStore is real (backed by the test database when DATABASE_TEST_URL is set).
External APIs (retriever/LLM) remain mocked.

Tests cover:
  - format_page_info: doc_page_numbers present, only pdf pages, no pages
  - format_query_log: empty, single query, multiple queries, query counter
  - build_result_summary: each tool name (query_documents, list_documents,
    get_document_sections, list_entities, get_page, get_surrounding_context, unknown)
  - tool_list_documents: unscoped, document_id scope, bundle_id scope,
    document_ids scope, empty result
  - tool_get_document_sections: normal with sections, already-retrieved guard,
    no sections found, section count truncation
  - tool_list_entities: no entries, entries grouped by type, filtered by type,
    scoped to document, page truncation at 5 refs
  - tool_get_page: found, not found, deduplication of multi-chunk pages
  - tool_get_surrounding_context: all three zones, excerpt out of range,
    no page metadata, no context found, same-page dedup, first/last page edge cases
"""

from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from shared.models.schemas import (
    ChunkType,
    DocumentEntityIndex,
    DocumentRecord,
    EntityIndexEntry,
    SourceChunk,
)
from query.tools.implementations import (
    build_result_summary,
    format_page_info,
    format_query_log,
    tool_calculate,
    tool_get_document_sections,
    tool_get_pages,
    tool_get_surrounding_context,
    tool_list_documents,
    tool_list_entities,
    tool_query_documents,
    tool_query_section,
)
from tests.conftest import make_embedded_chunk


# ── Local helpers ──────────────────────────────────────────────────────────────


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


def _make_document_chunk(
    chunk_id: str = "doc-abc_0010",
    document_id: str = "doc-abc",
    document_name: str = "Hawaii SIP",
    page_numbers: list[int] | None = None,
    text: str = "Sample text.",
    chunk_type: ChunkType = ChunkType.TEXT,
):
    """Build a DocumentChunk (vector store return type) for use in source lists."""
    from shared.models.schemas import ChunkMetadata, DocumentChunk
    return DocumentChunk(
        text=text,
        metadata=ChunkMetadata(
            document_id=document_id,
            document_name=document_name,
            chunk_id=chunk_id,
            page_numbers=page_numbers or [10],
            chunk_type=chunk_type,
        ),
    )


def _seed_entity_index(store, document_id: str, entities: list[EntityIndexEntry]) -> None:
    """Register a document and store an entity index for it."""
    store.register_document(document_id, f"{document_id}.pdf", "Test Doc",100, 10)
    index = DocumentEntityIndex(
        document_id=document_id,
        entities=entities,
        extracted_at=datetime.now(timezone.utc).isoformat(),
    )
    store.store_entity_index(index)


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


def test_build_result_summary_query_section_plural():
    result = build_result_summary("query_section", "", 3)
    assert "3 excerpts in section" in result


def test_build_result_summary_query_section_singular():
    result = build_result_summary("query_section", "", 1)
    assert "1 excerpt in section" in result
    assert "excerpts" not in result


def test_build_result_summary_query_section_zero():
    result = build_result_summary("query_section", "", 0)
    assert "0 excerpts in section" in result


def test_build_result_summary_calculate_with_equals():
    result = build_result_summary("calculate", "2 + 3 = 5", 0)
    assert result == "2 + 3 = 5"


def test_build_result_summary_calculate_without_equals():
    result = build_result_summary("calculate", "Error: division by zero", 0)
    assert result == "Calculated"


# ── tool_list_documents ────────────────────────────────────────────────────────


def test_tool_list_documents_returns_all_when_unscoped(store):
    store.register_document("doc-1", "hawaii.pdf", "Hawaii SIP",250, 400)
    store.register_document("doc-2", "epa.pdf", "EPA Rule",100, 200)
    result = tool_list_documents(document_id=None, bundle_id=None, vector_store=store)
    assert "doc-1" in result
    assert "epa.pdf" in result


def test_tool_list_documents_scoped_to_document_id(store):
    store.register_document("doc-1", "hawaii.pdf", "Hawaii SIP",250, 400)
    store.register_document("doc-2", "other.pdf", "Other Doc",50, 80)
    result = tool_list_documents(document_id="doc-1", bundle_id=None, vector_store=store)
    assert "doc-1" in result
    assert "other.pdf" not in result


def test_tool_list_documents_scoped_to_bundle_id(store):
    store.create_bundle("bundle-x", "Test Bundle", "regional_haze")
    store.register_document("doc-1", "hawaii.pdf", "Hawaii SIP",250, 400)
    store.register_document("doc-2", "out.pdf", "Other",50, 100)
    store.assign_document_to_bundle("doc-1", "bundle-x", "master", None, None)
    result = tool_list_documents(document_id=None, bundle_id="bundle-x", vector_store=store)
    assert "doc-1" in result
    assert "out.pdf" not in result


def test_tool_list_documents_scoped_to_document_ids_list(store):
    store.register_document("doc-1", "a.pdf", "Doc A",100, 100)
    store.register_document("doc-2", "b.pdf", "Doc B",100, 100)
    store.register_document("doc-3", "c.pdf", "Doc C",100, 100)
    result = tool_list_documents(
        document_id=None, bundle_id=None, vector_store=store, document_ids=["doc-1", "doc-3"]
    )
    assert "doc-1" in result
    assert "c.pdf" in result
    assert "b.pdf" not in result


def test_tool_list_documents_empty_returns_notice(store):
    result = tool_list_documents(document_id=None, bundle_id=None, vector_store=store)
    assert "No documents" in result


def test_tool_list_documents_includes_bundle_info_when_present(store):
    store.create_bundle("bundle-xyz", "Test Bundle", "regional_haze")
    store.register_document("doc-1", "hawaii.pdf", "Hawaii SIP",250, 400)
    store.assign_document_to_bundle("doc-1", "bundle-xyz", "master", None, None)
    result = tool_list_documents(document_id=None, bundle_id=None, vector_store=store)
    assert "hawaii.pdf" in result
    assert "bundle-x" in result  # first 8 chars of bundle-xyz


# ── tool_get_document_sections ─────────────────────────────────────────────────


def test_tool_get_document_sections_returns_table(store):
    store.register_document("doc-abc", "test.pdf", "Test",50, 2)
    store.add_chunks([
        make_embedded_chunk("doc-abc", "chunk-001", section_title="Introduction", page_numbers=[1], doc_page_numbers=["1"]),
        make_embedded_chunk("doc-abc", "chunk-002", section_title="Four-Factor Analysis", page_numbers=[6], doc_page_numbers=["2"]),
    ])
    sections_retrieved: set[str] = set()
    result = tool_get_document_sections("doc-abc", store, sections_retrieved)
    assert "Introduction" in result
    assert "Four-Factor Analysis" in result
    assert "doc-abc" in sections_retrieved


def test_tool_get_document_sections_table_has_header(store):
    store.register_document("doc-abc", "test.pdf", "Test",10, 1)
    store.add_chunks([
        make_embedded_chunk("doc-abc", "chunk-001", section_title="S1", page_numbers=[1]),
    ])
    result = tool_get_document_sections("doc-abc", store, set())
    assert "| Section |" in result
    assert "| PDF Pages |" in result


def test_tool_get_document_sections_duplicate_guard(store):
    """Calling get_document_sections twice for the same doc returns a reminder."""
    store.register_document("doc-abc", "test.pdf", "Test",10, 1)
    store.add_chunks([
        make_embedded_chunk("doc-abc", "chunk-001", section_title="S1", page_numbers=[1]),
    ])
    already_retrieved = {"doc-abc"}
    result = tool_get_document_sections("doc-abc", store, already_retrieved)
    assert "already retrieved" in result


def test_tool_get_document_sections_no_sections(store):
    # Register document but seed no chunks → get_document_sections returns empty
    store.register_document("doc-abc", "test.pdf", "Test",10, 0)
    result = tool_get_document_sections("doc-abc", store, set())
    assert "No sections found" in result


def test_tool_get_document_sections_truncates_at_25(store):
    """More than 25 sections should be capped and a notice appended."""
    store.register_document("doc-abc", "test.pdf", "Test",100, 30)
    # Seed 30 chunks each with a unique section title on a different page
    chunks = [
        make_embedded_chunk("doc-abc", f"chunk-{i:03d}", section_title=f"Section {i}", page_numbers=[i + 1])
        for i in range(30)
    ]
    store.add_chunks(chunks)
    result = tool_get_document_sections("doc-abc", store, set())
    assert "Section 0" in result
    assert "Section 24" in result
    assert "Section 25" not in result
    assert "Showing first 25" in result


def test_tool_get_document_sections_no_truncation_notice_under_cap(store):
    store.register_document("doc-abc", "test.pdf", "Test",50, 10)
    # Seed 10 chunks each with a DIFFERENT section_title (10 distinct sections)
    chunks = [
        make_embedded_chunk("doc-abc", f"chunk-{i:03d}", section_title=f"Section {i}", page_numbers=[i + 1])
        for i in range(10)
    ]
    store.add_chunks(chunks)
    result = tool_get_document_sections("doc-abc", store, set())
    assert "Showing first" not in result


def test_tool_get_document_sections_single_page_range(store):
    """Section on a single page should show just the page number, not a range."""
    store.register_document("doc-abc", "test.pdf", "Test",10, 1)
    store.add_chunks([
        make_embedded_chunk("doc-abc", "chunk-001", section_title="Intro", page_numbers=[5]),
    ])
    result = tool_get_document_sections("doc-abc", store, set())
    # Should show "5" not "5–5"
    assert "5–5" not in result
    assert "| 5 |" in result or "| 5" in result


def test_tool_get_document_sections_with_doc_page_range(store):
    """Section spanning pages 10–20 with doc_page_numbers should show doc page range."""
    store.register_document("doc-abc", "test.pdf", "Test",30, 2)
    # Two chunks with same section_title but different pages; the store reconstructs the range
    store.add_chunks([
        make_embedded_chunk("doc-abc", "chunk-001", section_title="BART Analysis", page_numbers=[10], doc_page_numbers=["3"]),
        make_embedded_chunk("doc-abc", "chunk-002", section_title="BART Analysis", page_numbers=[20], doc_page_numbers=["13"]),
    ])
    result = tool_get_document_sections("doc-abc", store, set())
    assert "3–13" in result


# ── tool_list_entities ─────────────────────────────────────────────────────────


def test_tool_list_entities_no_entries_returns_notice(store):
    # No entity index stored → list_entities returns empty
    result = tool_list_entities(entity_type=None, document_id=None, bundle_id=None, vector_store=store)
    assert "No entities" in result


def test_tool_list_entities_no_entries_with_type_filter(store):
    result = tool_list_entities(entity_type="facilities", document_id=None, bundle_id=None, vector_store=store)
    assert "facilities" in result
    assert "No entities" in result


def test_tool_list_entities_no_entries_with_doc_scope(store):
    result = tool_list_entities(entity_type=None, document_id="doc-abc", bundle_id=None, vector_store=store)
    assert "doc-abc" in result


def test_tool_list_entities_returns_entity_names(store):
    _seed_entity_index(store, "doc-abc", [
        _make_entity_entry("AES Hawaii", "facilities"),
        _make_entity_entry("Kahe Power", "facilities"),
    ])
    result = tool_list_entities(entity_type=None, document_id=None, bundle_id=None, vector_store=store)
    assert "AES Hawaii" in result
    assert "Kahe Power" in result


def test_tool_list_entities_groups_by_type(store):
    _seed_entity_index(store, "doc-abc", [
        _make_entity_entry("AES Hawaii", "facilities"),
        _make_entity_entry("PM2.5", "pollutants"),
    ])
    result = tool_list_entities(entity_type=None, document_id=None, bundle_id=None, vector_store=store)
    assert "**facilities:**" in result
    assert "**pollutants:**" in result


def test_tool_list_entities_filtered_by_type_no_section_headers(store):
    """When filtering by a single type, section headers should not appear."""
    _seed_entity_index(store, "doc-abc", [
        _make_entity_entry("AES Hawaii", "facilities"),
    ])
    result = tool_list_entities(entity_type="facilities", document_id=None, bundle_id=None, vector_store=store)
    # Type-filtered: no "**facilities:**" header, but entity should appear
    assert "AES Hawaii" in result
    assert "**facilities:**" not in result


def test_tool_list_entities_passes_filters_to_vector_store(store):
    """Seeding pollutant for doc-1 and filtering by type+doc returns correct result."""
    _seed_entity_index(store, "doc-1", [
        _make_entity_entry("SO2", "pollutants", 3, ["2"], document_id="doc-1"),
    ])
    _seed_entity_index(store, "doc-2", [
        _make_entity_entry("AES Hawaii", "facilities", 5, ["1"], document_id="doc-2"),
    ])
    result = tool_list_entities(entity_type="pollutants", document_id="doc-1", bundle_id=None, vector_store=store)
    assert "SO2" in result
    assert "AES Hawaii" not in result


def test_tool_list_entities_truncates_pages_at_five(store):
    """When an entity has more than 5 page refs, only 5 are shown with a '+N more' suffix."""
    _seed_entity_index(store, "doc-abc", [
        _make_entity_entry("AES Hawaii", "facilities", 7, ["1", "2", "3", "4", "5", "6", "7"]),
    ])
    result = tool_list_entities(entity_type=None, document_id=None, bundle_id=None, vector_store=store)
    assert "+2 more" in result


def test_tool_list_entities_no_truncation_when_five_or_fewer_pages(store):
    _seed_entity_index(store, "doc-abc", [
        _make_entity_entry("AES Hawaii", "facilities", 3, ["1", "2", "3"]),
    ])
    result = tool_list_entities(entity_type=None, document_id=None, bundle_id=None, vector_store=store)
    assert "more" not in result


def test_tool_list_entities_shows_mention_count(store):
    _seed_entity_index(store, "doc-abc", [
        _make_entity_entry("AES Hawaii", "facilities", 12),
    ])
    result = tool_list_entities(entity_type=None, document_id=None, bundle_id=None, vector_store=store)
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
    retriever = MagicMock()
    retriever.retrieve.return_value = []
    queries_run = ["previous query"]
    result_text, _ = tool_query_documents("new query", 5, None, None, retriever, [], queries_run)
    # Query log is appended to the result
    assert "previous query" in result_text or "SESSION QUERY LOG" in result_text


# ── build_result_summary — new tools ──────────────────────────────────────────


def test_build_result_summary_get_page():
    result = build_result_summary("get_pages", "some page text", 0)
    assert result == "Retrieved page text"


def test_build_result_summary_get_surrounding_context():
    result = build_result_summary("get_surrounding_context", "some context", 0)
    assert result == "Retrieved surrounding context"


# ── tool_get_page ──────────────────────────────────────────────────────────────


def test_tool_get_page_returns_text_when_found(store):
    store.register_document("doc-abc", "test.pdf", "Test",20, 1)
    store.add_chunks([
        make_embedded_chunk("doc-abc", "doc-abc_0010", text="Page 10 content.", page_numbers=[10], doc_page_numbers=["5"])
    ])
    result, _ = tool_get_pages(document_id="doc-abc", start_page=10, page_count=1, vector_store=store)
    assert "Page 10 content." in result


def test_tool_get_page_includes_page_number_in_header(store):
    """When only PDF lookup returns results, header says 'PDF Page N'."""
    store.register_document("doc-abc", "test.pdf", "Test",50, 1)
    store.add_chunks([
        make_embedded_chunk("doc-abc", "doc-abc_0042", page_numbers=[42])
    ])
    result, _ = tool_get_pages(document_id="doc-abc", start_page=42, page_count=1, vector_store=store)
    assert "PDF Page 42" in result


def test_tool_get_page_includes_document_name_in_header(store):
    store.register_document("doc-abc", "hawaii_sip.pdf", "Hawaii SIP",20, 1)
    store.add_chunks([
        make_embedded_chunk("doc-abc", "doc-abc_0010", document_name="Hawaii SIP", page_numbers=[10])
    ])
    result, _ = tool_get_pages(document_id="doc-abc", start_page=10, page_count=1, vector_store=store)
    assert "Hawaii SIP" in result


def test_tool_get_page_not_found_returns_notice(store):
    store.register_document("doc-abc", "test.pdf", "Test",20, 0)
    result, _ = tool_get_pages(document_id="doc-abc", start_page=999, page_count=1, vector_store=store)
    assert "No content found" in result
    assert "999" in result


def test_tool_get_page_deduplicates_chunks_with_same_id(store):
    """chunk_id is a PK in the DB — only one copy can exist; dedup is a no-op."""
    store.register_document("doc-abc", "test.pdf", "Test",20, 1)
    store.add_chunks([
        make_embedded_chunk("doc-abc", "doc-abc_0010", text="Deduplicated text.", page_numbers=[10])
    ])
    result, _ = tool_get_pages(document_id="doc-abc", start_page=10, page_count=1, vector_store=store)
    assert result.count("Deduplicated text.") == 1


def test_tool_get_page_concatenates_multiple_chunks(store):
    store.register_document("doc-abc", "test.pdf", "Test",20, 2)
    store.add_chunks([
        make_embedded_chunk("doc-abc", "doc-abc_0010", text="First chunk.", page_numbers=[10]),
        make_embedded_chunk("doc-abc", "doc-abc_0011", text="Second chunk.", page_numbers=[10]),
    ])
    result, _ = tool_get_pages(document_id="doc-abc", start_page=10, page_count=1, vector_store=store)
    assert "First chunk." in result
    assert "Second chunk." in result


def test_tool_get_page_same_page_shows_single_block(store):
    """When PDF and doc lookups return identical chunks, only one block is shown."""
    store.register_document("doc-abc", "test.pdf", "Test",20, 1)
    # Seed chunk with both page_numbers=[10] and doc_page_numbers=["10"]
    # get_chunks_by_page(10) and get_chunks_by_doc_page("10") both find this chunk
    store.add_chunks([
        make_embedded_chunk("doc-abc", "doc-abc_0010", text="Same content.", page_numbers=[10], doc_page_numbers=["10"])
    ])
    result, _ = tool_get_pages(document_id="doc-abc", start_page=10, page_count=1, vector_store=store)
    assert result.count("Same content.") == 1
    assert "---" not in result  # no separator between blocks
    assert "Page 10" in result


def test_tool_get_page_different_pages_shows_two_blocks(store):
    """When PDF and doc pages differ, both blocks are returned with distinct headers."""
    store.register_document("doc-abc", "test.pdf", "Test",50, 2)
    # pdf_chunk: PDF page 43, doc page "50" (won't match get_chunks_by_doc_page("43"))
    store.add_chunks([
        make_embedded_chunk("doc-abc", "pdf-chunk", text="PDF page content.", page_numbers=[43], doc_page_numbers=["50"]),
        make_embedded_chunk("doc-abc", "doc-chunk", text="Document page content.", page_numbers=[47], doc_page_numbers=["43"]),
    ])
    result, _ = tool_get_pages(document_id="doc-abc", start_page=43, page_count=1, vector_store=store)
    assert "PDF page content." in result
    assert "Document page content." in result
    assert "PDF Page 43" in result
    assert "Document Page 43" in result
    assert "---" in result  # separator between blocks


def test_tool_get_page_only_doc_page_match(store):
    """When only doc page lookup returns results, that block is shown."""
    store.register_document("doc-abc", "test.pdf", "Test",50, 1)
    # doc_page_numbers=["43"] but PDF page is 47 → get_chunks_by_page(43) misses,
    # get_chunks_by_doc_page("43") finds it
    store.add_chunks([
        make_embedded_chunk("doc-abc", "doc-chunk", text="Doc page content.", page_numbers=[47], doc_page_numbers=["43"]),
    ])
    result, _ = tool_get_pages(document_id="doc-abc", start_page=43, page_count=1, vector_store=store)
    assert "Doc page content." in result
    assert "Document Page 43" in result
    assert "[PDF Page 43" not in result  # no separate PDF-only block


# ── tool_get_page → SourceChunk return ────────────────────────────────────────


def test_tool_get_page_returns_source_chunks(store):
    """get_page should return SourceChunk objects for all unique chunks found."""
    store.register_document("doc-abc", "test.pdf", "Test",20, 2)
    store.add_chunks([
        make_embedded_chunk("doc-abc", "doc-abc_0010", text="Chunk 1.", page_numbers=[10]),
        make_embedded_chunk("doc-abc", "doc-abc_0011", text="Chunk 2.", page_numbers=[10]),
    ])
    _, source_chunks = tool_get_pages(document_id="doc-abc", start_page=10, page_count=1, vector_store=store)
    chunk_ids = {c.chunk_id for c in source_chunks}
    assert "doc-abc_0010" in chunk_ids
    assert "doc-abc_0011" in chunk_ids


def test_tool_get_page_returns_empty_chunks_when_not_found(store):
    store.register_document("doc-abc", "test.pdf", "Test",20, 0)
    _, source_chunks = tool_get_pages(document_id="doc-abc", start_page=999, page_count=1, vector_store=store)
    assert source_chunks == []


def test_tool_get_page_deduplicates_source_chunks_across_lookups(store):
    """When PDF and doc lookups return the same chunk, it appears once in source_chunks."""
    store.register_document("doc-abc", "test.pdf", "Test",20, 1)
    store.add_chunks([
        make_embedded_chunk("doc-abc", "doc-abc_0010", text="Same.", page_numbers=[10], doc_page_numbers=["10"])
    ])
    _, source_chunks = tool_get_pages(document_id="doc-abc", start_page=10, page_count=1, vector_store=store)
    assert len(source_chunks) == 1


# ── tool_get_surrounding_context ───────────────────────────────────────────────


def test_tool_get_surrounding_context_invalid_excerpt_number(store):
    result, _ = tool_get_surrounding_context(
        excerpt_number=5, all_sources=[], vector_store=store
    )
    assert "does not exist" in result
    assert "5" in result


def test_tool_get_surrounding_context_zero_excerpt_number(store):
    result, _ = tool_get_surrounding_context(
        excerpt_number=0, all_sources=[_make_chunk()], vector_store=store
    )
    assert "does not exist" in result


def test_tool_get_surrounding_context_no_page_metadata(store):
    source = SourceChunk(
        chunk_id="doc-abc_0010",
        document_id="doc-abc",
        document_name="Hawaii SIP",
        page_numbers=[],
        doc_page_numbers=None,
        section_title=None,
        text="Source text.",
        chunk_type=ChunkType.TEXT,
    )
    result, _ = tool_get_surrounding_context(
        excerpt_number=1, all_sources=[source], vector_store=store
    )
    assert "no page number metadata" in result


def test_tool_get_surrounding_context_returns_all_three_zones(store):
    """Preceding page, same-page neighbours, and following page all appear."""
    store.register_document("doc-abc", "test.pdf", "Test",10, 5)
    store.add_chunks([
        make_embedded_chunk("doc-abc", "doc-abc_0008", text="Prev page text.", page_numbers=[4]),
        make_embedded_chunk("doc-abc", "doc-abc_0010", text="Source text.", page_numbers=[5]),
        make_embedded_chunk("doc-abc", "doc-abc_0011", text="Same page text.", page_numbers=[5]),
        make_embedded_chunk("doc-abc", "doc-abc_0012", text="Next page text.", page_numbers=[6]),
    ])
    source = _make_chunk(chunk_id="doc-abc_0010", page_numbers=[5])
    result, _ = tool_get_surrounding_context(
        excerpt_number=1, all_sources=[source], vector_store=store
    )
    assert "Prev page text." in result
    assert "Same page text." in result
    assert "Next page text." in result
    # Source chunk itself should not appear in same-page zone
    assert result.count("Source text.") == 0


def test_tool_get_surrounding_context_excludes_source_chunk_from_same_page(store):
    store.register_document("doc-abc", "test.pdf", "Test",10, 1)
    store.add_chunks([
        make_embedded_chunk("doc-abc", "doc-abc_0010", text="Source text.", page_numbers=[5]),
    ])
    source = _make_chunk(chunk_id="doc-abc_0010", page_numbers=[5], text="Source text.")
    result, _ = tool_get_surrounding_context(
        excerpt_number=1, all_sources=[source], vector_store=store
    )
    # Only the source chunk is on page 5, so same-page zone is empty
    assert "Source text." not in result


def test_tool_get_surrounding_context_no_preceding_on_first_page(store):
    """When excerpt is on page 1, there is no preceding page to fetch."""
    store.register_document("doc-abc", "test.pdf", "Test",5, 1)
    store.add_chunks([
        make_embedded_chunk("doc-abc", "doc-abc_0001", text="First page.", page_numbers=[1]),
    ])
    source = _make_chunk(chunk_id="doc-abc_0001", page_numbers=[1])
    result, _ = tool_get_surrounding_context(
        excerpt_number=1, all_sources=[source], vector_store=store
    )
    # Should not crash and should not try to fetch page 0
    assert isinstance(result, str)


def test_tool_get_surrounding_context_no_context_returns_notice(store):
    store.register_document("doc-abc", "test.pdf", "Test",10, 1)
    # Only seed the source chunk itself; no adjacent pages
    store.add_chunks([
        make_embedded_chunk("doc-abc", "doc-abc_0010", text="Source.", page_numbers=[5]),
    ])
    source = _make_chunk(chunk_id="doc-abc_0010", page_numbers=[5])
    result, _ = tool_get_surrounding_context(
        excerpt_number=1, all_sources=[source], vector_store=store
    )
    assert "No surrounding context found" in result


def test_tool_get_surrounding_context_header_includes_excerpt_number_and_doc(store):
    store.register_document("doc-abc", "test.pdf", "Hawaii SIP",10, 2)
    store.add_chunks([
        make_embedded_chunk("doc-abc", "doc-abc_0009", text="Adj text.", page_numbers=[4]),
        make_embedded_chunk("doc-abc", "doc-abc_0010", text="Source.", page_numbers=[5]),
    ])
    source = _make_chunk(chunk_id="doc-abc_0010", page_numbers=[5], document_name="Hawaii SIP")
    result, _ = tool_get_surrounding_context(
        excerpt_number=1, all_sources=[source], vector_store=store
    )
    assert "Excerpt 1" in result
    assert "Hawaii SIP" in result


def test_tool_get_surrounding_context_deduplicates_same_page_chunks(store):
    """A chunk that spans the same page as the source shouldn't appear twice."""
    store.register_document("doc-abc", "test.pdf", "Test",10, 2)
    store.add_chunks([
        make_embedded_chunk("doc-abc", "doc-abc_0010", text="Source.", page_numbers=[5]),
        make_embedded_chunk("doc-abc", "doc-abc_0011", text="Shared chunk.", page_numbers=[5, 6]),
    ])
    source = _make_chunk(chunk_id="doc-abc_0010", page_numbers=[5, 6])
    result, _ = tool_get_surrounding_context(
        excerpt_number=1, all_sources=[source], vector_store=store
    )
    assert result.count("Shared chunk.") == 1


# ── tool_get_surrounding_context → SourceChunk return ─────────────────────────


def test_tool_get_surrounding_context_returns_source_chunks(store):
    """get_surrounding_context returns SourceChunks for surrounding chunks (not the source itself)."""
    store.register_document("doc-abc", "test.pdf", "Test",10, 3)
    store.add_chunks([
        make_embedded_chunk("doc-abc", "doc-abc_0008", text="Prev.", page_numbers=[4]),
        make_embedded_chunk("doc-abc", "doc-abc_0010", text="Source.", page_numbers=[5]),
        make_embedded_chunk("doc-abc", "doc-abc_0012", text="Next.", page_numbers=[6]),
    ])
    source = _make_chunk(chunk_id="doc-abc_0010", page_numbers=[5])
    _, source_chunks = tool_get_surrounding_context(
        excerpt_number=1, all_sources=[source], vector_store=store
    )
    chunk_ids = [c.chunk_id for c in source_chunks]
    assert "doc-abc_0008" in chunk_ids
    assert "doc-abc_0012" in chunk_ids
    # Source chunk itself should NOT be in the returned chunks
    assert "doc-abc_0010" not in chunk_ids


def test_tool_get_surrounding_context_returns_empty_on_error(store):
    """Error cases (invalid excerpt, no pages) return empty chunk list."""
    _, chunks = tool_get_surrounding_context(excerpt_number=99, all_sources=[], vector_store=store)
    assert chunks == []


# ── tool_calculate ────────────────────────────────────────────────────────────


class TestToolCalculate:
    def test_basic_addition(self):
        result = tool_calculate("2 + 3")
        assert "= 5" in result

    def test_subtraction(self):
        result = tool_calculate("45.2 - 32.1")
        assert "= 13.1" in result

    def test_percentage(self):
        result = tool_calculate("(150 - 120) / 150 * 100")
        assert "= 20" in result

    def test_round_function(self):
        result = tool_calculate("round(45.2 / 3, 2)")
        assert "= 15.07" in result

    def test_max_function(self):
        result = tool_calculate("max(12.5, 15.3, 8.7)")
        assert "= 15.3" in result

    def test_min_function(self):
        result = tool_calculate("min(12.5, 15.3, 8.7)")
        assert "= 8.7" in result

    def test_abs_function(self):
        result = tool_calculate("abs(-42)")
        assert "= 42" in result

    def test_division_by_zero(self):
        result = tool_calculate("1 / 0")
        assert "Error" in result
        assert "division by zero" in result

    def test_invalid_expression(self):
        result = tool_calculate("import os")
        assert "Error" in result

    def test_rejects_function_calls(self):
        """Only whitelisted functions should work."""
        result = tool_calculate("eval('1+1')")
        assert "Error" in result

    def test_integer_result_no_decimal(self):
        """Clean integer results should not show .0"""
        result = tool_calculate("10 + 5")
        assert "= 15" in result
        assert ".0" not in result

    def test_nested_parentheses(self):
        result = tool_calculate("((10 + 5) * 2) / 3")
        assert "= 10" in result


# ── tool_query_section ────────────────────────────────────────────────────────


class TestToolQuerySection:
    def test_filters_to_page_range(self):
        """Only chunks within the specified page range should be returned."""
        mock_retriever = MagicMock()
        # Return chunks from various pages
        mock_retriever.retrieve.return_value = [
            _make_chunk(chunk_id="c1", page_numbers=[5], text="Page 5 content"),
            _make_chunk(chunk_id="c2", page_numbers=[10], text="Page 10 content"),
            _make_chunk(chunk_id="c3", page_numbers=[15], text="Page 15 content"),
            _make_chunk(chunk_id="c4", page_numbers=[20], text="Page 20 content"),
        ]

        all_sources: list[SourceChunk] = []
        queries_run: list[str] = []

        result_str, count = tool_query_section(
            query="test query",
            document_id="doc-abc",
            start_page=8,
            end_page=18,
            n_results=10,
            retriever=mock_retriever,
            all_sources=all_sources,
            queries_run=queries_run,
        )

        # Only chunks on pages 10 and 15 should pass the filter
        assert count == 2
        assert "Page 10 content" in result_str
        assert "Page 15 content" in result_str
        assert "Page 5 content" not in result_str
        assert "Page 20 content" not in result_str

    def test_deduplicates_against_existing_sources(self):
        """Chunks already in all_sources should not be counted as new."""
        mock_retriever = MagicMock()
        mock_retriever.retrieve.return_value = [
            _make_chunk(chunk_id="existing", page_numbers=[10], text="Already seen"),
            _make_chunk(chunk_id="new-one", page_numbers=[12], text="Fresh content"),
        ]

        all_sources = [_make_chunk(chunk_id="existing", page_numbers=[10])]
        queries_run: list[str] = []

        result_str, count = tool_query_section(
            query="test",
            document_id="doc-abc",
            start_page=8,
            end_page=18,
            n_results=10,
            retriever=mock_retriever,
            all_sources=all_sources,
            queries_run=queries_run,
        )

        assert count == 1
        assert "Fresh content" in result_str

    def test_no_results_in_range(self):
        """When no chunks fall in the page range, return a notice."""
        mock_retriever = MagicMock()
        mock_retriever.retrieve.return_value = [
            _make_chunk(chunk_id="c1", page_numbers=[50], text="Far away"),
        ]

        all_sources: list[SourceChunk] = []
        queries_run: list[str] = []

        result_str, count = tool_query_section(
            query="test",
            document_id="doc-abc",
            start_page=1,
            end_page=10,
            n_results=5,
            retriever=mock_retriever,
            all_sources=all_sources,
            queries_run=queries_run,
        )

        assert count == 0
        assert "No new excerpts found" in result_str

    def test_logs_section_query(self):
        """The query log should include the section page range."""
        mock_retriever = MagicMock()
        mock_retriever.retrieve.return_value = []

        queries_run: list[str] = []

        tool_query_section(
            query="volcanic emissions",
            document_id="doc-abc",
            start_page=45,
            end_page=52,
            n_results=5,
            retriever=mock_retriever,
            all_sources=[],
            queries_run=queries_run,
        )

        assert len(queries_run) == 1
        assert "[section p.45–52]" in queries_run[0]
        assert "volcanic emissions" in queries_run[0]

    def test_multi_page_chunk_partial_overlap(self):
        """A chunk spanning pages 7–10 should be included if range starts at 8."""
        mock_retriever = MagicMock()
        mock_retriever.retrieve.return_value = [
            _make_chunk(chunk_id="overlap", page_numbers=[7, 8, 9, 10], text="Spans boundary"),
            _make_chunk(chunk_id="outside", page_numbers=[3, 4], text="Before range"),
        ]

        all_sources: list[SourceChunk] = []
        result_str, count = tool_query_section(
            query="test",
            document_id="doc-abc",
            start_page=8,
            end_page=18,
            n_results=10,
            retriever=mock_retriever,
            all_sources=all_sources,
            queries_run=[],
        )

        assert count == 1
        assert "Spans boundary" in result_str
        assert "Before range" not in result_str

    def test_respects_n_results_cap(self):
        """Should return at most n_results chunks even if more match."""
        mock_retriever = MagicMock()
        mock_retriever.retrieve.return_value = [
            _make_chunk(chunk_id=f"c{i}", page_numbers=[10 + i], text=f"Chunk {i}")
            for i in range(10)
        ]

        all_sources: list[SourceChunk] = []
        result_str, count = tool_query_section(
            query="test",
            document_id="doc-abc",
            start_page=10,
            end_page=25,
            n_results=3,
            retriever=mock_retriever,
            all_sources=all_sources,
            queries_run=[],
        )

        assert count == 3
        assert len(all_sources) == 3

    def test_globally_continuous_numbering(self):
        """Excerpt numbers should continue from prior query_documents calls."""
        mock_retriever = MagicMock()
        mock_retriever.retrieve.return_value = [
            _make_chunk(chunk_id="sec-1", page_numbers=[10], text="Section content"),
        ]

        # Simulate 5 existing sources from prior tool calls
        all_sources = [_make_chunk(chunk_id=f"prior-{i}", page_numbers=[i]) for i in range(5)]

        result_str, count = tool_query_section(
            query="test",
            document_id="doc-abc",
            start_page=8,
            end_page=18,
            n_results=10,
            retriever=mock_retriever,
            all_sources=all_sources,
            queries_run=[],
        )

        assert count == 1
        assert "[Excerpt 6" in result_str
        assert len(all_sources) == 6

    def test_clamps_n_results(self):
        """n_results should be clamped to 1–15."""
        mock_retriever = MagicMock()
        mock_retriever.retrieve.return_value = []

        tool_query_section(
            query="test",
            document_id="doc-abc",
            start_page=1,
            end_page=10,
            n_results=50,
            retriever=mock_retriever,
            all_sources=[],
            queries_run=[],
        )

        # The retriever should have been called with n_results * 3 (fetch_multiplier)
        # but clamped at 15 * 3 = 45
        call_args = mock_retriever.retrieve.call_args
        assert call_args.kwargs["n_results"] == 45

    def test_retriever_called_with_document_scope(self):
        """Should pass document_id to retriever for scoping."""
        mock_retriever = MagicMock()
        mock_retriever.retrieve.return_value = []

        tool_query_section(
            query="test query",
            document_id="specific-doc-123",
            start_page=1,
            end_page=10,
            n_results=5,
            retriever=mock_retriever,
            all_sources=[],
            queries_run=[],
        )

        call_args = mock_retriever.retrieve.call_args
        assert call_args.kwargs["document_id"] == "specific-doc-123"

    def test_single_page_section(self):
        """A section spanning a single page should still work."""
        mock_retriever = MagicMock()
        mock_retriever.retrieve.return_value = [
            _make_chunk(chunk_id="c1", page_numbers=[42], text="Single page section"),
            _make_chunk(chunk_id="c2", page_numbers=[43], text="Next page"),
        ]

        all_sources: list[SourceChunk] = []
        result_str, count = tool_query_section(
            query="test",
            document_id="doc-abc",
            start_page=42,
            end_page=42,
            n_results=10,
            retriever=mock_retriever,
            all_sources=all_sources,
            queries_run=[],
        )

        assert count == 1
        assert "Single page section" in result_str
        assert "Next page" not in result_str
