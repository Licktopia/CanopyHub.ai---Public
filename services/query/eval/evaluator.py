"""
Evaluation harness for the SIP Document Analyzer RAG pipeline.

Loads test cases from data/eval/test_cases.yaml and measures:
  - Retrieval quality: are the right chunks being retrieved?
  - Answer quality (optional): does Claude's answer contain expected content?

Retrieval evaluation is the primary mode — it is fast (no LLM calls) and
provides direct signal on whether the hybrid search surfaces the right passages.
Full pipeline evaluation (--mode=full) adds LLM calls and checks answer quality.

Why two modes?
  During active development, you want the fast feedback loop of retrieval-only
  evaluation. LLM calls add latency and cost, and retrieval quality is the
  root cause of most RAG failures anyway — if the right chunk isn't in the
  context window, no amount of prompting fixes it. Run full mode at milestones
  (e.g. after a chunking change, before presenting results to the lawyer).

Usage:
    uv run python -m app.eval.evaluator               # retrieval only
    uv run python -m app.eval.evaluator --mode=full   # include LLM answers
    uv run python -m app.eval.evaluator --id=tc001    # run one test case
"""

from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

import yaml

if TYPE_CHECKING:
    from packages.shared.models.schemas import SourceChunk
    from services.query.query_service import QueryService
    from services.query.retriever import HybridRetriever

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
EVAL_DIR = _PROJECT_ROOT / "data" / "eval"
TEST_CASES_FILE = EVAL_DIR / "test_cases.yaml"


# ── Data classes ──────────────────────────────────────────────────────────────


@dataclass
class TestCase:
    """
    A single evaluation test case loaded from test_cases.yaml.

    Two types of checks are supported:
      - Retrieval checks: verifies that the retriever surfaces relevant chunks.
        Run without an LLM call; fast.
      - Answer checks: verifies that the LLM answer contains expected phrases.
        Require full pipeline mode (--mode=full).

    Either check type is optional — a case with neither is used for smoke-testing
    that the pipeline runs without errors.
    """

    id: str
    description: str
    query: str
    document_id: str | None = None
    n_results: int = 10
    template_key: str | None = None
    template_params: dict[str, str] = field(default_factory=dict)

    # Retrieval quality checks.
    # expected_chunk_ids: specific chunk IDs that should appear in top-n.
    # expected_pages: doc page numbers (as integers) where relevant content lives.
    # If both are empty, no retrieval quality check is performed.
    expected_chunk_ids: list[str] = field(default_factory=list)
    expected_pages: list[int] = field(default_factory=list)

    # Answer quality checks (full mode only).
    # All strings in expected_answer_contains must appear in the answer (case-insensitive).
    expected_answer_contains: list[str] = field(default_factory=list)
    # Set False when the correct answer is "I don't have enough context".
    expect_answer: bool = True

    # Prevent pytest from treating this dataclass as a test class.
    __test__: ClassVar[bool] = False


@dataclass
class RetrievalMetrics:
    """
    Retrieval quality metrics for a single test case.

    has_check: False when no expected_chunk_ids or expected_pages were specified.
      When False the other fields still reflect actual retrieval output but
      carry no pass/fail meaning — the case is a smoke test only.
    """

    has_check: bool
    hit: bool                    # Any relevant chunk found in top-k
    mrr: float                   # 1/rank of first relevant result; 0.0 if none found
    precision_at_k: float        # Relevant chunks / total retrieved
    matched_at_ranks: list[int]  # 1-indexed ranks where relevant chunks appear


@dataclass
class AnswerMetrics:
    """Answer quality metrics (populated in full mode only)."""

    contains_all: bool
    missing_terms: list[str]  # Terms from expected_answer_contains that were absent
    answer_given: bool        # False if Claude said it lacked sufficient context


@dataclass
class EvalResult:
    """Complete evaluation result for a single test case."""

    test_case: TestCase
    retrieval: RetrievalMetrics | None = None
    answer: AnswerMetrics | None = None
    error: str | None = None

    @property
    def passed(self) -> bool:
        """True only if all applicable checks passed without errors."""
        if self.error:
            return False
        if self.retrieval and self.retrieval.has_check and not self.retrieval.hit:
            return False
        if self.answer and not self.answer.contains_all:
            return False
        return True


# ── YAML loading ──────────────────────────────────────────────────────────────


