"""
Tests for app/eval/evaluator.py

All tests are unit tests — retriever and agent service are mocked.
No vector store, BM25 index, or LLM calls are made.

Tests cover:
  - load_test_cases(): empty file, non-existent file, populated file, extra fields
  - _is_relevant(): match by chunk_id, match by page, no match, non-numeric pages
  - compute_retrieval_metrics(): hit/miss, MRR, precision@k, no-check case
  - compute_answer_metrics(): all present, partial, missing, insufficient-context detection
  - EvalResult.passed: various pass/fail combinations
  - EvalRunner.run_retrieval(): happy path, retrieval error
  - EvalRunner.run_full(): no service raises, happy path, LLM error
  - EvalRunner.run_all(): empty list, retrieval mode, full mode
  - print_report(): smoke test (no assertions on exact text, just no crash)
"""

import textwrap
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml

from query.eval.evaluator import (
    AnswerMetrics,
    EvalResult,
    EvalRunner,
    RetrievalMetrics,
    TestCase,
    _is_relevant,
    compute_answer_metrics,
    compute_retrieval_metrics,
    load_test_cases,
    print_report,
)
from shared.models.schemas import ChunkType, SourceChunk


# ── Helpers ───────────────────────────────────────────────────────────────────


def _make_source(
    chunk_id: str = "doc_0001",
    doc_page_numbers: list[str] | None = None,
) -> SourceChunk:
    return SourceChunk(
        chunk_id=chunk_id,
        document_id="doc-abc",
        document_name="Hawaii SIP",
        page_numbers=[10],
        doc_page_numbers=doc_page_numbers or ["5"],
        section_title="Chapter 2",
        text="Sample text.",
        chunk_type=ChunkType.TEXT,
    )


def _make_test_case(
    id: str = "tc001",
    query: str = "What is BART?",
    expected_chunk_ids: list[str] | None = None,
    expected_pages: list[int] | None = None,
    expected_answer_contains: list[str] | None = None,
    expect_answer: bool = True,
) -> TestCase:
    return TestCase(
        id=id,
        description="Test case",
        query=query,
        expected_chunk_ids=expected_chunk_ids or [],
        expected_pages=expected_pages or [],
        expected_answer_contains=expected_answer_contains or [],
        expect_answer=expect_answer,
    )


def _make_retriever(sources: list[SourceChunk]) -> MagicMock:
    mock = MagicMock()
    mock.retrieve.return_value = sources
    return mock


# ── load_test_cases ───────────────────────────────────────────────────────────


def test_load_test_cases_missing_file(tmp_path: Path) -> None:
    result = load_test_cases(tmp_path / "nonexistent.yaml")
    assert result == []


def test_load_test_cases_empty_yaml(tmp_path: Path) -> None:
    f = tmp_path / "cases.yaml"
    f.write_text("test_cases: []\n")
    assert load_test_cases(f) == []


def test_load_test_cases_null_yaml(tmp_path: Path) -> None:
    f = tmp_path / "cases.yaml"
    f.write_text("")  # yaml.safe_load returns None for empty file
    assert load_test_cases(f) == []


def test_load_test_cases_populated(tmp_path: Path) -> None:
    content = textwrap.dedent("""\
        test_cases:
          - id: "tc001"
            description: "BART test"
            query: "What is BART?"
            expected_pages: [10, 11]
            expected_answer_contains: ["BART", "SO2"]
    """)
    f = tmp_path / "cases.yaml"
    f.write_text(content)

    cases = load_test_cases(f)

    assert len(cases) == 1
    tc = cases[0]
    assert tc.id == "tc001"
    assert tc.query == "What is BART?"
    assert tc.expected_pages == [10, 11]
    assert tc.expected_answer_contains == ["BART", "SO2"]
    # Defaults
    assert tc.document_id is None
    assert tc.n_results == 10
    assert tc.expect_answer is True


