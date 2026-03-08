"""
Tests for app/query/llm.py

All tests are unit tests — litellm.completion is mocked so no API calls
are made. Tests cover:
  - LiteLLMClient construction (model tier setup, API key env var)
  - query(): correct model selection, message format, response parsing,
    None-content guard, unknown tier error
  - stream_query(): token yielding, None delta skipping, model selection,
    stream_options passthrough
  - get_llm_client(): factory returns LiteLLMClient
  - Custom model overrides via constructor arguments
  - Cost tracking: cost_tracker.record() called on each method with correct
    call_type; skipped gracefully when usage is None
"""

import os
from collections.abc import Iterator
from unittest.mock import MagicMock, patch

import pytest

from shared.cost.tracker import (
    CALL_TYPE_AGENT_SYNTHESIS,
    CALL_TYPE_AGENT_TURN,
    CALL_TYPE_QUERY,
    CALL_TYPE_STREAM_QUERY,
)
from query.llm import (
    BaseLLM,
    LiteLLMClient,
    _CACHE_CONTROL_1H,
    _inject_cache_control,
    _is_anthropic_model,
    get_llm_client,
)


# ── Mock helpers ───────────────────────────────────────────────────────────────

def _mock_response(content: str) -> MagicMock:
    """Build a mock litellm non-streaming completion response."""
    resp = MagicMock()
    resp.choices = [MagicMock()]
    resp.choices[0].message.content = content
    # Set usage=None so cost_tracker.record() is skipped in tests that
    # don't specifically test cost tracking behaviour.
    resp.usage = None
    return resp


def _mock_chunk(content: str | None) -> MagicMock:
    """Build a mock litellm streaming chunk."""
    chunk = MagicMock()
    chunk.choices = [MagicMock()]
    chunk.choices[0].delta.content = content
    # usage=None on all non-final chunks; set to a real mock only in
    # tests that need to verify streaming usage capture.
    chunk.usage = None
    return chunk


