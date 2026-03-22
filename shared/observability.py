"""
Langfuse observability client.

Provides a lazily-initialised Langfuse singleton for LLM tracing, prompt
inspection, and cost dashboards.  When LANGFUSE_ENABLED=false (the default),
get_langfuse() returns None and all tracing calls in the application are
no-ops — zero overhead, no network calls, no SDK import at module level.

Usage:
    from shared.observability import get_langfuse

    langfuse = get_langfuse()
    if langfuse:
        trace = langfuse.trace(name="agent_query", ...)

The module also provides lightweight helper functions that handle the
None-guard internally so callers don't need to check at every call site.
"""

import logging
from typing import TYPE_CHECKING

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
            # Flush events asynchronously — don't block the request path.
            # Events are batched and sent in background threads.
            enabled=True,
            # Environment label — use separate Langfuse projects (API keys) for
            # true data isolation between dev and prod. This release tag provides
            # an additional filter dimension within the Langfuse UI.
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
