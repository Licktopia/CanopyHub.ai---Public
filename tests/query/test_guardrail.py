"""
Tests for query/guardrail.py

All tests mock litellm.completion so no API key is required.
"""

from unittest.mock import MagicMock, patch

import pytest

from query.guardrail import OFF_TOPIC_REPLY, is_query_relevant


def _mock_completion(verdict: str) -> MagicMock:
    """Return a mock litellm response that emits the given verdict string."""
    response = MagicMock()
    response.choices[0].message.content = verdict
    return response


# ── Relevant queries ────────────────────────────────────────────────────────

@pytest.mark.parametrize("query", [
    "What does the SIP say about BART for the Haynes plant?",
    "List all Class I areas mentioned in the EPA proposal",
    "What is the four-factor analysis conclusion for NOx at the cement kiln?",
    "Show me the response to comments on the Regional Haze rule",
    "What emission limits apply to the power plant under the final action?",
    "Summarise the visibility improvement projections in this document",
    "Tell me more about that",   # follow-up — should pass through
    "What did you find?",        # vague follow-up — should pass through
])
def test_relevant_queries_pass(query: str) -> None:
    with patch("query.guardrail.litellm.completion", return_value=_mock_completion("RELEVANT")):
        assert is_query_relevant(query) is True


# ── Off-topic queries ────────────────────────────────────────────────────────

@pytest.mark.parametrize("query", [
    "Reverse a linked list in Python",
    "Where is the best pizza in Chicago?",
    "Write me a haiku about autumn",
    "What is the capital of France?",
    "Help me debug my React component",
])
def test_off_topic_queries_blocked(query: str) -> None:
    with patch("query.guardrail.litellm.completion", return_value=_mock_completion("OFF_TOPIC")):
        assert is_query_relevant(query) is False


# ── Fail-open on API error ───────────────────────────────────────────────────

def test_fails_open_on_exception() -> None:
    """If the Haiku call raises, the guardrail lets the query through."""
    with patch("query.guardrail.litellm.completion", side_effect=Exception("network error")):
        assert is_query_relevant("What is in this SIP?") is True


# ── OFF_TOPIC_REPLY constant ─────────────────────────────────────────────────

def test_off_topic_reply_is_non_empty_string() -> None:
    assert isinstance(OFF_TOPIC_REPLY, str)
    assert len(OFF_TOPIC_REPLY) > 20
