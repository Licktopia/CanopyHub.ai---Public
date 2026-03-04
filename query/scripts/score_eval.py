"""
Evaluation scoring summary for the SIP Document Analyzer.

Reads data/eval/test_cases.yaml (question definitions) and
data/eval/grades.yaml (grading history) and prints a formatted summary:

  - Latest grade per test case (most recent run wins)
  - Per-category pass rates (BART, Four-Factor, Reasonable Progress, etc.)
  - Overall pass rate for answer quality and citation accuracy
  - Historical grades if a test case has been run more than once

Usage:
    uv run python query/scripts/score_eval.py            # full summary
    uv run python query/scripts/score_eval.py --history  # include all runs per case
"""

import argparse
import sys
from collections import defaultdict
from pathlib import Path

import yaml

# ── Paths ─────────────────────────────────────────────────────────────────────

_ROOT = Path(__file__).resolve().parents[1]
_TEST_CASES_PATH = _ROOT / "data" / "eval" / "test_cases.yaml"
_GRADES_PATH = _ROOT / "data" / "eval" / "grades.yaml"

# ── Score thresholds ──────────────────────────────────────────────────────────

# "passing" means good or partial for quality; accurate or unverified for citations.
_QUALITY_PASS = {"good", "partial"}
_CITATION_PASS = {"accurate", "unverified"}

# Display labels
_QUALITY_LABEL = {"good": "GOOD", "partial": "PART", "poor": "POOR"}
_CITATION_LABEL = {"accurate": "ACCR", "unverified": "UNVR", "wrong": "WRNG"}

_WIDTH = 80


def _hr(char: str = "─", width: int = _WIDTH) -> str:
    return char * width


# ── YAML I/O ─────────────────────────────────────────────────────────────────

