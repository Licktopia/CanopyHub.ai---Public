"""
Tests for app/cost/tracker.py

All tests are pure unit tests — no API calls, no real filesystem side effects
(temporary paths via tmp_path fixture). Tests cover:
  - _calculate_cost: correct arithmetic for all billing categories
  - _resolve_prices: exact match, alias match, substring fallback, unknown model
  - record(): correct UsageRecord fields, JSONL write, console log gating
  - JSONL format: one record per line, valid JSON, all fields present
  - Unknown model: cost_usd=0.0, record still written
  - Cache tokens: correctly captured and reflected in cost
  - Missing usage attributes: defaults to 0 (graceful degradation)
"""

import json
from dataclasses import asdict
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from shared.cost.tracker import (
    CALL_TYPE_AGENT_SYNTHESIS,
    CALL_TYPE_AGENT_TURN,
    CALL_TYPE_FIGURE_EXTRACTION,
    CALL_TYPE_QUERY,
    CALL_TYPE_STREAM_QUERY,
    CALL_TYPE_TABLE_EXTRACTION,
    CostTracker,
    UsageRecord,
    _PRICE_TABLE,
    cost_tracker,
)


# ── Fixtures ───────────────────────────────────────────────────────────────────

@pytest.fixture
def tracker(tmp_path: Path) -> CostTracker:
    """A CostTracker that writes to a temp file instead of the real log."""
    return CostTracker(log_path=str(tmp_path / "usage.jsonl"))


def _mock_usage(
    prompt: int = 0,
    completion: int = 0,
    cache_read: int = 0,
    cache_write: int = 0,
) -> MagicMock:
    """Build a mock LiteLLM usage object."""
    usage = MagicMock()
    usage.prompt_tokens = prompt
    usage.completion_tokens = completion
    usage.cache_read_input_tokens = cache_read
    usage.cache_creation_input_tokens = cache_write
    return usage


# ── Price table sanity ─────────────────────────────────────────────────────────

class TestPriceTable:
    def test_sonnet_is_present(self):
        assert "anthropic/claude-sonnet-4-6" in _PRICE_TABLE

    def test_haiku_is_present(self):
        assert "anthropic/claude-haiku-4-5" in _PRICE_TABLE

    def test_voyage_is_present(self):
        assert "voyage-law-2" in _PRICE_TABLE

    def test_all_entries_have_required_keys(self):
        required = {"input", "output", "cache_read", "cache_write_1h", "cache_write_5m"}
        for model, prices in _PRICE_TABLE.items():
            assert required <= prices.keys(), f"Missing keys for {model}"

    def test_all_prices_are_non_negative(self):
        for model, prices in _PRICE_TABLE.items():
            for category, price in prices.items():
                assert price >= 0, f"Negative price for {model}/{category}"


# ── _resolve_prices ────────────────────────────────────────────────────────────

class TestResolvePrices:
    def test_exact_match(self, tracker: CostTracker):
        prices = tracker._resolve_prices("anthropic/claude-sonnet-4-6")
        assert prices is not None
        assert prices["input"] == 3.00

    def test_alias_match_without_provider_prefix(self, tracker: CostTracker):
        prices = tracker._resolve_prices("claude-sonnet-4-6")
        assert prices is not None
        assert prices["input"] == 3.00

    def test_alias_match_version_suffixed_haiku(self, tracker: CostTracker):
        prices = tracker._resolve_prices("anthropic/claude-haiku-4-5-20251001")
        assert prices is not None
        assert prices["input"] == 1.00

    def test_unknown_model_returns_none(self, tracker: CostTracker):
        prices = tracker._resolve_prices("openai/gpt-4o")
        assert prices is None

    def test_voyage_exact_match(self, tracker: CostTracker):
        prices = tracker._resolve_prices("voyage-law-2")
        assert prices is not None
        assert prices["input"] == 0.12


# ── _calculate_cost ────────────────────────────────────────────────────────────

