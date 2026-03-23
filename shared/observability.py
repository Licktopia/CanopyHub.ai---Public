"""
Langfuse observability client and shared tracing helpers.

Provides a lazily-initialised Langfuse singleton for LLM tracing, prompt
inspection, and cost dashboards.  When LANGFUSE_ENABLED=false (the default),
get_langfuse() returns None and all tracing calls in the application are
no-ops — zero overhead, no network calls, no SDK import at module level.

Also provides shared helper functions for converting LLM usage objects into
Langfuse-compatible dicts, used by both the query and ingestion services.

Usage:
    from shared.observability import get_langfuse, build_langfuse_usage

    langfuse = get_langfuse()
    if langfuse:
        trace = langfuse.trace(name="agent_query", ...)
"""

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any, TYPE_CHECKING

from shared.config import settings

if TYPE_CHECKING:
    from langfuse import Langfuse

logger = logging.getLogger(__name__)

_langfuse: "Langfuse | None" = None
_init_attempted: bool = False


def get_langfuse() -> "Langfuse | None":
    """
    Return the Langfuse client singleton, or None if tracing is disabled.

    Lazy initialisation: the Langfuse SDK is imported and the client is
    constructed on first call.  Subsequent calls return the cached instance.
    If initialisation fails (missing keys, network error), logs a warning
    and returns None — tracing degrades gracefully without crashing the app.
    """
    global _langfuse, _init_attempted

    if not settings.langfuse_enabled:
        return None

    if _init_attempted:
        return _langfuse

    _init_attempted = True
    try:
        from langfuse import Langfuse

        _langfuse = Langfuse(
            secret_key=settings.langfuse_secret_key,
            public_key=settings.langfuse_public_key,
            host=settings.langfuse_base_url,
            release=settings.environment,
        )
        logger.info(
            "Langfuse tracing initialised (host=%s, environment=%s)",
            settings.langfuse_base_url,
            settings.environment,
        )
    except Exception as exc:
        logger.warning(
            "Langfuse initialisation failed — tracing disabled: %s", exc
        )
        _langfuse = None

    return _langfuse


def flush_langfuse() -> None:
    """
    Flush any pending Langfuse events.

    Call during application shutdown (FastAPI lifespan) to ensure all
    buffered trace data is sent before the process exits.
    """
    if _langfuse is not None:
        try:
            _langfuse.flush()
        except Exception as exc:
            logger.warning("Langfuse flush failed: %s", exc)


def shutdown_langfuse() -> None:
    """
    Flush and shut down the Langfuse client.

    Call during application shutdown to cleanly release resources.
    """
    global _langfuse, _init_attempted
    if _langfuse is not None:
        try:
            _langfuse.shutdown()
        except Exception as exc:
            logger.warning("Langfuse shutdown failed: %s", exc)
        _langfuse = None
        _init_attempted = False


# ── Shared Langfuse helpers ───────────────────────────────────────────────────
#
# Used by both query (llm.py) and ingestion (figure_extractor, entity_extractor,
# pdf_parser, excel_parser) to convert LLM usage objects into Langfuse dicts.


@dataclass
class AnthropicUsageAdapter:
    """Adapts Anthropic SDK usage fields to the attribute names used by LiteLLM.

    The Anthropic SDK returns input_tokens/output_tokens; LiteLLM and our
    helpers expect prompt_tokens/completion_tokens.  Cache fields use the
    same names in both SDKs so they pass through unchanged.

    Also used by build_langfuse_usage() and build_cache_metadata() below,
    since both expect LiteLLM-style attribute names.
    """

    prompt_tokens: int
    completion_tokens: int
    cache_read_input_tokens: int
    cache_creation_input_tokens: int


def langfuse_model_name(model: str) -> str:
    """Strip LiteLLM provider prefix so Langfuse matches its pricing table.

    LiteLLM uses 'anthropic/claude-haiku-4-5-20251001' but Langfuse expects
    'claude-haiku-4-5-20251001' to look up per-token pricing.
    """
    for prefix in ("anthropic/", "openai/", "google/"):
        if model.startswith(prefix):
            return model[len(prefix):]
    return model


def build_langfuse_usage(usage: Any) -> dict | None:
    """Convert a LiteLLM (or AnthropicUsageAdapter) usage object to Langfuse usage_details dict.

    Langfuse interprets 'input' as non-cached input and adds cache tokens on top
    for its display totals.  LiteLLM's prompt_tokens includes cache reads + writes,
    so we subtract them to avoid double-counting in Langfuse's UI.

    Returns None if usage is falsy.
    """
    if not usage:
        return None
    prompt_tokens = getattr(usage, "prompt_tokens", 0) or 0
    completion_tokens = getattr(usage, "completion_tokens", 0) or 0
    cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
    cache_write = getattr(usage, "cache_creation_input_tokens", 0) or 0

    # Langfuse adds input + cache tokens for its display total, so pass
    # only the non-cached portion as 'input' to avoid double-counting.
    non_cached_input = max(0, prompt_tokens - cache_read - cache_write)

    result: dict[str, int] = {}
    if non_cached_input:
        result["input"] = non_cached_input
    if completion_tokens:
        result["output"] = completion_tokens
    total = non_cached_input + completion_tokens + cache_read + cache_write
    if total:
        result["total"] = total
    if cache_read:
        result["cache_read_input_tokens"] = cache_read
    if cache_write:
        result["cache_creation_input_tokens"] = cache_write
    return result or None


