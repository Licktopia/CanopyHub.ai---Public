"""
Tests for app/cost/stats.py

Structure:
  TestLoadRecords   — loading, date filtering, malformed-line handling
  TestAggregate     — cost totals, by-call-type, by-model, cache stats, savings
  TestPrintReport   — smoke test that _print_report runs without error
  TestMain          — CLI entry point with a real temp log file
"""

import json
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import pytest

from packages.shared.cost.stats import _aggregate, _load_records, _print_report, main


# ── Helpers ─────────────────────────────────────────────────────────────────────

def _write_jsonl(path: Path, records: list[dict]) -> None:
    """Write a list of dicts to a JSONL file."""
    with path.open("w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec) + "\n")


def _make_record(
    *,
    call_type: str = "query",
    model: str = "anthropic/claude-sonnet-4-6",
    cost_usd: float = 0.01,
    prompt_tokens: int = 1000,
    completion_tokens: int = 200,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    timestamp: str | None = None,
    query_preview: str | None = "test query",
    document_id: str | None = None,
) -> dict:
    """Build a minimal usage record dict."""
    if timestamp is None:
        timestamp = datetime.now(timezone.utc).isoformat()
    return {
        "timestamp": timestamp,
        "call_type": call_type,
        "model": model,
        "cost_usd": cost_usd,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "cache_read_tokens": cache_read_tokens,
        "cache_write_tokens": cache_write_tokens,
        "query_preview": query_preview,
        "document_id": document_id,
    }


# ── TestLoadRecords ──────────────────────────────────────────────────────────────

class TestLoadRecords:
    def test_missing_file_returns_empty(self, tmp_path: Path):
        result = _load_records(tmp_path / "nonexistent.jsonl", since=None)
        assert result == []

    def test_empty_file_returns_empty(self, tmp_path: Path):
        log = tmp_path / "usage.jsonl"
        log.write_text("")
        result = _load_records(log, since=None)
        assert result == []

    def test_loads_all_records_when_no_since(self, tmp_path: Path):
        log = tmp_path / "usage.jsonl"
        _write_jsonl(log, [_make_record(), _make_record(), _make_record()])
        result = _load_records(log, since=None)
        assert len(result) == 3

    def test_malformed_lines_are_skipped(self, tmp_path: Path):
        log = tmp_path / "usage.jsonl"
        log.write_text('{"cost_usd": 0.01}\nnot json at all\n{"cost_usd": 0.02}\n')
        result = _load_records(log, since=None)
        assert len(result) == 2

    def test_blank_lines_are_skipped(self, tmp_path: Path):
        log = tmp_path / "usage.jsonl"
        log.write_text('\n\n{"cost_usd": 0.01}\n\n')
        result = _load_records(log, since=None)
        assert len(result) == 1

    def test_date_filter_excludes_old_records(self, tmp_path: Path):
        log = tmp_path / "usage.jsonl"
        old_ts = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
        recent_ts = datetime.now(timezone.utc).isoformat()
        _write_jsonl(log, [
            _make_record(timestamp=old_ts),
            _make_record(timestamp=recent_ts),
        ])
        since = datetime.now(timezone.utc) - timedelta(days=1)
        result = _load_records(log, since=since)
        assert len(result) == 1
        assert result[0]["timestamp"] == recent_ts

    def test_date_filter_includes_boundary_record(self, tmp_path: Path):
        log = tmp_path / "usage.jsonl"
        boundary = datetime.now(timezone.utc) - timedelta(days=7)
        # Record exactly at the boundary should be included (timestamp >= since)
        _write_jsonl(log, [_make_record(timestamp=boundary.isoformat())])
        result = _load_records(log, since=boundary)
        assert len(result) == 1

    def test_records_with_unparseable_timestamp_are_included(self, tmp_path: Path):
        """Records with bad timestamps are included rather than silently dropped."""
        log = tmp_path / "usage.jsonl"
        _write_jsonl(log, [_make_record(timestamp="not-a-date")])
        since = datetime.now(timezone.utc) - timedelta(days=1)
        result = _load_records(log, since=since)
        assert len(result) == 1


# ── TestAggregate ────────────────────────────────────────────────────────────────

class TestAggregate:
    def test_total_cost_is_sum_of_all_records(self):
        records = [_make_record(cost_usd=0.01), _make_record(cost_usd=0.02)]
        stats = _aggregate(records, top_n=5)
        assert stats["total_cost"] == pytest.approx(0.03, rel=1e-6)

    def test_total_calls_matches_record_count(self):
        records = [_make_record() for _ in range(7)]
        stats = _aggregate(records, top_n=5)
        assert stats["total_calls"] == 7

    def test_by_call_type_groups_correctly(self):
        records = [
            _make_record(call_type="query", cost_usd=0.01),
            _make_record(call_type="query", cost_usd=0.02),
            _make_record(call_type="agent_turn", cost_usd=0.005),
        ]
        stats = _aggregate(records, top_n=5)
        assert stats["by_call_type"]["query"]["calls"] == 2
        assert stats["by_call_type"]["query"]["cost"] == pytest.approx(0.03, rel=1e-6)
        assert stats["by_call_type"]["agent_turn"]["calls"] == 1

    def test_by_model_groups_correctly(self):
        records = [
            _make_record(model="anthropic/claude-sonnet-4-6", cost_usd=0.01),
            _make_record(model="anthropic/claude-haiku-4-5", cost_usd=0.002),
            _make_record(model="anthropic/claude-haiku-4-5", cost_usd=0.002),
        ]
        stats = _aggregate(records, top_n=5)
        assert stats["by_model"]["anthropic/claude-sonnet-4-6"]["calls"] == 1
        assert stats["by_model"]["anthropic/claude-haiku-4-5"]["calls"] == 2

    def test_cache_tokens_summed(self):
        records = [
            _make_record(cache_read_tokens=1000, cache_write_tokens=500),
            _make_record(cache_read_tokens=2000, cache_write_tokens=300),
        ]
        stats = _aggregate(records, top_n=5)
        assert stats["cache_read_tokens"] == 3000
        assert stats["cache_write_tokens"] == 800

    def test_cache_hit_rate_correct(self):
        records = [_make_record(cache_read_tokens=900, cache_write_tokens=100)]
        stats = _aggregate(records, top_n=5)
        assert stats["cache_hit_rate"] == pytest.approx(0.9, rel=1e-6)

    def test_cache_hit_rate_zero_when_no_cache_tokens(self):
        records = [_make_record(cache_read_tokens=0, cache_write_tokens=0)]
        stats = _aggregate(records, top_n=5)
        assert stats["cache_hit_rate"] == 0.0

    def test_net_savings_positive_when_cache_reads_present(self):
        """With cache reads, actual cost should be less than cost-without-cache."""
        records = [_make_record(
            model="anthropic/claude-sonnet-4-6",
            prompt_tokens=1000,
            completion_tokens=200,
            cache_read_tokens=5000,   # 5000 tokens read from cache at 0.1× rate
            cache_write_tokens=0,
            cost_usd=0.009,           # lower than full-price equivalent
        )]
        stats = _aggregate(records, top_n=5)
        assert stats["net_savings"] > 0

    def test_net_savings_zero_when_no_cache_tokens_and_known_model(self):
        """Without any cache tokens, cost_without_cache should equal actual cost."""
        # Use exact token counts so the math works out
        # 1000 prompt @ $3.00/MTok + 200 completion @ $15.00/MTok = $0.003 + $0.003 = $0.006
        records = [_make_record(
            model="anthropic/claude-sonnet-4-6",
            prompt_tokens=1000,
            completion_tokens=200,
            cache_read_tokens=0,
            cache_write_tokens=0,
            cost_usd=(1000 / 1_000_000) * 3.00 + (200 / 1_000_000) * 15.00,
        )]
        stats = _aggregate(records, top_n=5)
        assert stats["net_savings"] == pytest.approx(0.0, abs=1e-8)

    def test_net_savings_zero_for_unknown_model(self):
        """Unknown model has no price entry — savings stays $0 rather than crashing."""
        records = [_make_record(
            model="openai/gpt-4o",
            cache_read_tokens=10000,
            cost_usd=0.001,
        )]
        stats = _aggregate(records, top_n=5)
        assert stats["net_savings"] == pytest.approx(0.0, abs=1e-9)

    def test_top_calls_limited_to_top_n(self):
        records = [_make_record(cost_usd=float(i) / 100) for i in range(20)]
        stats = _aggregate(records, top_n=3)
        assert len(stats["top_calls"]) == 3

    def test_top_calls_sorted_most_expensive_first(self):
        records = [
            _make_record(cost_usd=0.001),
            _make_record(cost_usd=0.010),
            _make_record(cost_usd=0.005),
        ]
        stats = _aggregate(records, top_n=3)
        costs = [r["cost_usd"] for r in stats["top_calls"]]
        assert costs == sorted(costs, reverse=True)

    def test_top_n_larger_than_record_count(self):
        records = [_make_record()]
        stats = _aggregate(records, top_n=10)
        assert len(stats["top_calls"]) == 1

    def test_empty_records_returns_zero_cost(self):
        stats = _aggregate([], top_n=5)
        assert stats["total_cost"] == 0.0
        assert stats["total_calls"] == 0
        assert stats["by_call_type"] == {}
        assert stats["net_savings"] == 0.0


# ── TestPrintReport ──────────────────────────────────────────────────────────────

class TestPrintReport:
    """Smoke tests — verify _print_report runs and produces non-empty output."""

    def _run(self, records: list[dict]) -> str:
        stats = _aggregate(records, top_n=3)
        buf = StringIO()
        with patch("builtins.print", lambda *a, **kw: buf.write(" ".join(str(x) for x in a) + "\n")):
            _print_report(stats, "all time", top_n=3, log_path=Path("data/logs/usage.jsonl"))
        return buf.getvalue()

    def test_output_contains_total_cost(self):
        output = self._run([_make_record(cost_usd=0.0123)])
        assert "0.012300" in output

    def test_output_contains_call_type(self):
        output = self._run([_make_record(call_type="agent_synthesis")])
        assert "agent_synthesis" in output

    def test_output_contains_model(self):
        output = self._run([_make_record(model="anthropic/claude-haiku-4-5")])
        assert "anthropic/claude-haiku-4-5" in output

    def test_output_contains_cache_section(self):
        output = self._run([_make_record(cache_read_tokens=5000, cache_write_tokens=1000)])
        assert "Cache" in output
        assert "5,000" in output

    def test_no_cache_section_says_no_cached_tokens(self):
        output = self._run([_make_record(cache_read_tokens=0, cache_write_tokens=0)])
        assert "No cached tokens" in output

    def test_top_calls_shows_ingestion_label(self):
        output = self._run([_make_record(call_type="figure_extraction", query_preview=None)])
        assert "[ingestion]" in output

    def test_runs_with_empty_stats(self):
        """Should not raise even with zero records."""
        stats = _aggregate([], top_n=3)
        with patch("builtins.print"):
            _print_report(stats, "all time", top_n=3, log_path=Path("data/logs/usage.jsonl"))


# ── TestMain ─────────────────────────────────────────────────────────────────────

class TestMain:
    def test_main_runs_with_real_log(self, tmp_path: Path):
        """Integration smoke test: main() with a real JSONL file prints output."""
        log = tmp_path / "usage.jsonl"
        _write_jsonl(log, [
            _make_record(call_type="query", cost_usd=0.005),
            _make_record(call_type="agent_turn", model="anthropic/claude-haiku-4-5",
                         cost_usd=0.001, cache_read_tokens=3000, cache_write_tokens=500),
        ])
        with patch("sys.argv", ["stats", "--log", str(log), "--top", "2"]):
            with patch("builtins.print") as mock_print:
                main()
        assert mock_print.called

    def test_main_missing_log_prints_helpful_message(self, tmp_path: Path):
        missing = tmp_path / "no_such_file.jsonl"
        with patch("sys.argv", ["stats", "--log", str(missing)]):
            with patch("builtins.print") as mock_print:
                main()
        output = " ".join(str(c.args) for c in mock_print.call_args_list)
        assert "No usage log" in output

    def test_main_empty_period_prints_no_records_message(self, tmp_path: Path):
        log = tmp_path / "usage.jsonl"
        old_ts = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        _write_jsonl(log, [_make_record(timestamp=old_ts)])
        with patch("sys.argv", ["stats", "--log", str(log), "--days", "1"]):
            with patch("builtins.print") as mock_print:
                main()
        output = " ".join(str(c.args) for c in mock_print.call_args_list)
        assert "No records" in output