def _mock_usage(prompt: int = 100, completion: int = 50) -> MagicMock:
    """Build a mock LiteLLM usage object with realistic token counts."""
    usage = MagicMock()
    usage.prompt_tokens = prompt
    usage.completion_tokens = completion
    usage.cache_read_input_tokens = 0
    usage.cache_creation_input_tokens = 0
    return usage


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
        from shared.config import settings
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
        with patch("query.llm.settings") as mock_settings:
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
            with patch("query.llm.settings") as mock_settings:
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
    @patch("query.llm.litellm.completion")
    def test_returns_response_content(self, mock_completion):
        mock_completion.return_value = _mock_response("The BART limit is 0.1 lb/MMBtu.")
        client = LiteLLMClient()
        result = client.query("system text", "user text")
        assert result == "The BART limit is 0.1 lb/MMBtu."

    @patch("query.llm.litellm.completion")
    def test_passes_system_and_user_messages(self, mock_completion):
        mock_completion.return_value = _mock_response("answer")
        client = LiteLLMClient()
        client.query("SYS", "USR")

        call_kwargs = mock_completion.call_args
        messages = call_kwargs[1]["messages"] if call_kwargs[1] else call_kwargs[0][1]
        # Default model is Anthropic — system content is wrapped in a cache_control block.
        assert messages[0] == {
            "role": "system",
            "content": [{"type": "text", "text": "SYS", "cache_control": _CACHE_CONTROL_1H}],
        }
        assert messages[1] == {"role": "user", "content": "USR"}

    @patch("query.llm.litellm.completion")
    def test_default_tier_uses_heavy_model(self, mock_completion):
        mock_completion.return_value = _mock_response("answer")
        client = LiteLLMClient(heavy_model="anthropic/claude-sonnet-4-6")
        client.query("sys", "usr")

        call_kwargs = mock_completion.call_args
        model = call_kwargs[1]["model"] if call_kwargs[1] else call_kwargs[0][0]
        assert model == "anthropic/claude-sonnet-4-6"

    @patch("query.llm.litellm.completion")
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

    @patch("query.llm.litellm.completion")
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

    @patch("query.llm.litellm.completion")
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
    @patch("query.llm.litellm.completion")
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

    @patch("query.llm.litellm.completion")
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

    @patch("query.llm.litellm.completion")
    def test_all_none_chunks_yields_nothing(self, mock_completion):
        mock_completion.return_value = iter([_mock_chunk(None), _mock_chunk(None)])
        client = LiteLLMClient()
        result = list(client.stream_query("sys", "usr"))
        assert result == []

    @patch("query.llm.litellm.completion")
    def test_returns_iterator(self, mock_completion):
        mock_completion.return_value = iter([_mock_chunk("x")])
        client = LiteLLMClient()
        gen = client.stream_query("sys", "usr")
        assert hasattr(gen, "__iter__")
        assert hasattr(gen, "__next__")

    @patch("query.llm.litellm.completion")
    def test_default_tier_uses_heavy_model(self, mock_completion):
        mock_completion.return_value = iter([_mock_chunk("x")])
        client = LiteLLMClient(heavy_model="anthropic/claude-sonnet-4-6")
        list(client.stream_query("sys", "usr"))

        call_kwargs = mock_completion.call_args
        model = call_kwargs[1]["model"] if call_kwargs[1] else call_kwargs[0][0]
        assert model == "anthropic/claude-sonnet-4-6"

    @patch("query.llm.litellm.completion")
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

    @patch("query.llm.litellm.completion")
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

    @patch("query.llm.litellm.completion")
    def test_passes_system_and_user_messages(self, mock_completion):
        mock_completion.return_value = iter([_mock_chunk("x")])
        client = LiteLLMClient()
        list(client.stream_query("SYS", "USR"))

        call_kwargs = mock_completion.call_args
        messages = call_kwargs[1]["messages"] if call_kwargs[1] else call_kwargs[0][1]
        # Default model is Anthropic — system content is wrapped in a cache_control block.
        assert messages[0] == {
            "role": "system",
            "content": [{"type": "text", "text": "SYS", "cache_control": _CACHE_CONTROL_1H}],
        }
        assert messages[1] == {"role": "user", "content": "USR"}

    @patch("query.llm.litellm.completion")
    def test_stream_options_include_usage_passed(self, mock_completion):
        """stream_options={"include_usage": True} must be sent so the final
        chunk carries usage stats for cost tracking."""
        mock_completion.return_value = iter([])
        client = LiteLLMClient()
        list(client.stream_query("sys", "usr"))

        call_kwargs = mock_completion.call_args
        stream_options = call_kwargs[1].get("stream_options", {})
        assert stream_options.get("include_usage") is True


# ── Cost tracking ───────────────────────────────────────────────────────────────

