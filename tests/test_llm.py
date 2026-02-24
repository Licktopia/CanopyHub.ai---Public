"""
Tests for app/query/llm.py

All tests are unit tests — litellm.completion is mocked so no API calls
are made. Tests cover:
  - LiteLLMClient construction (model tier setup, API key env var)
  - query(): correct model selection, message format, response parsing,
    None-content guard, unknown tier error
  - stream_query(): token yielding, None delta skipping, model selection
  - get_llm_client(): factory returns LiteLLMClient
  - Custom model overrides via constructor arguments
"""

import os
from collections.abc import Iterator
from unittest.mock import MagicMock, patch

import pytest

from app.query.llm import BaseLLM, LiteLLMClient, get_llm_client


# ── Mock helpers ───────────────────────────────────────────────────────────────

def _mock_response(content: str) -> MagicMock:
    """Build a mock litellm non-streaming completion response."""
    resp = MagicMock()
    resp.choices = [MagicMock()]
    resp.choices[0].message.content = content
    return resp


def _mock_chunk(content: str | None) -> MagicMock:
    """Build a mock litellm streaming chunk."""
    chunk = MagicMock()
    chunk.choices = [MagicMock()]
    chunk.choices[0].delta.content = content
    return chunk


# ── Factory ────────────────────────────────────────────────────────────────────

class TestGetLlmClient:
    def test_returns_litellm_client(self):
        client = get_llm_client()
        assert isinstance(client, LiteLLMClient)

    def test_returns_base_llm_subclass(self):
        client = get_llm_client()
        assert isinstance(client, BaseLLM)


# ── Construction ───────────────────────────────────────────────────────────────

class TestLiteLLMClientConstruction:
    def test_default_model_tiers_come_from_settings(self):
        from app.config import settings
        client = LiteLLMClient()
        assert client._models["heavy"] == settings.model_heavy
        assert client._models["light"] == settings.model_light

    def test_custom_heavy_model_override(self):
        client = LiteLLMClient(heavy_model="openai/gpt-4o")
        assert client._models["heavy"] == "openai/gpt-4o"

    def test_custom_light_model_override(self):
        client = LiteLLMClient(light_model="openai/gpt-4o-mini")
        assert client._models["light"] == "openai/gpt-4o-mini"

    def test_both_model_overrides(self):
        client = LiteLLMClient(heavy_model="openai/gpt-4o", light_model="openai/gpt-4o-mini")
        assert client._models["heavy"] == "openai/gpt-4o"
        assert client._models["light"] == "openai/gpt-4o-mini"

    def test_api_key_set_in_os_environ(self):
        """LiteLLM reads ANTHROPIC_API_KEY from os.environ; constructor sets it."""
        with patch("app.query.llm.settings") as mock_settings:
            mock_settings.anthropic_api_key = "sk-test-key"
            mock_settings.model_heavy = "anthropic/claude-sonnet-4-6"
            mock_settings.model_light = "anthropic/claude-haiku-4-5"
            LiteLLMClient()
        assert os.environ.get("ANTHROPIC_API_KEY") == "sk-test-key"

    def test_empty_api_key_not_set_in_environ(self):
        """An empty key (not configured) should not overwrite a real key."""
        original = os.environ.get("ANTHROPIC_API_KEY", "")
        try:
            os.environ["ANTHROPIC_API_KEY"] = "real-key"
            with patch("app.query.llm.settings") as mock_settings:
                mock_settings.anthropic_api_key = ""  # not configured
                mock_settings.model_heavy = "anthropic/claude-sonnet-4-6"
                mock_settings.model_light = "anthropic/claude-haiku-4-5"
                LiteLLMClient()
            # Should not have been overwritten
            assert os.environ["ANTHROPIC_API_KEY"] == "real-key"
        finally:
            if original:
                os.environ["ANTHROPIC_API_KEY"] = original
            elif "ANTHROPIC_API_KEY" in os.environ:
                del os.environ["ANTHROPIC_API_KEY"]


# ── get_model_name ─────────────────────────────────────────────────────────────────