def test_load_test_cases_extra_fields_ignored(tmp_path: Path) -> None:
    """Unknown YAML keys should be silently dropped, not raise TypeError."""
    content = textwrap.dedent("""\
        test_cases:
          - id: "tc001"
            description: "Test"
            query: "query text"
            unknown_future_field: "ignored"
    """)
    f = tmp_path / "cases.yaml"
    f.write_text(content)
    cases = load_test_cases(f)
    assert len(cases) == 1
    assert cases[0].id == "tc001"


def test_load_test_cases_multiple(tmp_path: Path) -> None:
    content = textwrap.dedent("""\
        test_cases:
          - id: "tc001"
            description: "First"
            query: "Q1"
          - id: "tc002"
            description: "Second"
            query: "Q2"
    """)
    f = tmp_path / "cases.yaml"
    f.write_text(content)
    cases = load_test_cases(f)
    assert len(cases) == 2
    assert cases[0].id == "tc001"
    assert cases[1].id == "tc002"


# ── _is_relevant ──────────────────────────────────────────────────────────────


def test_is_relevant_by_chunk_id() -> None:
    source = _make_source(chunk_id="doc_0042")
    tc = _make_test_case(expected_chunk_ids=["doc_0042"])
    assert _is_relevant(source, tc) is True


def test_is_relevant_chunk_id_not_in_expected() -> None:
    source = _make_source(chunk_id="doc_0099")
    tc = _make_test_case(expected_chunk_ids=["doc_0042"])
    assert _is_relevant(source, tc) is False


def test_is_relevant_by_page_number() -> None:
    source = _make_source(doc_page_numbers=["15", "16"])
    tc = _make_test_case(expected_pages=[16])
    assert _is_relevant(source, tc) is True


def test_is_relevant_page_no_overlap() -> None:
    source = _make_source(doc_page_numbers=["5"])
    tc = _make_test_case(expected_pages=[10, 11])
    assert _is_relevant(source, tc) is False


def test_is_relevant_no_expectations() -> None:
    """A chunk is not relevant when there are no expectations — it's just not checked."""
    source = _make_source()
    tc = _make_test_case()
    assert _is_relevant(source, tc) is False


def test_is_relevant_non_numeric_page_skipped() -> None:
    """Non-numeric doc_page_numbers (e.g. 'iv', 'A-1') are skipped without crashing."""
    source = _make_source(doc_page_numbers=["iv", "v"])
    tc = _make_test_case(expected_pages=[4, 5])
    assert _is_relevant(source, tc) is False


def test_is_relevant_none_doc_page_numbers() -> None:
    source = SourceChunk(
        chunk_id="x",
        document_id="d",
        document_name="Doc",
        page_numbers=[1],
        doc_page_numbers=None,
        section_title=None,
        text="text",
        chunk_type=ChunkType.TEXT,
    )
    tc = _make_test_case(expected_pages=[1])
    assert _is_relevant(source, tc) is False


# ── compute_retrieval_metrics ─────────────────────────────────────────────────


def test_retrieval_metrics_no_check() -> None:
    sources = [_make_source("doc_0001"), _make_source("doc_0002")]
    tc = _make_test_case()  # no expectations
    m = compute_retrieval_metrics(sources, tc)
    assert m.has_check is False
    assert m.hit is False
    assert m.mrr == 0.0
    assert m.matched_at_ranks == []


def test_retrieval_metrics_hit_at_rank_1() -> None:
    sources = [_make_source("doc_0001"), _make_source("doc_0002")]
    tc = _make_test_case(expected_chunk_ids=["doc_0001"])
    m = compute_retrieval_metrics(sources, tc)
    assert m.has_check is True
    assert m.hit is True
    assert m.mrr == pytest.approx(1.0)
    assert m.matched_at_ranks == [1]
    assert m.precision_at_k == pytest.approx(0.5)


