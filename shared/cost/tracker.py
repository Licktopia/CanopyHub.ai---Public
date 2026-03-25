"""
LLM API cost tracker.

Records token usage and cost from every LiteLLM API call to a JSONL log file
so that spending is visible and the impact of optimisations (prompt caching,
model tier changes, chunk count tuning) can be measured over time.

Design:
  - UsageRecord: dataclass capturing one API call's token counts and cost.
  - CostTracker:  appends UsageRecord instances to data/logs/usage.jsonl.
                  When settings.show_cost is True, also prints a one-line
                  summary per call to the server log.
  - cost_tracker: module-level singleton — import and call .record() anywhere.

Usage:
    from app.cost import cost_tracker

    # After any litellm.completion() call:
    cost_tracker.record(
        response.usage,
        model="anthropic/claude-sonnet-4-6",
        call_type="query",
        document_id=request.document_id,
        query_preview=request.query,
    )

Billing formula (Anthropic with prompt caching):
  cost = (prompt_tokens / 1M) * input_price
       + (cache_read_tokens / 1M) * cache_read_price
       + (cache_write_tokens / 1M) * cache_write_price
       + (completion_tokens / 1M) * output_price

  Where prompt_tokens is the standard (non-cached) input token count as
  reported by LiteLLM. cache_read_tokens and cache_write_tokens are zero
  until prompt caching is enabled (Strategy 1 of the Cost Control Plan).
"""

import json
import logging
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from shared.config import settings

# CloudWatch client — imported lazily to avoid boto3 import cost when not used.
_cw_client = None


def _get_cw_client():
    global _cw_client
    if _cw_client is None:
        import boto3
        _cw_client = boto3.client("logs", region_name="us-east-1")
    return _cw_client

logger = logging.getLogger(__name__)


# ── Price table ────────────────────────────────────────────────────────────────

# Cost per million tokens for each model, by billing category.
# Prices verified 2026-02-26 against https://www.anthropic.com/pricing
# and https://platform.claude.com/docs/en/about-claude/pricing
#   Voyage AI: https://www.voyageai.com  (Phase 4)
#
# Prompt caching rates (Anthropic, two TTL options):
#   cache_read:        ~10%  of input price  (served from cache, either TTL)
#   cache_write (5m):  ~125% of input price  (5-minute ephemeral write)
#   cache_write (1h):  ~200% of input price  (1-hour ephemeral write)
#
# This application mixes TTLs per call: the system prompt and tool definitions
# use 1h; tool results and conversation prefix use 5m. The Anthropic API
# returns a single cache_creation_input_tokens field with no TTL breakdown,
# so LiteLLMClient estimates the split before each call and passes it to
# record() via the estimated_5m_tokens parameter.
_PRICE_TABLE: dict[str, dict[str, float]] = {
    "anthropic/claude-sonnet-4-6": {
        "input": 3.00,
        "output": 15.00,
        "cache_read": 0.30,
        "cache_write_1h": 6.00,   # 200% of $3.00
        "cache_write_5m": 3.75,   # 125% of $3.00
    },
    "anthropic/claude-haiku-4-5": {
        "input": 1.00,
        "output": 5.00,
        "cache_read": 0.10,
        "cache_write_1h": 2.00,   # 200% of $1.00
        "cache_write_5m": 1.25,   # 125% of $1.00
    },
    # Voyage AI — Phase 4. No cache pricing (Voyage does not support prompt caching).
    # voyage-law-2 is priced per input token only; output is not separately billed.
    "voyage-law-2": {
        "input": 0.12,
        "output": 0.0,
        "cache_read": 0.0,
        "cache_write_1h": 0.0,
        "cache_write_5m": 0.0,
    },
    # rerank-2.5 is priced per token ($0.05/1M tokens). First 200M tokens free.
    # Track reranker calls separately if per-call cost reporting is needed.
}

# Alias table: maps model ID variants to canonical price table keys.
# LiteLLM may return a version-suffixed model name in response metadata
# even when the call used the non-suffixed settings string.
_MODEL_ALIASES: dict[str, str] = {
    "claude-sonnet-4-6": "anthropic/claude-sonnet-4-6",
    "claude-haiku-4-5": "anthropic/claude-haiku-4-5",
    # Version-suffixed forms (Anthropic sometimes returns these in response metadata)
    "anthropic/claude-haiku-4-5-20251001": "anthropic/claude-haiku-4-5",
    "claude-haiku-4-5-20251001": "anthropic/claude-haiku-4-5",
}


# ── UsageRecord ────────────────────────────────────────────────────────────────

@dataclass
class UsageRecord:
    """
    One LLM API call's token usage and cost.

    Stored as a JSON object in data/logs/usage.jsonl (one record per line).
    All token counts come directly from the provider response — zero when
    a category is not applicable (e.g. cache fields before caching is enabled).
    """
    timestamp: str               # ISO 8601 UTC — when the call completed
    model: str                   # Full model string, e.g. "anthropic/claude-sonnet-4-6"
    call_type: str               # One of the CALL_TYPE_* constants below
    prompt_tokens: int           # Standard (non-cached) input tokens, billed at full rate
    completion_tokens: int       # Output tokens
    cache_read_tokens: int       # Input tokens served from cache (~10% of input rate)
    cache_write_1h_tokens: int   # Tokens written to cache at 1h TTL (~200% of input rate)
    cache_write_5m_tokens: int   # Tokens written to cache at 5m TTL (~125% of input rate)
    cost_usd: float              # Calculated total cost for this call
    document_id: str | None      # Scope context — which document was being queried/ingested
    query_preview: str | None    # First 80 chars of the user query (None for ingestion calls)