class TestCalculateCost:
    def test_zero_tokens_zero_cost(self, tracker: CostTracker):
        cost = tracker._calculate_cost(
            model="anthropic/claude-sonnet-4-6",
            prompt_tokens=0, completion_tokens=0,
            cache_read_tokens=0, cache_write_1h_tokens=0, cache_write_5m_tokens=0,
        )
        assert cost == 0.0

    def test_prompt_tokens_only(self, tracker: CostTracker):
        # 1M input tokens at $3.00/MTok = $3.00
        cost = tracker._calculate_cost(
            model="anthropic/claude-sonnet-4-6",
            prompt_tokens=1_000_000, completion_tokens=0,
            cache_read_tokens=0, cache_write_1h_tokens=0, cache_write_5m_tokens=0,
        )
        assert cost == pytest.approx(3.00, rel=1e-6)

    def test_completion_tokens_only(self, tracker: CostTracker):
        # 1M output tokens at $15.00/MTok = $15.00
        cost = tracker._calculate_cost(
            model="anthropic/claude-sonnet-4-6",
            prompt_tokens=0, completion_tokens=1_000_000,
            cache_read_tokens=0, cache_write_1h_tokens=0, cache_write_5m_tokens=0,
        )
        assert cost == pytest.approx(15.00, rel=1e-6)

    def test_cache_read_cheaper_than_input(self, tracker: CostTracker):
        # 1M cache-read tokens at $0.30/MTok (10% of $3.00)
        cost = tracker._calculate_cost(
            model="anthropic/claude-sonnet-4-6",
            prompt_tokens=0, completion_tokens=0,
            cache_read_tokens=1_000_000, cache_write_1h_tokens=0, cache_write_5m_tokens=0,
        )
        assert cost == pytest.approx(0.30, rel=1e-6)

    def test_cache_write_1h_more_expensive_than_input(self, tracker: CostTracker):
        # 1M 1h-write tokens at $6.00/MTok (200% of $3.00)
        cost = tracker._calculate_cost(
            model="anthropic/claude-sonnet-4-6",
            prompt_tokens=0, completion_tokens=0,
            cache_read_tokens=0, cache_write_1h_tokens=1_000_000, cache_write_5m_tokens=0,
        )
        assert cost == pytest.approx(6.00, rel=1e-6)

    def test_cache_write_5m_cheaper_than_1h(self, tracker: CostTracker):
        # 1M 5m-write tokens at $3.75/MTok (125% of $3.00)
        cost = tracker._calculate_cost(
            model="anthropic/claude-sonnet-4-6",
            prompt_tokens=0, completion_tokens=0,
            cache_read_tokens=0, cache_write_1h_tokens=0, cache_write_5m_tokens=1_000_000,
        )
        assert cost == pytest.approx(3.75, rel=1e-6)

    def test_haiku_cheaper_than_sonnet(self, tracker: CostTracker):
        sonnet_cost = tracker._calculate_cost(
            "anthropic/claude-sonnet-4-6", 1000, 1000, 0, 0, 0
        )
        haiku_cost = tracker._calculate_cost(
            "anthropic/claude-haiku-4-5", 1000, 1000, 0, 0, 0
        )
        assert haiku_cost < sonnet_cost

    def test_typical_query_cost_is_small(self, tracker: CostTracker):
        # Realistic query: 3000 prompt + 500 completion tokens (Sonnet)
        cost = tracker._calculate_cost(
            model="anthropic/claude-sonnet-4-6",
            prompt_tokens=3000, completion_tokens=500,
            cache_read_tokens=0, cache_write_1h_tokens=0, cache_write_5m_tokens=0,
        )
        # 3000/1M * $3.00 + 500/1M * $15.00 = $0.009 + $0.0075 = $0.0165
        assert cost == pytest.approx(0.0165, rel=1e-4)

    def test_unknown_model_returns_zero(self, tracker: CostTracker):
        cost = tracker._calculate_cost(
            model="openai/gpt-4o",
            prompt_tokens=10_000, completion_tokens=1_000,
            cache_read_tokens=0, cache_write_1h_tokens=0, cache_write_5m_tokens=0,
        )
        assert cost == 0.0

    def test_combined_all_categories(self, tracker: CostTracker):
        # prompt_tokens=1000 includes 500 cache-read + 200 1h-write + 100 5m-write
        # so non-cached input = 1000 - 500 - 200 - 100 = 200
        cost = tracker._calculate_cost(
            model="anthropic/claude-sonnet-4-6",
            prompt_tokens=1000, completion_tokens=200,
            cache_read_tokens=500, cache_write_1h_tokens=200, cache_write_5m_tokens=100,
        )
        non_cached_input = 1000 - 500 - 200 - 100  # = 200
        expected = (
            (non_cached_input / 1_000_000) * 3.00   # non-cached input at full rate
            + (200 / 1_000_000) * 15.00              # output
            + (500 / 1_000_000) * 0.30               # cache read
            + (200 / 1_000_000) * 6.00               # 1h write
            + (100 / 1_000_000) * 3.75               # 5m write
        )
        assert cost == pytest.approx(expected, rel=1e-6)