def test_retrieval_metrics_hit_at_rank_3() -> None:
    sources = [_make_source("a"), _make_source("b"), _make_source("c")]
    tc = _make_test_case(expected_chunk_ids=["c"])
    m = compute_retrieval_metrics(sources, tc)
    assert m.hit is True
    assert m.mrr == pytest.approx(1 / 3)
    assert m.matched_at_ranks == [3]


def test_retrieval_metrics_miss() -> None:
    sources = [_make_source("a"), _make_source("b")]
    tc = _make_test_case(expected_chunk_ids=["z"])
    m = compute_retrieval_metrics(sources, tc)
    assert m.has_check is True
    assert m.hit is False
    assert m.mrr == 0.0
    assert m.precision_at_k == 0.0


def test_retrieval_metrics_multiple_relevant() -> None:
    sources = [_make_source("a"), _make_source("b"), _make_source("c")]
    tc = _make_test_case(expected_chunk_ids=["a", "c"])
    m = compute_retrieval_metrics(sources, tc)
    assert m.hit is True
    assert m.mrr == pytest.approx(1.0)  # first match is rank 1
    assert m.matched_at_ranks == [1, 3]
    assert m.precision_at_k == pytest.approx(2 / 3)


def test_retrieval_metrics_empty_sources() -> None:
    tc = _make_test_case(expected_chunk_ids=["a"])
    m = compute_retrieval_metrics([], tc)
    assert m.hit is False
    assert m.precision_at_k == 0.0


def test_retrieval_metrics_hit_by_page() -> None:
    sources = [_make_source(doc_page_numbers=["42"])]
    tc = _make_test_case(expected_pages=[42])
    m = compute_retrieval_metrics(sources, tc)
    assert m.hit is True
    assert m.mrr == pytest.approx(1.0)


# ── compute_answer_metrics ────────────────────────────────────────────────────


def test_answer_metrics_all_present() -> None:
    tc = _make_test_case(expected_answer_contains=["BART", "AES Hawaii"])
    m = compute_answer_metrics("The BART determination for AES Hawaii is confirmed.", tc)
    assert m.contains_all is True
    assert m.missing_terms == []
    assert m.answer_given is True


def test_answer_metrics_case_insensitive() -> None:
    tc = _make_test_case(expected_answer_contains=["bart"])
    m = compute_answer_metrics("The BART determination applies.", tc)
    assert m.contains_all is True


def test_answer_metrics_missing_term() -> None:
    tc = _make_test_case(expected_answer_contains=["BART", "SO2"])
    m = compute_answer_metrics("The BART determination applies.", tc)
    assert m.contains_all is False
    assert "SO2" in m.missing_terms
    assert "BART" not in m.missing_terms


def test_answer_metrics_all_missing() -> None:
    tc = _make_test_case(expected_answer_contains=["BART", "SO2"])
    m = compute_answer_metrics("No relevant information found.", tc)
    assert m.contains_all is False
    assert set(m.missing_terms) == {"BART", "SO2"}


def test_answer_metrics_insufficient_context_detected() -> None:
    tc = _make_test_case()
    m = compute_answer_metrics(
        "I don't have enough information in the provided excerpts to answer.", tc
    )
    assert m.answer_given is False


def test_answer_metrics_insufficient_variant() -> None:
    tc = _make_test_case()
    m = compute_answer_metrics(
        "The document excerpts provided are insufficient to determine this.", tc
    )
    assert m.answer_given is False


def test_answer_metrics_no_expected_terms() -> None:
    """With no expected terms, contains_all is vacuously True."""
    tc = _make_test_case(expected_answer_contains=[])
    m = compute_answer_metrics("Any answer here.", tc)
    assert m.contains_all is True
    assert m.missing_terms == []


# ── EvalResult.passed ─────────────────────────────────────────────────────────


def test_eval_result_passed_no_checks() -> None:
    tc = _make_test_case()
    r = EvalResult(
        test_case=tc,
        retrieval=RetrievalMetrics(has_check=False, hit=False, mrr=0.0, precision_at_k=0.0, matched_at_ranks=[]),
    )
    assert r.passed is True


