"""
Evaluation session runner for the SIP Document Analyzer.

Steps through test cases defined in data/eval/test_cases.yaml, runs each
through the full query pipeline (retrieve → prompt → Claude), displays the
answer and sources, then prompts the evaluator to grade quality using simple
single-letter shortcuts. Grades are appended to data/eval/grades.yaml with
a timestamp so multiple runs accumulate over time.

Designed for an in-person 1-2 hour lawyer session. The lawyer reads each
answer, checks a cited page, and enters a grade. No server required — the
same service stack used by the backend runs directly in this process.

Usage:
    uv run python scripts/run_eval.py              # run all test cases
    uv run python scripts/run_eval.py --id tc001   # run one test case
    uv run python scripts/run_eval.py --id tc001 --id tc004  # run several

Grades:
    Answer quality:  g = good   p = partial   x = poor   s = skip
    Citation accuracy: a = accurate   u = unverified   w = wrong   s = skip
"""

import argparse
import sys
import textwrap
from datetime import datetime, timezone
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from packages.shared.db.bm25_index import BM25Index
from packages.shared.db.vector_store import ChromaVectorStore
from packages.shared.embedder.embedder import get_embedder
from packages.shared.models.schemas import QueryRequest
from services.query.llm import get_llm_client
from services.query.query_service import QueryService
from services.query.retriever import HybridRetriever

# ── Paths ─────────────────────────────────────────────────────────────────────

_ROOT = Path(__file__).resolve().parents[1]
_TEST_CASES_PATH = _ROOT / "data" / "eval" / "test_cases.yaml"
_GRADES_PATH = _ROOT / "data" / "eval" / "grades.yaml"

# ── Display helpers ───────────────────────────────────────────────────────────

_WIDTH = 72


def _hr(char: str = "─", width: int = _WIDTH) -> str:
    return char * width


def _wrap(text: str, indent: int = 0) -> str:
    prefix = " " * indent
    lines = []
    for para in text.split("\n"):
        if para.strip():
            lines.append(textwrap.fill(para, width=_WIDTH, initial_indent=prefix, subsequent_indent=prefix))
        else:
            lines.append("")
    return "\n".join(lines)


def _print_sources(sources) -> None:
    print(f"\n  {len(sources)} source(s):")
    for i, s in enumerate(sources, 1):
        doc_pages = ", ".join(s.doc_page_numbers) if s.doc_page_numbers else "—"
        section = f"  §{s.section_title}" if s.section_title else ""
        chunk_type = getattr(s, "chunk_type", None)
        type_tag = f" [{chunk_type}]" if chunk_type else ""
        print(f"\n  [{i}] {s.document_name}  |  Page {doc_pages}{type_tag}{section}")
        snippet = s.text[:180].replace("\n", " ")
        if len(s.text) > 180:
            snippet += "…"
        print(f"      {snippet}")


# ── YAML I/O ─────────────────────────────────────────────────────────────────