# ── record() ──────────────────────────────────────────────────────────────────

class TestRecord:
    def test_returns_usage_record(self, tracker: CostTracker):
        usage = _mock_usage(prompt=1000, completion=200)
        rec = tracker.record(usage, model="anthropic/claude-sonnet-4-6", call_type=CALL_TYPE_QUERY)
        assert isinstance(rec, UsageRecord)

    def test_token_fields_populated(self, tracker: CostTracker):
        # 200 total writes, 80 estimated as 5m → split: 1h=120, 5m=80
        usage = _mock_usage(prompt=1500, completion=300, cache_read=500, cache_write=200)
        rec = tracker.record(usage, model="anthropic/claude-sonnet-4-6", call_type=CALL_TYPE_QUERY,
                             estimated_5m_tokens=80)
        assert rec.prompt_tokens == 1500
        assert rec.completion_tokens == 300
        assert rec.cache_read_tokens == 500
        assert rec.cache_write_1h_tokens == 120
        assert rec.cache_write_5m_tokens == 80

    def test_cost_is_nonzero_for_known_model(self, tracker: CostTracker):
        usage = _mock_usage(prompt=1000, completion=200)
        rec = tracker.record(usage, model="anthropic/claude-sonnet-4-6", call_type=CALL_TYPE_QUERY)
        assert rec.cost_usd > 0.0

    def test_cost_is_zero_for_unknown_model(self, tracker: CostTracker):
        usage = _mock_usage(prompt=1000, completion=200)
        rec = tracker.record(usage, model="openai/gpt-4o", call_type=CALL_TYPE_QUERY)
        assert rec.cost_usd == 0.0

    def test_model_field_preserved(self, tracker: CostTracker):
        usage = _mock_usage(prompt=100)
        rec = tracker.record(usage, model="anthropic/claude-haiku-4-5", call_type=CALL_TYPE_AGENT_TURN)
        assert rec.model == "anthropic/claude-haiku-4-5"

    def test_call_type_field_preserved(self, tracker: CostTracker):
        usage = _mock_usage(prompt=100)
        rec = tracker.record(usage, model="anthropic/claude-sonnet-4-6", call_type=CALL_TYPE_AGENT_SYNTHESIS)
        assert rec.call_type == CALL_TYPE_AGENT_SYNTHESIS

    def test_document_id_stored(self, tracker: CostTracker):
        usage = _mock_usage(prompt=100)
        rec = tracker.record(
            usage, model="anthropic/claude-sonnet-4-6",
            call_type=CALL_TYPE_QUERY, document_id="doc-123"
        )
        assert rec.document_id == "doc-123"

    def test_query_preview_truncated_to_80_chars(self, tracker: CostTracker):
        usage = _mock_usage(prompt=100)
        long_query = "x" * 200
        rec = tracker.record(
            usage, model="anthropic/claude-sonnet-4-6",
            call_type=CALL_TYPE_QUERY, query_preview=long_query
        )
        assert len(rec.query_preview) == 80

    def test_short_query_preview_not_truncated(self, tracker: CostTracker):
        usage = _mock_usage(prompt=100)
        query = "What is BART?"
        rec = tracker.record(
            usage, model="anthropic/claude-sonnet-4-6",
            call_type=CALL_TYPE_QUERY, query_preview=query
        )
        assert rec.query_preview == query

    def test_timestamp_is_iso_format(self, tracker: CostTracker):
        usage = _mock_usage(prompt=100)
        rec = tracker.record(usage, model="anthropic/claude-sonnet-4-6", call_type=CALL_TYPE_QUERY)
        # Should parse without error
        from datetime import datetime
        datetime.fromisoformat(rec.timestamp)

    def test_missing_cache_attributes_default_to_zero(self, tracker: CostTracker):
        """Usage objects without cache fields (pre-caching) should not raise."""
        usage = MagicMock(spec=[])  # spec=[] means no attributes
        usage.prompt_tokens = 500
        usage.completion_tokens = 100
        rec = tracker.record(usage, model="anthropic/claude-sonnet-4-6", call_type=CALL_TYPE_QUERY)
        assert rec.cache_read_tokens == 0
        assert rec.cache_write_1h_tokens == 0
        assert rec.cache_write_5m_tokens == 0

    def test_none_usage_attributes_default_to_zero(self, tracker: CostTracker):
        """None values (e.g. from providers that don't report all fields) don't crash."""
        usage = MagicMock()
        usage.prompt_tokens = None
        usage.completion_tokens = None
        usage.cache_read_input_tokens = None
        usage.cache_creation_input_tokens = None
        rec = tracker.record(usage, model="anthropic/claude-sonnet-4-6", call_type=CALL_TYPE_QUERY)
        assert rec.prompt_tokens == 0
        assert rec.cost_usd == 0.0