def test_eval_result_passed_retrieval_hit() -> None:
    tc = _make_test_case(expected_chunk_ids=["x"])
    r = EvalResult(
        test_case=tc,
        retrieval=RetrievalMetrics(has_check=True, hit=True, mrr=1.0, precision_at_k=1.0, matched_at_ranks=[1]),
    )
    assert r.passed is True


def test_eval_result_failed_retrieval_miss() -> None:
    tc = _make_test_case(expected_chunk_ids=["x"])
    r = EvalResult(
        test_case=tc,
        retrieval=RetrievalMetrics(has_check=True, hit=False, mrr=0.0, precision_at_k=0.0, matched_at_ranks=[]),
    )
    assert r.passed is False


def test_eval_result_failed_answer_missing_terms() -> None:
    tc = _make_test_case(expected_answer_contains=["BART"])
    r = EvalResult(
        test_case=tc,
        retrieval=None,
        answer=AnswerMetrics(contains_all=False, missing_terms=["BART"], answer_given=True),
    )
    assert r.passed is False


def test_eval_result_failed_on_error() -> None:
    tc = _make_test_case()
    r = EvalResult(test_case=tc, error="Something went wrong")
    assert r.passed is False


# ── EvalRunner.run_retrieval ──────────────────────────────────────────────────


def test_run_retrieval_happy_path() -> None:
    sources = [_make_source("doc_0001")]
    retriever = _make_retriever(sources)
    runner = EvalRunner(retriever=retriever)
    tc = _make_test_case(expected_chunk_ids=["doc_0001"])

    result = runner.run_retrieval(tc)

    retriever.retrieve.assert_called_once_with(query=tc.query, n_results=tc.n_results, document_id=tc.document_id, bundle_id=None)
    assert result.error is None
    assert result.retrieval is not None
    assert result.retrieval.hit is True


def test_run_retrieval_passes_document_id() -> None:
    retriever = _make_retriever([])
    runner = EvalRunner(retriever=retriever)
    tc = TestCase(id="t", description="d", query="q", document_id="doc-xyz")

    runner.run_retrieval(tc)

    retriever.retrieve.assert_called_once_with(query="q", n_results=10, document_id="doc-xyz", bundle_id=None)


def test_run_retrieval_error_returns_error_result() -> None:
    retriever = MagicMock()
    retriever.retrieve.side_effect = RuntimeError("ChromaDB unavailable")
    runner = EvalRunner(retriever=retriever)

    result = runner.run_retrieval(_make_test_case())

    assert result.error is not None
    assert "ChromaDB unavailable" in result.error
    assert result.retrieval is None


# ── EvalRunner.run_full ───────────────────────────────────────────────────────


def test_run_full_no_service_raises() -> None:
    runner = EvalRunner(retriever=_make_retriever([]))
    with pytest.raises(RuntimeError, match="AgentService is required"):
        runner.run_full(_make_test_case())


def test_run_full_happy_path() -> None:
    from shared.models.schemas import AgentResponse

    sources = [_make_source("doc_0001")]
    retriever = _make_retriever(sources)

    mock_service = MagicMock()
    mock_service.query.return_value = AgentResponse(
        answer="The BART determination for AES Hawaii is confirmed on page 42.",
        sources=sources,
        tool_calls=[],
        model="anthropic/claude-sonnet-4-6",
        query="What is BART for AES Hawaii?",
        document_id=None,
        turns_used=1,
    )

    runner = EvalRunner(retriever=retriever, agent_service=mock_service)
    tc = _make_test_case(
        expected_chunk_ids=["doc_0001"],
        expected_answer_contains=["BART", "AES Hawaii"],
    )

    result = runner.run_full(tc)

    assert result.error is None
    assert result.retrieval is not None
    assert result.retrieval.hit is True
    assert result.answer is not None
    assert result.answer.contains_all is True
    assert result.passed is True