def load_test_cases(path: Path = TEST_CASES_FILE) -> list[TestCase]:
    """
    Load test cases from a YAML file.

    Returns an empty list if the file does not exist or contains no cases.
    Each YAML entry is coerced into TestCase fields — unknown keys are silently
    dropped, missing optional keys use their defaults.

    Args:
        path: Path to the YAML file. Defaults to data/eval/test_cases.yaml.

    Returns:
        List of TestCase objects, possibly empty.
    """
    if not path.exists():
        logger.warning("Test cases file not found: %s", path)
        return []

    with path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}

    raw_cases = data.get("test_cases") or []

    known_fields = {f for f in TestCase.__dataclass_fields__}  # type: ignore[attr-defined]
    cases: list[TestCase] = []
    for raw in raw_cases:
        filtered = {k: v for k, v in raw.items() if k in known_fields}
        cases.append(TestCase(**filtered))

    logger.info("Loaded %d test case(s) from %s", len(cases), path)
    return cases


# ── Metric helpers ────────────────────────────────────────────────────────────


def _is_relevant(source: SourceChunk, test_case: TestCase) -> bool:
    """
    Return True if a retrieved chunk is considered relevant for this test case.

    A chunk is relevant if its chunk_id is in expected_chunk_ids, OR if any of
    its doc_page_numbers overlap with expected_pages.
    """
    if source.chunk_id in test_case.expected_chunk_ids:
        return True
    if test_case.expected_pages and source.doc_page_numbers:
        source_page_ints: set[int] = set()
        for p in source.doc_page_numbers:
            try:
                source_page_ints.add(int(p))
            except (ValueError, TypeError):
                pass
        if source_page_ints & set(test_case.expected_pages):
            return True
    return False


def compute_retrieval_metrics(
    sources: list[SourceChunk],
    test_case: TestCase,
) -> RetrievalMetrics:
    """
    Compute retrieval quality metrics for a single test case.

    When no expected_chunk_ids or expected_pages are defined, has_check=False
    and the other metrics reflect the retrieval output but carry no pass/fail
    meaning (the case is a smoke test only).

    Args:
        sources: Chunks returned by the retriever in rank order.
        test_case: The test case containing expectations.

    Returns:
        RetrievalMetrics with hit, MRR, precision@k, and matched ranks.
    """
    has_check = bool(test_case.expected_chunk_ids or test_case.expected_pages)

    matched_at_ranks: list[int] = []
    for rank, source in enumerate(sources, start=1):
        if _is_relevant(source, test_case):
            matched_at_ranks.append(rank)

    hit = bool(matched_at_ranks)
    mrr = (1.0 / matched_at_ranks[0]) if matched_at_ranks else 0.0
    precision_at_k = len(matched_at_ranks) / len(sources) if sources else 0.0

    return RetrievalMetrics(
        has_check=has_check,
        hit=hit,
        mrr=mrr,
        precision_at_k=precision_at_k,
        matched_at_ranks=matched_at_ranks,
    )


# Phrases that suggest Claude said it lacked sufficient context.
_INSUFFICIENT_SIGNALS = (
    "don't have",
    "do not have",
    "insufficient",
    "not enough context",
    "cannot find",
    "unable to find",
    "no information",
)


def compute_answer_metrics(answer: str, test_case: TestCase) -> AnswerMetrics:
    """
    Compute answer quality metrics by checking the LLM response text.

    Checks that every phrase in expected_answer_contains appears in the answer
    (case-insensitive substring match). Also detects whether Claude indicated
    it lacked sufficient context.

    Args:
        answer: Raw text answer from the LLM.
        test_case: The test case containing expected phrases.

    Returns:
        AnswerMetrics.
    """
    lower = answer.lower()

    missing = [
        term for term in test_case.expected_answer_contains if term.lower() not in lower
    ]

    answer_given = not any(sig in lower for sig in _INSUFFICIENT_SIGNALS)

    return AnswerMetrics(
        contains_all=len(missing) == 0,
        missing_terms=missing,
        answer_given=answer_given,
    )


# ── Evaluation runner ─────────────────────────────────────────────────────────