class TestGetModelName:
    def test_heavy_tier_returns_heavy_model(self):
        client = LiteLLMClient(heavy_model="anthropic/claude-sonnet-4-6")
        assert client.get_model_name("heavy") == "anthropic/claude-sonnet-4-6"

    def test_light_tier_returns_light_model(self):
        client = LiteLLMClient(light_model="anthropic/claude-haiku-4-5")
        assert client.get_model_name("light") == "anthropic/claude-haiku-4-5"

    def test_default_tier_is_heavy(self):
        client = LiteLLMClient(heavy_model="anthropic/claude-sonnet-4-6")
        assert client.get_model_name() == "anthropic/claude-sonnet-4-6"

    def test_unknown_tier_raises_value_error(self):
        client = LiteLLMClient()
        with pytest.raises(ValueError, match="Unknown model tier"):
            client.get_model_name("medium")

    def test_error_message_shows_tier_name(self):
        client = LiteLLMClient()
        with pytest.raises(ValueError, match="'extreme'"):
            client.get_model_name("extreme")


# ── query() ────────────────────────────────────────────────────────────────────

class TestQuery:
    @patch("app.query.llm.litellm.completion")
    def test_returns_response_content(self, mock_completion):
        mock_completion.return_value = _mock_response("The BART limit is 0.1 lb/MMBtu.")
        client = LiteLLMClient()
        result = client.query("system text", "user text")
        assert result == "The BART limit is 0.1 lb/MMBtu."

    @patch("app.query.llm.litellm.completion")
    def test_passes_system_and_user_messages(self, mock_completion):
        mock_completion.return_value = _mock_response("answer")
        client = LiteLLMClient()
        client.query("SYS", "USR")

        call_kwargs = mock_completion.call_args
        messages = call_kwargs[1]["messages"] if call_kwargs[1] else call_kwargs[0][1]
        assert messages[0] == {"role": "system", "content": "SYS"}
        assert messages[1] == {"role": "user", "content": "USR"}

    @patch("app.query.llm.litellm.completion")
    def test_default_tier_uses_heavy_model(self, mock_completion):
        mock_completion.return_value = _mock_response("answer")
        client = LiteLLMClient(heavy_model="anthropic/claude-sonnet-4-6")
        client.query("sys", "usr")

        call_kwargs = mock_completion.call_args
        model = call_kwargs[1]["model"] if call_kwargs[1] else call_kwargs[0][0]
        assert model == "anthropic/claude-sonnet-4-6"

    @patch("app.query.llm.litellm.completion")
    def test_light_tier_uses_light_model(self, mock_completion):
        mock_completion.return_value = _mock_response("answer")
        client = LiteLLMClient(
            heavy_model="anthropic/claude-sonnet-4-6",
            light_model="anthropic/claude-haiku-4-5",
        )
        client.query("sys", "usr", model_tier="light")

        call_kwargs = mock_completion.call_args
        model = call_kwargs[1]["model"] if call_kwargs[1] else call_kwargs[0][0]
        assert model == "anthropic/claude-haiku-4-5"

    @patch("app.query.llm.litellm.completion")
    def test_none_content_returns_empty_string(self, mock_completion):
        """Provider returning None content (shouldn't happen, but guard exists)."""
        resp = MagicMock()
        resp.choices = [MagicMock()]
        resp.choices[0].message.content = None
        mock_completion.return_value = resp

        client = LiteLLMClient()
        result = client.query("sys", "usr")
        assert result == ""

    def test_unknown_tier_raises_value_error(self):
        client = LiteLLMClient()
        with pytest.raises(ValueError, match="Unknown model tier"):
            client.query("sys", "usr", model_tier="turbo")

    @patch("app.query.llm.litellm.completion")
    def test_two_messages_sent(self, mock_completion):
        """Exactly two messages should be in the list (system + user)."""
        mock_completion.return_value = _mock_response("ok")
        client = LiteLLMClient()
        client.query("sys", "usr")

        call_kwargs = mock_completion.call_args
        messages = call_kwargs[1]["messages"] if call_kwargs[1] else call_kwargs[0][1]
        assert len(messages) == 2


