"""
Query relevance guardrail.

Rejects queries that are clearly unrelated to legal document analysis before
the full agent loop runs.  Uses a single lightweight Haiku call (< 100 tokens
in, 1 token out) so the overhead is negligible.

Design:
  - is_query_relevant() calls Haiku with a binary classification prompt.
  - The classifier is intentionally permissive: anything that could plausibly
    relate to legal documents, environmental regulations, or document research
    is allowed through.  We only block things that are obviously off-topic
    (coding puzzles, restaurant suggestions, jokes, etc.).
  - If the Haiku call itself fails for any reason (network error, API key
    missing, etc.) we fail open — the query proceeds rather than blocking a
    legitimate request due to a classifier outage.
"""

import logging
import os
from pathlib import Path

import litellm

from shared.config import settings

_PROMPTS_DIR = Path(__file__).parent / "runtime_prompts"

logger = logging.getLogger(__name__)

OFF_TOPIC_REPLY = (
    "I'm a legal document research assistant specialised in environmental "
    "regulations and State Implementation Plans. I can only help with "
    "questions about documents that have been uploaded to this system."
)

_SYSTEM_PROMPT: str = (_PROMPTS_DIR / "guardrail_system_prompt.txt").read_text(encoding="utf-8").strip()


def is_query_relevant(query: str) -> bool:
    """
    Return True if the query is relevant to legal document analysis.

    Makes a single low-latency Haiku call with a binary classification prompt.
    Fails open on any exception so a classifier outage never blocks real work.

    Args:
        query: The raw user query string.

    Returns:
        True  — query should proceed to the agent loop.
        False — query is clearly off-topic; return OFF_TOPIC_REPLY to the user.
    """
    # Ensure the API key is available to litellm (pydantic-settings loads
    # .env but doesn't export to os.environ; litellm reads from os.environ).
    if settings.anthropic_api_key and not os.environ.get("ANTHROPIC_API_KEY"):
        os.environ["ANTHROPIC_API_KEY"] = settings.anthropic_api_key

    try:
        response = litellm.completion(
            model=settings.model_light,
            messages=[
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": query},
            ],
            max_tokens=5,
            temperature=0,
        )
        verdict = response.choices[0].message.content.strip().upper()
        relevant = "OFF_TOPIC" not in verdict
        if not relevant:
            logger.info("Guardrail blocked off-topic query: %.120s", query)
        return relevant
    except Exception:
        # Fail open — don't block legitimate queries because the classifier had
        # a transient error.
        logger.warning("Guardrail check failed (failing open)", exc_info=True)
        return True