def _load_test_cases() -> list[dict]:
    """Load test cases from data/eval/test_cases.yaml."""
    if not _TEST_CASES_PATH.exists():
        print(f"\n  ✗ Test cases file not found: {_TEST_CASES_PATH}")
        sys.exit(1)
    with _TEST_CASES_PATH.open(encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return data.get("test_cases", [])


def _append_grade(grade: dict) -> None:
    """
    Append a single grade entry to data/eval/grades.yaml.

    Creates the file (with empty grades list) if it does not yet exist.
    Appends to the existing list rather than overwriting so all historical
    runs are preserved — score_eval.py uses the latest grade per test case.
    """
    _GRADES_PATH.parent.mkdir(parents=True, exist_ok=True)

    if _GRADES_PATH.exists():
        with _GRADES_PATH.open(encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    else:
        data = {}

    grades = data.get("grades", [])
    grades.append(grade)
    data["grades"] = grades

    with _GRADES_PATH.open("w", encoding="utf-8") as f:
        yaml.dump(data, f, default_flow_style=False, allow_unicode=True, sort_keys=False)


# ── Grading prompt ────────────────────────────────────────────────────────────

_QUALITY_MAP = {"g": "good", "p": "partial", "x": "poor"}
_CITATION_MAP = {"a": "accurate", "u": "unverified", "w": "wrong"}


def _collect_grade(tc_id: str) -> dict | None:
    """
    Interactively collect a grade from the evaluator.

    Returns the grade dict to append to grades.yaml, or None if the
    evaluator chose to skip this test case entirely.
    """
    print(f"\n{_hr('·')}")
    print("  GRADE THIS ANSWER")
    print(f"  {_hr('·')}")
    print("  Answer quality  :  g = good   p = partial   x = poor   s = skip")
    print("  Citation accuracy: a = accurate   u = unverified   w = wrong   s = skip")
    print(f"  {_hr('·')}")

    # Answer quality
    while True:
        try:
            q_raw = input("  quality [g/p/x/s]> ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return None
        if q_raw == "s":
            print("  Skipped.")
            return None
        if q_raw in _QUALITY_MAP:
            answer_quality = _QUALITY_MAP[q_raw]
            break
        print("  Enter g, p, x, or s.")

    # Citation accuracy
    while True:
        try:
            c_raw = input("  citations [a/u/w/s]> ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return None
        if c_raw == "s":
            c_raw = "u"  # treat citation skip as unverified
            citation_accuracy = "unverified"
            break
        if c_raw in _CITATION_MAP:
            citation_accuracy = _CITATION_MAP[c_raw]
            break
        print("  Enter a, u, w, or s.")

    # Optional notes
    try:
        notes = input("  notes (optional)> ").strip()
    except (EOFError, KeyboardInterrupt):
        notes = ""

    return {
        "id": tc_id,
        "run": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "answer_quality": answer_quality,
        "citation_accuracy": citation_accuracy,
        "notes": notes,
    }


# ── Query runner ──────────────────────────────────────────────────────────────

def _run_case(tc: dict, service: QueryService) -> None:
    """
    Run a single test case through the query pipeline and collect a grade.

    Displays the question, retrieves and generates an answer, prints sources
    and the full answer text, then prompts for a grade.
    """
    tc_id = tc["id"]
    description = tc.get("description", "")
    query = tc["query"]
    document_id = tc.get("document_id")
    n_results = tc.get("n_results", 10)
    template_key = tc.get("template_key")
    template_params = tc.get("template_params") or {}

    print(f"\n{_hr('═')}")
    print(f"  [{tc_id}]  {description}")
    print(_hr("═"))
    print(f"\n  Query: {query}")
    if template_key:
        print(f"  Template: {template_key}  params={template_params}")
    print(f"  n_results: {n_results}  |  doc_filter: {document_id or '(all)'}")
    print(f"\n  {_hr('·')}")
    print("  Querying… (this may take a few seconds)")
    print(f"  {_hr('·')}")

    try:
        request = QueryRequest(
            query=query,
            document_id=document_id,
            n_results=n_results,
            template_key=template_key,
            template_params=template_params,
        )
        response = service.query(request)
    except Exception as exc:
        print(f"\n  ✗ Query failed: {exc}\n")
        return

    _print_sources(response.sources)

    print(f"\n{_hr()}")
    print(f"  ANSWER  (model: {response.model})")
    print(_hr())
    print()
    print(_wrap(response.answer, indent=2))
    print()
    print(_hr())

    grade = _collect_grade(tc_id)
    if grade:
        _append_grade(grade)
        q_label = grade["answer_quality"].upper()
        c_label = grade["citation_accuracy"].upper()
        print(f"\n  ✓ Saved: quality={q_label}  citations={c_label}")


# ── Main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run SIP Document Analyzer evaluation session."
    )
    parser.add_argument(
        "--id",
        dest="ids",
        metavar="ID",
        action="append",
        help="Test case ID(s) to run (e.g. --id tc001). Repeatable. Defaults to all.",
    )
    args = parser.parse_args()

    print(_hr("═"))
    print("  SIP Document Analyzer — Evaluation Session")
    print(_hr("═"))

    # ── Load test cases ───────────────────────────────────────────────────────
    all_cases = _load_test_cases()
    if args.ids:
        requested = set(args.ids)
        cases = [tc for tc in all_cases if tc["id"] in requested]
        missing = requested - {tc["id"] for tc in cases}
        if missing:
            print(f"\n  ✗ Unknown test case ID(s): {', '.join(sorted(missing))}")
            sys.exit(1)
    else:
        cases = all_cases

    print(f"\n  {len(cases)} test case(s) to run.")
    print("  Press Ctrl+C at any time to exit.\n")

    # ── Boot the stack ────────────────────────────────────────────────────────
    print("Loading stores…")
    vector_store = ChromaVectorStore()
    bm25_index = BM25Index()

    docs = vector_store.list_documents()
    if not docs:
        print("\n  ✗ No documents ingested. Upload a PDF first.")
        sys.exit(1)

    print(f"  {len(docs)} document(s) in store:")
    for doc in docs:
        print(f"    • {doc.filename}  ({doc.chunk_count} chunks)")

    print("\nLoading embedder…")
    embedder = get_embedder()

    print("Loading LLM client…")
    llm_client = get_llm_client()

    retriever = HybridRetriever(
        vector_store=vector_store,
        bm25_index=bm25_index,
        embedder=embedder,
    )
    service = QueryService(
        retriever=retriever,
        llm_client=llm_client,
        vector_store=vector_store,
    )

    # ── Run cases ─────────────────────────────────────────────────────────────
    try:
        for i, tc in enumerate(cases, 1):
            print(f"\n  Case {i} of {len(cases)}")
            _run_case(tc, service)

            if i < len(cases):
                print()
                try:
                    cont = input("  Press Enter for next case, or q to quit… ").strip().lower()
                except (EOFError, KeyboardInterrupt):
                    break
                if cont in {"q", "quit"}:
                    break
    except KeyboardInterrupt:
        pass

    print(f"\n{_hr('═')}")
    print("  Session complete. Run score_eval.py to review results.")
    print(_hr("═"))
    print()


if __name__ == "__main__":
    main()