# Call type constants — used as the call_type field in UsageRecord.
CALL_TYPE_QUERY = "query"
CALL_TYPE_STREAM_QUERY = "stream_query"
CALL_TYPE_AGENT_TURN = "agent_turn"
CALL_TYPE_AGENT_SYNTHESIS = "agent_synthesis"
CALL_TYPE_FIGURE_EXTRACTION = "figure_extraction"
CALL_TYPE_TABLE_EXTRACTION = "table_extraction"
CALL_TYPE_ENTITY_EXTRACTION = "entity_extraction"
CALL_TYPE_TOC_EXTRACTION = "toc_extraction"
CALL_TYPE_ABBREVIATION_EXTRACTION = "abbreviation_extraction"
CALL_TYPE_CITATION_EXTRACTION = "citation_extraction"
CALL_TYPE_OCR_TRANSCRIPTION = "ocr_transcription"


# ── CostTracker ────────────────────────────────────────────────────────────────

class CostTracker:
    """
    Records LLM API usage and cost to a JSONL log file.

    One UsageRecord is appended per API call. When settings.show_cost is True,
    a one-line summary is also emitted via the logger at INFO level after each
    call — visible in the server console without reading the log file.

    The log file is append-only and human-readable. Use app/cost/stats.py
    (python -m app.cost.stats) for aggregated cost reporting.

    Construct once at module level and import the singleton:
        from app.cost import cost_tracker
    """

    def __init__(self, log_path: str | None = None) -> None:
        """
        Args:
            log_path: Override for the JSONL log path. Defaults to
                      settings.cost_log_path. Pass a custom path in tests
                      to avoid writing to the real log file.
        """
        self._log_path = Path(log_path or settings.cost_log_path)
        self._log_path.parent.mkdir(parents=True, exist_ok=True)

    def record(
        self,
        usage: Any,
        model: str,
        call_type: str,
        document_id: str | None = None,
        query_preview: str | None = None,
        estimated_5m_tokens: int = 0,
    ) -> UsageRecord:
        """
        Record usage from a LiteLLM response.usage object.

        Extracts token counts from the usage object, calculates cost using
        the price table, appends a UsageRecord to the JSONL log, and
        optionally emits a console summary when settings.show_cost is True.

        The usage object is duck-typed: any object with prompt_tokens and
        completion_tokens attributes works. Missing attributes default to 0.

        The Anthropic API returns a single cache_creation_input_tokens value
        with no TTL breakdown. The caller must pass estimated_5m_tokens so
        the tracker can split writes into their correct billing buckets:
          cache_write_5m = min(total_writes, estimated_5m_tokens)
          cache_write_1h = total_writes - cache_write_5m

        Args:
            usage:              LiteLLM response.usage object from any completion call.
            model:              Full model identifier (e.g. "anthropic/claude-sonnet-4-6").
                                Must match a price table entry or alias for cost to be
                                calculated; unknown models record cost_usd=0.0.
            call_type:          One of the CALL_TYPE_* constants in this module.
            document_id:        Optional document scope for cost attribution.
            query_preview:      Optional query text — truncated to 80 chars.
            estimated_5m_tokens: Estimated number of tokens in the 5m cache region
                                for this call. Computed by LiteLLMClient from the
                                annotated message list before the API call.

        Returns:
            The UsageRecord that was written to the log.
        """
        prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
        completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
        cache_read_tokens = int(getattr(usage, "cache_read_input_tokens", 0) or 0)

        total_write_tokens = int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
        cache_write_5m_tokens = min(total_write_tokens, max(0, estimated_5m_tokens))
        cache_write_1h_tokens = total_write_tokens - cache_write_5m_tokens

        cost = self._calculate_cost(
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_write_1h_tokens=cache_write_1h_tokens,
            cache_write_5m_tokens=cache_write_5m_tokens,
        )

        rec = UsageRecord(
            timestamp=datetime.now(timezone.utc).isoformat(),
            model=model,
            call_type=call_type,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_write_1h_tokens=cache_write_1h_tokens,
            cache_write_5m_tokens=cache_write_5m_tokens,
            cost_usd=cost,
            document_id=document_id,
            query_preview=query_preview[:80] if query_preview else None,
        )

        self._append(rec)

        if settings.show_cost:
            self._log_summary(rec)

        return rec

    # ── Private helpers ────────────────────────────────────────────────────────

    def _calculate_cost(
        self,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        cache_read_tokens: int,
        cache_write_1h_tokens: int,
        cache_write_5m_tokens: int,
    ) -> float:
        """
        Calculate cost in USD for a single API call.

        Resolves the model string to a price table entry (exact match first,
        then aliases, then substring match as a last resort). Returns 0.0 if
        no price entry is found — the record is still written, just with
        cost_usd=0.0 and a debug log note.

        LiteLLM's prompt_tokens includes ALL input tokens (cached + non-cached).
        Cache reads and writes are billed at their own rates, so we must subtract
        them from prompt_tokens to get the non-cached input count.
        """
        prices = self._resolve_prices(model)
        if prices is None:
            logger.debug(
                "CostTracker: no price entry for model %r — recording cost as 0.0",
                model,
            )
            return 0.0

        # prompt_tokens from LiteLLM includes cache_read + cache_write tokens.
        # Subtract them to get the non-cached input tokens billed at full rate.
        non_cached_input = max(0, prompt_tokens - cache_read_tokens - cache_write_5m_tokens - cache_write_1h_tokens)

        cost = (
            (non_cached_input / 1_000_000) * prices["input"]
            + (completion_tokens / 1_000_000) * prices["output"]
            + (cache_read_tokens / 1_000_000) * prices["cache_read"]
            + (cache_write_1h_tokens / 1_000_000) * prices["cache_write_1h"]
            + (cache_write_5m_tokens / 1_000_000) * prices["cache_write_5m"]
        )
        return round(cost, 8)

    def _resolve_prices(self, model: str) -> dict[str, float] | None:
        """
        Look up price entry for a model string.

        Resolution order:
          1. Exact match in _PRICE_TABLE
          2. Alias lookup in _MODEL_ALIASES → exact match
          3. Substring match (model string contains a table key, or vice versa)
          4. None — caller handles unknown models
        """
        if model in _PRICE_TABLE:
            return _PRICE_TABLE[model]

        canonical = _MODEL_ALIASES.get(model)
        if canonical and canonical in _PRICE_TABLE:
            return _PRICE_TABLE[canonical]

        # Substring match as a last resort — handles version-suffix variants
        # not explicitly listed in _MODEL_ALIASES.
        for key in _PRICE_TABLE:
            if key in model or model in key:
                return _PRICE_TABLE[key]

        return None

    def _append(self, rec: UsageRecord) -> None:
        """
        Append one UsageRecord as a JSON line to the log file.

        Uses append mode so the file grows incrementally and is never
        overwritten. When settings.cloudwatch_cost_log_group is set, the
        record is also sent to CloudWatch Logs (stream: "usage/{date}").
        Errors are logged but not re-raised — a logging failure should never
        crash an active query.
        """
        try:
            with self._log_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(asdict(rec)) + "\n")
        except OSError as exc:
            logger.error("CostTracker: failed to write usage record — %s", exc)

        if settings.cloudwatch_cost_log_group:
            self._send_to_cloudwatch(rec)

    def _send_to_cloudwatch(self, rec: UsageRecord) -> None:
        """
        Send a UsageRecord to CloudWatch Logs.

        Log group:   settings.cloudwatch_cost_log_group
        Log stream:  "usage/{YYYY-MM-DD}" (one stream per day, created on demand)

        Uses a sequence token cache so repeated calls in the same process stay
        in order. Errors are caught and logged — CloudWatch unavailability must
        never crash a query.
        """
        try:
            cw = _get_cw_client()
            stream_name = "usage/" + rec.timestamp[:10]  # YYYY-MM-DD
            group = settings.cloudwatch_cost_log_group

            # Ensure the log stream exists (idempotent — ResourceAlreadyExistsException is fine).
            try:
                cw.create_log_stream(logGroupName=group, logStreamName=stream_name)
            except cw.exceptions.ResourceAlreadyExistsException:
                pass

            cw.put_log_events(
                logGroupName=group,
                logStreamName=stream_name,
                logEvents=[{
                    "timestamp": int(datetime.fromisoformat(rec.timestamp).timestamp() * 1000),
                    "message": json.dumps(asdict(rec)),
                }],
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("CostTracker: CloudWatch put_log_events failed — %s", exc)

    @staticmethod
    def _log_summary(rec: UsageRecord) -> None:
        """
        Emit a one-line cost summary to the server log.

        Only called when settings.show_cost is True. Includes cache token
        counts when non-zero so it's immediately clear whether caching is
        active and how much is being saved.
        """
        cache_info = ""
        if rec.cache_read_tokens or rec.cache_write_1h_tokens or rec.cache_write_5m_tokens:
            cache_info = (
                f" [cache write_1h={rec.cache_write_1h_tokens:,} "
                f"write_5m={rec.cache_write_5m_tokens:,} "
                f"read={rec.cache_read_tokens:,}]"
            )
        logger.info(
            "COST | %-20s | %-40s | in=%6d out=%5d%s | $%.6f",
            rec.call_type,
            rec.model,
            rec.prompt_tokens,
            rec.completion_tokens,
            cache_info,
            rec.cost_usd,
        )


# ── Module-level singleton ─────────────────────────────────────────────────────

# Import this everywhere instead of constructing a new CostTracker per call.
# Constructed once at import time using settings.cost_log_path.
cost_tracker = CostTracker()