class TestCostTracking:
    """
    Verify that cost_tracker.record() is called with the correct arguments
    from each LiteLLMClient call method.

    cost_tracker is patched at the module level so tests are hermetic and
    no records are written to the real log file.
    """

    @patch("query.llm.cost_tracker")
    @patch("query.llm.litellm.completion")
    def test_query_records_usage(self, mock_completion, mock_tracker):
        usage = _mock_usage(prompt=1000, completion=200)
        resp = _mock_response("answer")
        resp.usage = usage
        mock_completion.return_value = resp

        client = LiteLLMClient(heavy_model="anthropic/claude-sonnet-4-6")
        client.query("sys", "usr")

        mock_tracker.record.assert_called_once()
        call_kwargs = mock_tracker.record.call_args
        assert call_kwargs[1]["model"] == "anthropic/claude-sonnet-4-6"
        assert call_kwargs[1]["call_type"] == CALL_TYPE_QUERY

    @patch("query.llm.cost_tracker")
    @patch("query.llm.litellm.completion")
    def test_query_skips_record_when_usage_none(self, mock_completion, mock_tracker):
        """When provider returns no usage, record() must not be called."""
        resp = _mock_response("answer")
        resp.usage = None
        mock_completion.return_value = resp

        client = LiteLLMClient()
        client.query("sys", "usr")

        mock_tracker.record.assert_not_called()

    @patch("query.llm.cost_tracker")
    @patch("query.llm.litellm.completion")
    def test_stream_query_records_usage_from_final_chunk(self, mock_completion, mock_tracker):
        """Usage from the final streaming chunk must be recorded."""
        usage = _mock_usage(prompt=800, completion=150)
        final_chunk = _mock_chunk(None)
        final_chunk.usage = usage

        mock_completion.return_value = iter([_mock_chunk("Hello"), final_chunk])

        client = LiteLLMClient(heavy_model="anthropic/claude-sonnet-4-6")
        list(client.stream_query("sys", "usr"))

        mock_tracker.record.assert_called_once()
        call_kwargs = mock_tracker.record.call_args
        assert call_kwargs[1]["call_type"] == CALL_TYPE_STREAM_QUERY

    @patch("query.llm.cost_tracker")
    @patch("query.llm.litellm.completion")
    def test_stream_query_skips_record_when_no_usage_chunk(self, mock_completion, mock_tracker):
        """When no chunk carries usage (provider doesn't support it), no record."""
        mock_completion.return_value = iter([_mock_chunk("x"), _mock_chunk(None)])

        client = LiteLLMClient()
        list(client.stream_query("sys", "usr"))

        mock_tracker.record.assert_not_called()

    @patch("query.llm.cost_tracker")
    @patch("query.llm.litellm.completion")
    def test_chat_light_tier_records_agent_turn(self, mock_completion, mock_tracker):
        """chat() with model_tier='light' records CALL_TYPE_AGENT_TURN."""
        resp = MagicMock()
        resp.choices = [MagicMock()]
        resp.choices[0].message.content = "done"
        resp.choices[0].message.tool_calls = None
        resp.usage = _mock_usage()
        mock_completion.return_value = resp

        client = LiteLLMClient(light_model="anthropic/claude-haiku-4-5")
        client.chat(
            messages=[{"role": "user", "content": "go"}],
            model_tier="light",
        )

        mock_tracker.record.assert_called_once()
        call_kwargs = mock_tracker.record.call_args
        assert call_kwargs[1]["call_type"] == CALL_TYPE_AGENT_TURN
        assert call_kwargs[1]["model"] == "anthropic/claude-haiku-4-5"

    @patch("query.llm.cost_tracker")
    @patch("query.llm.litellm.completion")
    def test_chat_heavy_tier_records_agent_synthesis(self, mock_completion, mock_tracker):
        """chat() with model_tier='heavy' records CALL_TYPE_AGENT_SYNTHESIS."""
        resp = MagicMock()
        resp.choices = [MagicMock()]
        resp.choices[0].message.content = "final answer"
        resp.choices[0].message.tool_calls = None
        resp.usage = _mock_usage()
        mock_completion.return_value = resp

        client = LiteLLMClient(heavy_model="anthropic/claude-sonnet-4-6")
        client.chat(
            messages=[{"role": "user", "content": "synthesize"}],
            model_tier="heavy",
        )

        mock_tracker.record.assert_called_once()
        call_kwargs = mock_tracker.record.call_args
        assert call_kwargs[1]["call_type"] == CALL_TYPE_AGENT_SYNTHESIS

    @patch("query.llm.cost_tracker")
    @patch("query.llm.litellm.completion")
    def test_stream_chat_records_agent_synthesis(self, mock_completion, mock_tracker):
        """stream_chat() always records CALL_TYPE_AGENT_SYNTHESIS."""
        usage = _mock_usage(prompt=2000, completion=400)
        final_chunk = _mock_chunk(None)
        final_chunk.usage = usage
        mock_completion.return_value = iter([_mock_chunk("word "), final_chunk])

        client = LiteLLMClient(heavy_model="anthropic/claude-sonnet-4-6")
        list(client.stream_chat(messages=[{"role": "user", "content": "go"}]))

        mock_tracker.record.assert_called_once()
        call_kwargs = mock_tracker.record.call_args
        assert call_kwargs[1]["call_type"] == CALL_TYPE_AGENT_SYNTHESIS