def build_langfuse_cost(usage: Any, model: str, cache_write_1h: bool = False) -> dict | None:
    """Calculate cost_details dict for Langfuse generation spans.

    Langfuse SDK v4 does not auto-calculate cost from usage_details and model
    pricing — cost must be passed explicitly via `cost_details`.  Uses the same
    price table as the cost tracker (per-million-token pricing).

    Args:
        cache_write_1h: When True, uses the 1-hour cache write rate (synthesis
                        calls with system_only_cache=True). Default uses the
                        cheaper 5-min rate.

    Returns None if usage is falsy or the model is not in the price table.
    """
    if not usage:
        return None

    # Import price table and aliases from cost tracker
    from shared.cost.tracker import _PRICE_TABLE, _MODEL_ALIASES

    # Resolve model to canonical key
    canonical = model
    if canonical in _MODEL_ALIASES:
        canonical = _MODEL_ALIASES[canonical]
    # Also try with anthropic/ prefix stripped
    stripped = langfuse_model_name(model)
    if canonical not in _PRICE_TABLE and stripped in _MODEL_ALIASES:
        canonical = _MODEL_ALIASES[stripped]
    if canonical not in _PRICE_TABLE:
        return None

    prices = _PRICE_TABLE[canonical]
    prompt_tokens = getattr(usage, "prompt_tokens", 0) or 0
    completion_tokens = getattr(usage, "completion_tokens", 0) or 0
    cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
    cache_write = getattr(usage, "cache_creation_input_tokens", 0) or 0

    # Non-cached input tokens: prompt_tokens includes cache_read in Anthropic's
    # billing, but LiteLLM sometimes reports prompt_tokens=0 for fully-cached
    # requests.  Clamp to zero to avoid negative cost.
    non_cached_input = max(0, prompt_tokens - cache_read - cache_write)
    input_cost = non_cached_input * prices["input"] / 1_000_000
    output_cost = completion_tokens * prices["output"] / 1_000_000
    cache_read_cost = cache_read * prices["cache_read"] / 1_000_000
    cache_write_rate = prices["cache_write_1h"] if cache_write_1h else prices["cache_write_5m"]
    cache_write_cost = cache_write * cache_write_rate / 1_000_000
    total_cost = input_cost + output_cost + cache_read_cost + cache_write_cost

    return {
        "input": round(input_cost, 8),
        "output": round(output_cost, 8),
        "total": round(total_cost, 8),
    }


def build_cache_metadata(usage: Any) -> dict:
    """Extract cache hit/miss metadata from a usage object.

    Returns a dict suitable for merging into a Langfuse generation's metadata,
    providing at-a-glance cache effectiveness for each LLM call.
    """
    if not usage:
        return {}
    cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
    cache_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
    prompt_tokens = getattr(usage, "prompt_tokens", 0) or 0

    cache_hit_rate = cache_read / prompt_tokens if prompt_tokens > 0 else 0.0

    return {
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "cache_hit_rate": round(cache_hit_rate, 3),
        "cache_hit": cache_read > 0,
    }


# ── Langfuse REST API fetch helpers ──────────────────────────────────────────
#
# The Langfuse SDK v4 is write-only — no methods to read trace data back.
# We hit the REST API directly to fetch observations for the dashboard.