def _load_test_cases() -> list[dict]:
    if not _TEST_CASES_PATH.exists():
        print(f"  ✗ Test cases file not found: {_TEST_CASES_PATH}")
        sys.exit(1)
    with _TEST_CASES_PATH.open(encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return data.get("test_cases", [])


def _load_grades() -> list[dict]:
    if not _GRADES_PATH.exists():
        return []
    with _GRADES_PATH.open(encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return data.get("grades", [])


# ── Scoring logic ─────────────────────────────────────────────────────────────

def _latest_grade_per_case(grades: list[dict]) -> dict[str, dict]:
    """
    Return the most recent grade for each test case ID.

    Grades are stored in append order; later entries for the same ID override
    earlier ones. We sort by the ISO timestamp in the 'run' field to be safe.
    """
    by_id: dict[str, list[dict]] = defaultdict(list)
    for g in grades:
        tc_id = g.get("id")
        if tc_id:
            by_id[tc_id].append(g)

    latest: dict[str, dict] = {}
    for tc_id, runs in by_id.items():
        # Sort by run timestamp descending; take the last entry as most recent.
        sorted_runs = sorted(runs, key=lambda r: r.get("run", ""), reverse=True)
        latest[tc_id] = sorted_runs[0]
    return latest


def _all_grades_per_case(grades: list[dict]) -> dict[str, list[dict]]:
    """Group all grade entries by test case ID, sorted newest-first."""
    by_id: dict[str, list[dict]] = defaultdict(list)
    for g in grades:
        tc_id = g.get("id")
        if tc_id:
            by_id[tc_id].append(g)
    return {
        tc_id: sorted(runs, key=lambda r: r.get("run", ""), reverse=True)
        for tc_id, runs in by_id.items()
    }


# ── Display ───────────────────────────────────────────────────────────────────

def _quality_str(g: dict | None) -> str:
    if g is None:
        return "—   "
    q = g.get("answer_quality", "")
    label = _QUALITY_LABEL.get(q, q.upper()[:4])
    return label


def _citation_str(g: dict | None) -> str:
    if g is None:
        return "—   "
    c = g.get("citation_accuracy", "")
    label = _CITATION_LABEL.get(c, c.upper()[:4])
    return label


def _run_str(g: dict | None) -> str:
    if g is None:
        return "—"
    run = g.get("run", "")
    # Trim to date + time without timezone suffix for compactness
    return run[:16].replace("T", " ") if run else "—"


def print_summary(show_history: bool = False) -> None:
    test_cases = _load_test_cases()
    grades = _load_grades()

    print(_hr("═"))
    print("  SIP Document Analyzer — Evaluation Results")
    print(_hr("═"))

    if not grades:
        print("\n  No grades recorded yet.")
        print(f"  Run:  uv run python query/scripts/run_eval.py\n")
        return

    latest = _latest_grade_per_case(grades)
    all_by_case = _all_grades_per_case(grades) if show_history else {}

    # ── Per-case table ────────────────────────────────────────────────────────
    print(f"\n  {'ID':<7} {'Quality':<8} {'Citations':<10} {'Run':<17} Description")
    print(f"  {_hr('─', 75)}")

    # Track stats
    graded = 0
    quality_pass = 0
    citation_pass = 0

    # Group into comment sections (infer from id prefix)
    # Print in the same order as test_cases.yaml
    for tc in test_cases:
        tc_id = tc["id"]
        desc = tc.get("description", "")
        g = latest.get(tc_id)

        q_label = _quality_str(g)
        c_label = _citation_str(g)
        run_label = _run_str(g)

        print(f"  {tc_id:<7} {q_label:<8} {c_label:<10} {run_label:<17} {desc}")

        if g:
            graded += 1
            if g.get("answer_quality") in _QUALITY_PASS:
                quality_pass += 1
            if g.get("citation_accuracy") in _CITATION_PASS:
                citation_pass += 1

            if g.get("notes"):
                print(f"  {'':7}   ↳ {g['notes']}")

            if show_history and tc_id in all_by_case and len(all_by_case[tc_id]) > 1:
                for prev in all_by_case[tc_id][1:]:  # skip index 0 = latest
                    pq = _quality_str(prev)
                    pc = _citation_str(prev)
                    pr = _run_str(prev)
                    pn = f"  ↳ {prev['notes']}" if prev.get("notes") else ""
                    print(f"  {'':7}   (prev {pr}) quality={pq}  citations={pc}{pn}")

    # ── Aggregate stats ───────────────────────────────────────────────────────
    total = len(test_cases)
    print(f"\n  {_hr()}")
    print(f"  Test cases : {total} defined  |  {graded} graded  |  {total - graded} ungraded")

    if graded > 0:
        q_pct = round(quality_pass / graded * 100)
        c_pct = round(citation_pass / graded * 100)
        print(f"  Answer quality  passing (good/partial): {quality_pass}/{graded}  ({q_pct}%)")
        print(f"  Citation accuracy passing (accr/unvr) : {citation_pass}/{graded}  ({c_pct}%)")

        # Grade distribution
        q_counts = {"good": 0, "partial": 0, "poor": 0}
        c_counts = {"accurate": 0, "unverified": 0, "wrong": 0}
        for g in latest.values():
            qv = g.get("answer_quality")
            cv = g.get("citation_accuracy")
            if qv in q_counts:
                q_counts[qv] += 1
            if cv in c_counts:
                c_counts[cv] += 1

        print(
            f"\n  Quality dist:  "
            f"good={q_counts['good']}  partial={q_counts['partial']}  poor={q_counts['poor']}"
        )
        print(
            f"  Citation dist: "
            f"accurate={c_counts['accurate']}  unverified={c_counts['unverified']}  wrong={c_counts['wrong']}"
        )

    print(f"\n  Total grade entries in history: {len(grades)}")
    if not show_history and len(grades) > graded:
        print("  (Run with --history to see all runs per test case.)")
    print(_hr("═"))
    print()


# ── Main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Show SIP Document Analyzer evaluation results."
    )
    parser.add_argument(
        "--history",
        action="store_true",
        help="Show all historical runs per test case, not just the latest.",
    )
    args = parser.parse_args()
    print_summary(show_history=args.history)


if __name__ == "__main__":
    main()