class EvalRunner:
    """
    Runs evaluation test cases against the RAG pipeline.

    Two modes:
      - retrieval: fast, no LLM calls. Measures whether the retriever surfaces
        the right chunks. Use frequently during development.
      - full: includes LLM answer generation. Measures both retrieval quality
        and answer quality. Use at milestones or before presenting to the lawyer.

    Args:
        retriever: Configured HybridRetriever instance.
        query_service: Optional QueryService. Required for full mode.
    """

    def __init__(
        self,
        retriever: HybridRetriever,
        query_service: QueryService | None = None,
    ) -> None:
        self._retriever = retriever
        self._query_service = query_service

    def run_retrieval(self, test_case: TestCase) -> EvalResult:
        """
        Run retrieval for a test case and compute retrieval metrics.

        No LLM call is made. Suitable for rapid iteration during development.

        Args:
            test_case: The test case to evaluate.

        Returns:
            EvalResult with retrieval metrics populated.
        """
        try:
            sources = self._retriever.retrieve(
                query=test_case.query,
                n_results=test_case.n_results,
                document_id=test_case.document_id,
            )
        except Exception as exc:
            logger.exception("Retrieval failed for test case %s", test_case.id)
            return EvalResult(test_case=test_case, error=str(exc))

        metrics = compute_retrieval_metrics(sources, test_case)
        return EvalResult(test_case=test_case, retrieval=metrics)

    def run_full(self, test_case: TestCase) -> EvalResult:
        """
        Run the full RAG pipeline (retrieve → LLM) for a test case.

        Retrieval runs first so we always have retrieval metrics even if the LLM
        call fails. Answer metrics are only populated if the LLM succeeds.

        Args:
            test_case: The test case to evaluate.

        Returns:
            EvalResult with both retrieval and answer metrics populated.

        Raises:
            RuntimeError: If no QueryService was provided at construction.
        """
        if self._query_service is None:
            raise RuntimeError(
                "QueryService is required for full-mode evaluation. "
                "Pass query_service= when constructing EvalRunner."
            )

        retrieval_result = self.run_retrieval(test_case)
        if retrieval_result.error:
            return retrieval_result

        try:
            from packages.shared.models.schemas import QueryRequest

            request = QueryRequest(
                query=test_case.query,
                document_id=test_case.document_id,
                n_results=test_case.n_results,
                template_key=test_case.template_key,
                template_params=test_case.template_params,
            )
            response = self._query_service.query(request)
        except Exception as exc:
            logger.exception("LLM call failed for test case %s", test_case.id)
            return EvalResult(
                test_case=test_case,
                retrieval=retrieval_result.retrieval,
                error=str(exc),
            )

        answer_metrics = compute_answer_metrics(response.answer, test_case)
        return EvalResult(
            test_case=test_case,
            retrieval=retrieval_result.retrieval,
            answer=answer_metrics,
        )

    def run_all(
        self,
        test_cases: list[TestCase],
        mode: str = "retrieval",
    ) -> list[EvalResult]:
        """
        Run all test cases and collect results.

        Args:
            test_cases: List of test cases to evaluate.
            mode: "retrieval" for retrieval-only (default) or "full" for
                  full pipeline including LLM answer generation.

        Returns:
            List of EvalResult in the same order as input test_cases.
        """
        if not test_cases:
            logger.info("No test cases to run.")
            return []

        results: list[EvalResult] = []
        for tc in test_cases:
            logger.info("Running test case %s: %s", tc.id, tc.description)
            if mode == "full":
                result = self.run_full(tc)
            else:
                result = self.run_retrieval(tc)
            results.append(result)

        return results


# ── Report printing ───────────────────────────────────────────────────────────

_HR = "─" * 72
_HR2 = "═" * 72