# ── Prompt caching helpers ──────────────────────────────────────────────────────

class TestPromptCaching:
    """
    Unit tests for _is_anthropic_model() and _inject_cache_control().

    These helpers are the foundation of Step 4 (prompt caching). They must be
    correct independently before we verify the end-to-end caching behaviour.
    """

    # ── _is_anthropic_model ────────────────────────────────────────────────────

    def test_anthropic_prefix_is_anthropic(self):
        assert _is_anthropic_model("anthropic/claude-sonnet-4-6") is True

    def test_claude_prefix_is_anthropic(self):
        """Version-suffixed model IDs without provider prefix are also Anthropic."""
        assert _is_anthropic_model("claude-haiku-4-5-20251001") is True

    def test_openai_is_not_anthropic(self):
        assert _is_anthropic_model("openai/gpt-4o") is False

    def test_gemini_is_not_anthropic(self):
        assert _is_anthropic_model("gemini/gemini-1.5-pro") is False

    def test_empty_string_is_not_anthropic(self):
        assert _is_anthropic_model("") is False

    # ── _inject_cache_control ──────────────────────────────────────────────────

    def test_system_content_becomes_content_block_for_anthropic(self):
        messages = [
            {"role": "system", "content": "You are a lawyer's assistant."},
            {"role": "user", "content": "What is BART?"},
        ]
        result = _inject_cache_control(messages, "anthropic/claude-sonnet-4-6")
        assert result[0] == {
            "role": "system",
            "content": [{
                "type": "text",
                "text": "You are a lawyer's assistant.",
                "cache_control": _CACHE_CONTROL_1H,
            }],
        }

    def test_user_message_unchanged(self):
        messages = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "usr"},
        ]
        result = _inject_cache_control(messages, "anthropic/claude-sonnet-4-6")
        assert result[1] == {"role": "user", "content": "usr"}

    def test_non_anthropic_model_returns_messages_unchanged(self):
        messages = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "usr"},
        ]
        result = _inject_cache_control(messages, "openai/gpt-4o")
        assert result is messages  # exact same object — no copy made

    def test_does_not_mutate_input_list(self):
        original_content = "original system prompt"
        messages = [{"role": "system", "content": original_content}]
        _inject_cache_control(messages, "anthropic/claude-sonnet-4-6")
        # Input list should be untouched
        assert messages[0]["content"] == original_content

    def test_no_system_message_returns_all_messages_unchanged(self):
        messages = [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "hi"},
        ]
        result = _inject_cache_control(messages, "anthropic/claude-sonnet-4-6")
        assert result == messages

    def test_multi_turn_history_two_breakpoints(self):
        """In a multi-turn conversation, system and messages[-2] both get cache_control."""
        messages = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "q1"},
            {"role": "assistant", "content": "a1"},
            {"role": "user", "content": "q2"},
        ]
        result = _inject_cache_control(messages, "anthropic/claude-sonnet-4-6")
        # Breakpoint 1: system message is converted to a content block list
        assert isinstance(result[0]["content"], list)
        assert result[0]["content"][0]["cache_control"] == _CACHE_CONTROL_1H
        # Middle messages not targeted
        assert result[1] == {"role": "user", "content": "q1"}
        # Breakpoint 2: last message before new user query (messages[-2] = assistant a1)
        assert isinstance(result[2]["content"], list)
        assert result[2]["content"][0]["text"] == "a1"
        assert result[2]["content"][0]["cache_control"] == _CACHE_CONTROL_1H
        # Current user query is untouched
        assert result[3] == {"role": "user", "content": "q2"}

    # ── agent loop caching (last message is "tool") ────────────────────────────

    def test_single_tool_result_gets_breakpoint(self):
        """When the last message is a tool result, it gets a cache breakpoint."""
        messages = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "query"},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "t1"}]},
            {"role": "tool", "tool_call_id": "t1", "content": "10 excerpts..."},
        ]
        result = _inject_cache_control(messages, "anthropic/claude-sonnet-4-6")
        # system still cached
        assert isinstance(result[0]["content"], list)
        # tool result is now a content block with cache_control
        assert isinstance(result[3]["content"], list)
        assert result[3]["content"][0]["cache_control"] == _CACHE_CONTROL_1H
        # assistant message untouched (None content, nothing to tag)
        assert result[2]["content"] is None

    def test_multiple_tool_results_all_tagged_within_budget(self):
        """With 3 tool results and 3 remaining slots (after system), all are tagged."""
        messages = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "q"},
            {"role": "assistant", "content": None, "tool_calls": []},
            {"role": "tool", "tool_call_id": "t1", "content": "result 1"},
            {"role": "assistant", "content": None, "tool_calls": []},
            {"role": "tool", "tool_call_id": "t2", "content": "result 2"},
            {"role": "assistant", "content": None, "tool_calls": []},
            {"role": "tool", "tool_call_id": "t3", "content": "result 3"},
        ]
        result = _inject_cache_control(messages, "anthropic/claude-sonnet-4-6")
        assert isinstance(result[3]["content"], list)  # tr1 tagged
        assert isinstance(result[5]["content"], list)  # tr2 tagged
        assert isinstance(result[7]["content"], list)  # tr3 tagged

    def test_excess_tool_results_only_most_recent_tagged(self):
        """With 5 tool results and only 3 remaining slots, oldest 2 are skipped."""
        def _tool_turn(tid: str, content: str) -> list[dict]:
            return [
                {"role": "assistant", "content": None, "tool_calls": []},
                {"role": "tool", "tool_call_id": tid, "content": content},
            ]
        messages = (
            [{"role": "system", "content": "sys"}, {"role": "user", "content": "q"}]
            + _tool_turn("t1", "r1")
            + _tool_turn("t2", "r2")
            + _tool_turn("t3", "r3")
            + _tool_turn("t4", "r4")
            + _tool_turn("t5", "r5")
        )
        result = _inject_cache_control(messages, "anthropic/claude-sonnet-4-6")
        # tool results are at indices 3,5,7,9,11
        assert result[3]["content"] == "r1"   # oldest — NOT tagged (str still)
        assert result[5]["content"] == "r2"   # NOT tagged
        assert isinstance(result[7]["content"], list)   # r3 tagged
        assert isinstance(result[9]["content"], list)   # r4 tagged
        assert isinstance(result[11]["content"], list)  # r5 tagged (newest)

    def test_cache_control_constant_has_correct_ttl(self):
        assert _CACHE_CONTROL_1H == {"type": "ephemeral", "ttl": "1h"}

    @patch("query.llm.litellm.completion")
    def test_query_sends_cached_system_message_for_anthropic(self, mock_completion):
        """query() must send the system message as a cached content block."""
        mock_completion.return_value = _mock_response("ok")
        client = LiteLLMClient(heavy_model="anthropic/claude-sonnet-4-6")
        client.query("MY SYSTEM PROMPT", "user question")

        messages = mock_completion.call_args[1]["messages"]
        assert messages[0]["role"] == "system"
        # Content must be a list (content block), not a plain string
        assert isinstance(messages[0]["content"], list)
        assert messages[0]["content"][0]["cache_control"] == _CACHE_CONTROL_1H

    @patch("query.llm.litellm.completion")
    def test_query_no_cache_for_non_anthropic_model(self, mock_completion):
        """query() must NOT inject cache_control when using a non-Anthropic model."""
        mock_completion.return_value = _mock_response("ok")
        client = LiteLLMClient(heavy_model="openai/gpt-4o")
        client.query("sys", "usr")

        messages = mock_completion.call_args[1]["messages"]
        assert messages[0]["content"] == "sys"