# ── stream_query() ─────────────────────────────────────────────────────────────

class TestStreamQuery:
    @patch("app.query.llm.litellm.completion")
    def test_yields_tokens_in_order(self, mock_completion):
        chunks = [
            _mock_chunk("The "),
            _mock_chunk("BART "),
            _mock_chunk("limit"),
        ]
        mock_completion.return_value = iter(chunks)

        client = LiteLLMClient()
        result = list(client.stream_query("sys", "usr"))
        assert result == ["The ", "BART ", "limit"]

    @patch("app.query.llm.litellm.completion")
    def test_skips_none_delta_content(self, mock_completion):
        """The final [DONE] chunk has delta.content = None — must be skipped."""
        chunks = [
            _mock_chunk("Hello"),
            _mock_chunk(None),   # [DONE] chunk
            _mock_chunk(" world"),
        ]
        mock_completion.return_value = iter(chunks)

        client = LiteLLMClient()
        result = list(client.stream_query("sys", "usr"))
        assert result == ["Hello", " world"]

    @patch("app.query.llm.litellm.completion")
    def test_all_none_chunks_yields_nothing(self, mock_completion):
        mock_completion.return_value = iter([_mock_chunk(None), _mock_chunk(None)])
        client = LiteLLMClient()
        result = list(client.stream_query("sys", "usr"))
        assert result == []

    @patch("app.query.llm.litellm.completion")
    def test_returns_iterator(self, mock_completion):
        mock_completion.return_value = iter([_mock_chunk("x")])
        client = LiteLLMClient()
        gen = client.stream_query("sys", "usr")
        assert hasattr(gen, "__iter__")
        assert hasattr(gen, "__next__")

    @patch("app.query.llm.litellm.completion")
    def test_default_tier_uses_heavy_model(self, mock_completion):
        mock_completion.return_value = iter([_mock_chunk("x")])
        client = LiteLLMClient(heavy_model="anthropic/claude-sonnet-4-6")
        list(client.stream_query("sys", "usr"))

        call_kwargs = mock_completion.call_args
        model = call_kwargs[1]["model"] if call_kwargs[1] else call_kwargs[0][0]
        assert model == "anthropic/claude-sonnet-4-6"

    @patch("app.query.llm.litellm.completion")
    def test_light_tier_uses_light_model(self, mock_completion):
        mock_completion.return_value = iter([_mock_chunk("x")])
        client = LiteLLMClient(
            heavy_model="anthropic/claude-sonnet-4-6",
            light_model="anthropic/claude-haiku-4-5",
        )
        list(client.stream_query("sys", "usr", model_tier="light"))

        call_kwargs = mock_completion.call_args
        model = call_kwargs[1]["model"] if call_kwargs[1] else call_kwargs[0][0]
        assert model == "anthropic/claude-haiku-4-5"

    @patch("app.query.llm.litellm.completion")
    def test_stream_true_passed_to_completion(self, mock_completion):
        mock_completion.return_value = iter([])
        client = LiteLLMClient()
        list(client.stream_query("sys", "usr"))

        call_kwargs = mock_completion.call_args
        stream_flag = call_kwargs[1].get("stream", False)
        assert stream_flag is True

    def test_unknown_tier_raises_value_error(self):
        client = LiteLLMClient()
        with pytest.raises(ValueError, match="Unknown model tier"):
            list(client.stream_query("sys", "usr", model_tier="ultra"))

    @patch("app.query.llm.litellm.completion")
    def test_passes_system_and_user_messages(self, mock_completion):
        mock_completion.return_value = iter([_mock_chunk("x")])
        client = LiteLLMClient()
        list(client.stream_query("SYS", "USR"))

        call_kwargs = mock_completion.call_args
        messages = call_kwargs[1]["messages"] if call_kwargs[1] else call_kwargs[0][1]
        assert messages[0] == {"role": "system", "content": "SYS"}
        assert messages[1] == {"role": "user", "content": "USR"}