def test_run_full_propagates_retrieval_error() -> None:
    retriever = MagicMock()
    retriever.retrieve.side_effect = RuntimeError("DB error")
    mock_service = MagicMock()
    runner = EvalRunner(retriever=retriever, agent_service=mock_service)

    result = runner.run_full(_make_test_case())

    assert result.error is not None
    mock_service.query.assert_not_called()


def test_run_full_llm_error_after_retrieval() -> None:
    sources = [_make_source()]
    retriever = _make_retriever(sources)
    mock_service = MagicMock()
    mock_service.query.side_effect = RuntimeError("LLM timeout")
    runner = EvalRunner(retriever=retriever, agent_service=mock_service)

    result = runner.run_full(_make_test_case())

    assert result.error is not None
    assert "LLM timeout" in result.error
    # Retrieval metrics should still be present
    assert result.retrieval is not None


# ── EvalRunner.run_all ────────────────────────────────────────────────────────


def test_run_all_empty_list() -> None:
    runner = EvalRunner(retriever=_make_retriever([]))
    results = runner.run_all([])
    assert results == []


def test_run_all_retrieval_mode() -> None:
    sources = [_make_source("doc_0001")]
    retriever = _make_retriever(sources)
    runner = EvalRunner(retriever=retriever)

    cases = [_make_test_case("tc001"), _make_test_case("tc002")]
    results = runner.run_all(cases, mode="retrieval")

    assert len(results) == 2
    assert retriever.retrieve.call_count == 2
    for r in results:
        assert r.answer is None  # no LLM in retrieval mode


def test_run_all_full_mode_calls_service() -> None:
    from shared.models.schemas import AgentResponse

    sources = [_make_source()]
    retriever = _make_retriever(sources)
    mock_service = MagicMock()
    mock_service.query.return_value = AgentResponse(
        answer="Answer text.",
        sources=sources,
        tool_calls=[],
        model="model",
        query="q",
        document_id=None,
        turns_used=1,
    )
    runner = EvalRunner(retriever=retriever, agent_service=mock_service)

    cases = [_make_test_case("tc001"), _make_test_case("tc002")]
    results = runner.run_all(cases, mode="full")

    assert len(results) == 2
    assert mock_service.query.call_count == 2
    for r in results:
        assert r.answer is not None


def test_run_all_preserves_order() -> None:
    retriever = _make_retriever([])
    runner = EvalRunner(retriever=retriever)

    cases = [_make_test_case(f"tc{i:03d}") for i in range(5)]
    results = runner.run_all(cases)

    assert [r.test_case.id for r in results] == [tc.id for tc in cases]


# ── print_report (smoke test) ─────────────────────────────────────────────────


def test_print_report_empty(capsys) -> None:
    print_report([])
    out = capsys.readouterr().out
    assert "No test cases were run" in out


def test_print_report_with_results(capsys) -> None:
    tc = _make_test_case(expected_chunk_ids=["doc_0001"])
    r_pass = EvalResult(
        test_case=tc,
        retrieval=RetrievalMetrics(
            has_check=True, hit=True, mrr=1.0, precision_at_k=1.0, matched_at_ranks=[1]
        ),
    )

    tc2 = _make_test_case(id="tc002", expected_chunk_ids=["missing"])
    r_fail = EvalResult(
        test_case=tc2,
        retrieval=RetrievalMetrics(
            has_check=True, hit=False, mrr=0.0, precision_at_k=0.0, matched_at_ranks=[]
        ),
    )

    print_report([r_pass, r_fail])
    out = capsys.readouterr().out

    assert "PASS" in out
    assert "FAIL" in out
    assert "1/2 passed" in out


def test_print_report_error_case(capsys) -> None:
    tc = _make_test_case()
    r = EvalResult(test_case=tc, error="Something exploded")
    print_report([r])
    out = capsys.readouterr().out
    assert "Something exploded" in out