def _parse_iso(ts: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp, returning None on failure."""
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


def _truncate(value: Any, max_len: int = 500) -> tuple[str | None, bool]:
    """Truncate a value to a string preview, returning (preview, has_more)."""
    if value is None:
        return None, False
    import json
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, indent=2, default=str)
        except (TypeError, ValueError):
            text = str(value)
    if len(text) <= max_len:
        return text, False
    return text[:max_len] + "…", True


def _build_observation_tree(observations: list[dict]) -> list[dict]:
    """Convert a flat list of Langfuse observations into a nested tree.

    Each observation gets a ``children`` list.  Roots (parentObservationId
    is None) appear at the top level, sorted by startTime.
    """
    nodes: dict[str, dict] = {}
    for obs in observations:
        start = _parse_iso(obs.get("startTime"))
        end = _parse_iso(obs.get("endTime"))
        duration_ms = None
        if start and end:
            duration_ms = round((end - start).total_seconds() * 1000)

        # Extract usage details — Langfuse returns different shapes depending
        # on SDK version and observation type.
        raw_usage = obs.get("usage") or {}
        # usageDetails has the detailed token breakdown in newer Langfuse
        usage_details = obs.get("usageDetails") or {}
        # costDetails has the per-category costs
        cost_details = obs.get("costDetails") or {}

        input_preview, has_full_input = _truncate(obs.get("input"))
        output_preview, has_full_output = _truncate(obs.get("output"))

        node: dict[str, Any] = {
            "id": obs.get("id", ""),
            "parent_id": obs.get("parentObservationId"),
            "type": obs.get("type", "SPAN"),
            "name": obs.get("name", ""),
            "start_time": obs.get("startTime"),
            "end_time": obs.get("endTime"),
            "duration_ms": duration_ms,
            "model": obs.get("model"),
            "level": obs.get("level", "DEFAULT"),
            "status_message": obs.get("statusMessage"),
            "metadata": obs.get("metadata") or {},
            "input_preview": input_preview,
            "output_preview": output_preview,
            "has_full_input": has_full_input,
            "has_full_output": has_full_output,
            "usage": None,
            "children": [],
        }

        # Build usage block for generations
        if obs.get("type") == "GENERATION":
            logger.warning(
                "LANGFUSE_DEBUG observation %s usage=%r usageDetails=%r costDetails=%r calculatedTotalCost=%r",
                obs.get("id"), raw_usage, usage_details, cost_details,
                obs.get("calculatedTotalCost"),
            )
            input_tokens = (
                usage_details.get("input")
                or usage_details.get("promptTokens")
                or raw_usage.get("input")
                or raw_usage.get("promptTokens")
                or 0
            )
            output_tokens = (
                usage_details.get("output")
                or usage_details.get("completionTokens")
                or raw_usage.get("output")
                or raw_usage.get("completionTokens")
                or 0
            )
            cache_read = (
                usage_details.get("cache_read_input_tokens")
                or usage_details.get("cacheReadInputTokens")
                or 0
            )
            cache_write = (
                usage_details.get("cache_creation_input_tokens")
                or usage_details.get("cacheCreationInputTokens")
                or 0
            )
            total_cost = (
                cost_details.get("total")
                or obs.get("calculatedTotalCost")
                or obs.get("totalCost")
                or 0
            )
            input_cost = cost_details.get("input", 0)
            output_cost = cost_details.get("output", 0)

            node["usage"] = {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "total_tokens": input_tokens + output_tokens,
                "cache_read_tokens": cache_read,
                "cache_write_tokens": cache_write,
                "input_cost": input_cost,
                "output_cost": output_cost,
                "total_cost": total_cost,
            }

        nodes[node["id"]] = node

    # Build tree
    roots: list[dict] = []
    for node in nodes.values():
        parent_id = node["parent_id"]
        if parent_id and parent_id in nodes:
            nodes[parent_id]["children"].append(node)
        else:
            roots.append(node)

    # Sort children and roots by start_time
    def sort_key(n: dict) -> str:
        return n.get("start_time") or ""

    roots.sort(key=sort_key)
    for node in nodes.values():
        node["children"].sort(key=sort_key)

    return roots


async def fetch_langfuse_trace(trace_id: str) -> dict | None:
    """Fetch a trace with its observations from the Langfuse Cloud REST API.

    Returns the structured observation tree, or None if Langfuse is
    disabled or the request fails.
    """
    if not settings.langfuse_enabled:
        return None
    if not settings.langfuse_public_key or not settings.langfuse_secret_key:
        return None

    import httpx

    base = settings.langfuse_base_url.rstrip("/")
    url = f"{base}/api/public/traces/{trace_id}"

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                url,
                auth=(settings.langfuse_public_key, settings.langfuse_secret_key),
            )
            if resp.status_code == 404:
                logger.info("Langfuse trace %s not found", trace_id)
                return None
            resp.raise_for_status()
            data = resp.json()
    except httpx.HTTPStatusError as exc:
        logger.warning(
            "Langfuse API returned %s for trace %s: %s",
            exc.response.status_code, trace_id, exc,
        )
        return None
    except Exception as exc:
        logger.warning("Langfuse API request failed for trace %s: %s", trace_id, exc)
        return None

    observations = data.get("observations", [])
    tree = _build_observation_tree(observations)
    return {"observations": tree}


async def fetch_langfuse_observation(observation_id: str) -> dict | None:
    """Fetch full input/output for a single Langfuse observation.

    Used for the "Show full" drill-down on long inputs/outputs.
    """
    if not settings.langfuse_enabled:
        return None
    if not settings.langfuse_public_key or not settings.langfuse_secret_key:
        return None

    import httpx

    base = settings.langfuse_base_url.rstrip("/")
    url = f"{base}/api/public/observations/{observation_id}"

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                url,
                auth=(settings.langfuse_public_key, settings.langfuse_secret_key),
            )
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:
        logger.warning(
            "Langfuse observation fetch failed for %s: %s", observation_id, exc,
        )
        return None

    return {
        "id": data.get("id"),
        "input": data.get("input"),
        "output": data.get("output"),
    }