def print_report(results: list[EvalResult]) -> None:
    """
    Print a human-readable evaluation report to stdout.

    Args:
        results: Evaluation results from EvalRunner.run_all().
    """
    print(f"\n{_HR2}")
    print("  SIP Document Analyzer — Evaluation Report")
    print(_HR2)

    if not results:
        print("\n  No test cases were run.")
        print("  Add cases to data/eval/test_cases.yaml to start evaluating.")
        print()
        return

    for result in results:
        tc = result.test_case
        status = "PASS" if result.passed else "FAIL"
        print(f"\n  [{status}]  {tc.id}  —  {tc.description}")
        query_preview = tc.query[:80] + ("…" if len(tc.query) > 80 else "")
        print(f"         Query: {query_preview}")

        if result.error:
            print(f"         Error: {result.error}")
            continue

        if result.retrieval:
            r = result.retrieval
            if r.has_check:
                hit_str = "hit" if r.hit else "MISS"
                ranks_str = str(r.matched_at_ranks) if r.matched_at_ranks else "—"
                print(
                    f"    Retrieval: {hit_str}"
                    f"  |  MRR={r.mrr:.3f}"
                    f"  |  P@k={r.precision_at_k:.3f}"
                    f"  |  ranks={ranks_str}"
                )
            else:
                n = len(result.test_case.n_results if False else [])  # placeholder
                print(
                    f"    Retrieval: {tc.n_results} chunks retrieved"
                    " (no check defined — smoke test only)"
                )

        if result.answer:
            a = result.answer
            if a.contains_all:
                print("       Answer: all expected terms present")
            else:
                print(f"       Answer: MISSING terms: {a.missing_terms}")
            if not a.answer_given and tc.expect_answer:
                print("       Answer: Claude reported insufficient context (expected an answer)")
            elif a.answer_given and not tc.expect_answer:
                print("       Answer: Claude gave an answer (expected 'insufficient context')")

    # ── Summary ────────────────────────────────────────────────────────────────
    passed = sum(1 for r in results if r.passed)
    total = len(results)
    print(f"\n{_HR}")
    print(f"  Results: {passed}/{total} passed")

    checked = [r for r in results if r.retrieval and r.retrieval.has_check]
    if checked:
        hit_rate = sum(1 for r in checked if r.retrieval.hit) / len(checked)  # type: ignore[union-attr]
        avg_mrr = sum(r.retrieval.mrr for r in checked) / len(checked)  # type: ignore[union-attr]
        print(
            f"  Retrieval (checked cases): "
            f"hit={hit_rate:.1%}  avg_MRR={avg_mrr:.3f}"
            f"  ({len(checked)} case(s) with retrieval check)"
        )

    print(_HR2)
    print()


# ── CLI entry point ───────────────────────────────────────────────────────────


def _build_stack() -> tuple[HybridRetriever, QueryService]:
    """Boot the same service stack as the FastAPI server for standalone use."""
    from packages.shared.db.bm25_index import BM25Index
    from packages.shared.db.vector_store import ChromaVectorStore
    from packages.shared.embedder.embedder import get_embedder
    from services.query.llm import get_llm_client
    from services.query.query_service import QueryService
    from services.query.retriever import HybridRetriever

    vector_store = ChromaVectorStore()
    bm25_index = BM25Index()
    embedder = get_embedder()
    retriever = HybridRetriever(
        vector_store=vector_store,
        bm25_index=bm25_index,
        embedder=embedder,
    )
    llm_client = get_llm_client()
    query_service = QueryService(
        retriever=retriever,
        llm_client=llm_client,
        vector_store=vector_store,
    )
    return retriever, query_service


def main(argv: list[str] | None = None) -> int:
    """
    CLI entry point for the evaluation harness.

    Returns:
        Exit code: 0 if all cases passed (or no cases), 1 if any failed.
    """
    parser = argparse.ArgumentParser(
        description="Run the SIP Document Analyzer evaluation harness.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--mode",
        choices=["retrieval", "full"],
        default="retrieval",
        help="retrieval: fast, no LLM (default). full: retrieval + LLM answer.",
    )
    parser.add_argument(
        "--id",
        dest="case_id",
        default=None,
        help="Run only the test case with this ID.",
    )
    parser.add_argument(
        "--file",
        type=Path,
        default=TEST_CASES_FILE,
        help=f"Path to test cases YAML (default: {TEST_CASES_FILE})",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")

    test_cases = load_test_cases(args.file)

    if args.case_id:
        test_cases = [tc for tc in test_cases if tc.id == args.case_id]
        if not test_cases:
            print(f"No test case with id={args.case_id!r} found in {args.file}")
            return 1

    if not test_cases:
        print_report([])
        return 0

    print(f"Loading stack (embedder may take a few seconds)…")
    retriever, query_service = _build_stack()

    runner = EvalRunner(
        retriever=retriever,
        query_service=query_service if args.mode == "full" else None,
    )

    results = runner.run_all(test_cases, mode=args.mode)
    print_report(results)

    return 0 if all(r.passed for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