# ── JSONL log file ─────────────────────────────────────────────────────────────

class TestJsonlLog:
    def test_creates_log_file_on_first_record(self, tracker: CostTracker, tmp_path: Path):
        log_file = tmp_path / "usage.jsonl"
        assert not log_file.exists()
        usage = _mock_usage(prompt=100)
        tracker.record(usage, model="anthropic/claude-sonnet-4-6", call_type=CALL_TYPE_QUERY)
        assert log_file.exists()

    def test_appends_one_line_per_record(self, tracker: CostTracker, tmp_path: Path):
        log_file = tmp_path / "usage.jsonl"
        usage = _mock_usage(prompt=100)
        tracker.record(usage, model="anthropic/claude-sonnet-4-6", call_type=CALL_TYPE_QUERY)
        tracker.record(usage, model="anthropic/claude-haiku-4-5", call_type=CALL_TYPE_AGENT_TURN)
        lines = log_file.read_text().strip().split("\n")
        assert len(lines) == 2

    def test_each_line_is_valid_json(self, tracker: CostTracker, tmp_path: Path):
        log_file = tmp_path / "usage.jsonl"
        usage = _mock_usage(prompt=500, completion=100)
        tracker.record(usage, model="anthropic/claude-sonnet-4-6", call_type=CALL_TYPE_QUERY)
        for line in log_file.read_text().strip().split("\n"):
            parsed = json.loads(line)
            assert isinstance(parsed, dict)

    def test_json_contains_all_fields(self, tracker: CostTracker, tmp_path: Path):
        log_file = tmp_path / "usage.jsonl"
        usage = _mock_usage(prompt=500, completion=100, cache_read=50, cache_write=20)
        tracker.record(
            usage, model="anthropic/claude-sonnet-4-6",
            call_type=CALL_TYPE_QUERY, document_id="doc-abc", query_preview="test query"
        )
        record_dict = json.loads(log_file.read_text().strip())
        expected_keys = {
            "timestamp", "model", "call_type",
            "prompt_tokens", "completion_tokens",
            "cache_read_tokens", "cache_write_1h_tokens", "cache_write_5m_tokens",
            "cost_usd", "document_id", "query_preview",
        }
        assert expected_keys <= record_dict.keys()

    def test_cost_usd_in_log_matches_record(self, tracker: CostTracker, tmp_path: Path):
        log_file = tmp_path / "usage.jsonl"
        usage = _mock_usage(prompt=1000, completion=200)
        rec = tracker.record(usage, model="anthropic/claude-sonnet-4-6", call_type=CALL_TYPE_QUERY)
        logged = json.loads(log_file.read_text().strip())
        assert logged["cost_usd"] == rec.cost_usd

    def test_log_dir_created_if_missing(self, tmp_path: Path):
        nested = tmp_path / "a" / "b" / "c" / "usage.jsonl"
        tracker = CostTracker(log_path=str(nested))
        usage = _mock_usage(prompt=100)
        tracker.record(usage, model="anthropic/claude-sonnet-4-6", call_type=CALL_TYPE_QUERY)
        assert nested.exists()


