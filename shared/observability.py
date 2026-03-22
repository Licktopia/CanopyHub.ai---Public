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
    """Convert a LiteLLM (or AnthropicUsageAdapter) usage object to Langfuse v2 dict.

    Returns None if usage is falsy.  Works with any object that has
    prompt_tokens, completion_tokens, total_tokens, cache_read_input_tokens,
    and cache_creation_input_tokens attributes.
    """
    if not usage:
        return None
    result: dict[str, int] = {}
    if hasattr(usage, "prompt_tokens") and usage.prompt_tokens:
        result["input"] = usage.prompt_tokens
    if hasattr(usage, "completion_tokens") and usage.completion_tokens:
        result["output"] = usage.completion_tokens
    if hasattr(usage, "total_tokens") and usage.total_tokens:
        result["total"] = usage.total_tokens
    cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
    cache_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
    if cache_read:
        result["cache_read_input_tokens"] = cache_read
    if cache_write:
        result["cache_creation_input_tokens"] = cache_write
    return result or None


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