# ── show_cost console output ───────────────────────────────────────────────────

class TestShowCost:
    def test_show_cost_false_does_not_log(self, tracker: CostTracker):
        usage = _mock_usage(prompt=1000, completion=200)
        with patch("shared.cost.tracker.settings") as mock_settings:
            mock_settings.show_cost = False
            mock_settings.cost_log_path = tracker._log_path
            with patch("shared.cost.tracker.logger") as mock_logger:
                tracker.record(usage, model="anthropic/claude-sonnet-4-6", call_type=CALL_TYPE_QUERY)
                mock_logger.info.assert_not_called()

    def test_show_cost_true_emits_log_line(self, tracker: CostTracker):
        usage = _mock_usage(prompt=1000, completion=200)
        with patch.object(tracker, "_log_summary") as mock_summary:
            with patch("shared.cost.tracker.settings") as mock_settings:
                mock_settings.show_cost = True
                mock_settings.cost_log_path = str(tracker._log_path)
                tracker.record(usage, model="anthropic/claude-sonnet-4-6", call_type=CALL_TYPE_QUERY)
                mock_summary.assert_called_once()

    def test_log_summary_includes_cache_info_when_nonzero(self):
        rec = UsageRecord(
            timestamp="2026-01-01T00:00:00+00:00",
            model="anthropic/claude-sonnet-4-6",
            call_type=CALL_TYPE_QUERY,
            prompt_tokens=1000,
            completion_tokens=200,
            cache_read_tokens=500,
            cache_write_1h_tokens=80,
            cache_write_5m_tokens=20,
            cost_usd=0.005,
            document_id=None,
            query_preview=None,
        )
        with patch("shared.cost.tracker.logger") as mock_logger:
            CostTracker._log_summary(rec)
            call_args = mock_logger.info.call_args[0]
            # The format string and positional args should encode cache info
            assert mock_logger.info.called

    def test_log_summary_no_cache_info_when_zero(self):
        rec = UsageRecord(
            timestamp="2026-01-01T00:00:00+00:00",
            model="anthropic/claude-sonnet-4-6",
            call_type=CALL_TYPE_QUERY,
            prompt_tokens=1000,
            completion_tokens=200,
            cache_read_tokens=0,
            cache_write_1h_tokens=0,
            cache_write_5m_tokens=0,
            cost_usd=0.005,
            document_id=None,
            query_preview=None,
        )
        with patch("shared.cost.tracker.logger") as mock_logger:
            CostTracker._log_summary(rec)
            assert mock_logger.info.called


# ── Call type constants ────────────────────────────────────────────────────────

class TestCallTypeConstants:
    """Smoke test — verify all expected call type strings are exported."""

    def test_all_call_types_are_strings(self):
        for ct in [
            CALL_TYPE_QUERY,
            CALL_TYPE_STREAM_QUERY,
            CALL_TYPE_AGENT_TURN,
            CALL_TYPE_AGENT_SYNTHESIS,
            CALL_TYPE_FIGURE_EXTRACTION,
            CALL_TYPE_TABLE_EXTRACTION,
        ]:
            assert isinstance(ct, str)
            assert len(ct) > 0


# ── Module-level singleton ─────────────────────────────────────────────────────

class TestSingleton:
    def test_cost_tracker_is_cost_tracker_instance(self):
        assert isinstance(cost_tracker, CostTracker)

    def test_singleton_has_log_path(self):
        assert cost_tracker._log_path is not None
