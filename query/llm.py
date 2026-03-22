"""
LLM client for SIP document analysis queries.

Provides a swappable interface over LiteLLM — the same pattern as the
embedder module (BaseEmbedder / LocalEmbedder / VoyageLawEmbedder). LiteLLM
is a provider-agnostic abstraction layer that accepts Anthropic, OpenAI,
Gemini, and 100+ other model strings, so switching providers is a config
change (MODEL_HEAVY, MODEL_LIGHT) rather than a code change.

Design:
  - BaseLLM:         abstract base class defines the interface
  - LiteLLMClient:   concrete implementation using litellm.completion()
  - get_llm_client(): factory function — call at startup, inject the result

The client is intentionally thin: it handles API calls and model selection.
Prompt assembly lives in prompts.py; orchestration (retrieve → prompt → call
→ parse) will live in the query service (Phase 2 Task 6).

Important caveat: switching LLM providers is not just a config change.
Different models respond to the same prompt differently. Re-run the
evaluation suite (app/eval/) after swapping models to verify citation
quality has not degraded.

Usage:
    from query.llm import get_llm_client

    client = get_llm_client()

    # Non-streaming
    answer = client.query(system_prompt=sys, user_message=user)

    # Streaming (forward each token to the client via SSE)
    for token in client.stream_query(system_prompt=sys, user_message=user):
        print(token, end="", flush=True)
"""

import json
import logging
import os
import time
from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import litellm

from shared.config import settings
from shared.cost import cost_tracker
from shared.cost.tracker import (
    CALL_TYPE_AGENT_SYNTHESIS,
    CALL_TYPE_AGENT_TURN,
    CALL_TYPE_QUERY,
    CALL_TYPE_STREAM_QUERY,
    UsageRecord,
)

logger = logging.getLogger(__name__)


# ── Prompt caching ─────────────────────────────────────────────────────────────

# 1-hour ephemeral cache — used for stable, session-reusable content (system
# prompt). The "ttl" key is required; omitting it gives the 5-minute default.
# Write cost: 2× base input price. Worthwhile because the system prompt is
# re-read on every chat() call and across multiple queries within an hour.
_CACHE_CONTROL_1H: dict = {"type": "ephemeral", "ttl": "1h"}

# 5-minute ephemeral cache — used for tool results, which are only re-read
# within a single agent run (seconds to minutes). Using 1h here would pay
# the 2× write rate for tokens that are never read after the run completes.
# Write cost: 1.25× base input price.
_CACHE_CONTROL_5M: dict = {"type": "ephemeral"}

# Anthropic's hard limit on cache breakpoints per request.
_MAX_CACHE_BREAKPOINTS = 4
# Breakpoints consumed outside of _inject_cache_control: the tool definitions
# list has cache_control on finish_research (definitions.py), which counts
# against the 4-block limit. Reserve one slot for it.
_TOOL_DEFINITIONS_BREAKPOINTS = 1


def _is_anthropic_model(model: str) -> bool:
    """
    Return True if the model string identifies an Anthropic model.

    Used to gate prompt-caching markup — cache_control is Anthropic-specific.
    LiteLLM strips these fields when transforming messages for non-Anthropic
    providers. OpenAI caches prefixes automatically (no markup needed); Gemini
    uses a different caching API. Returning False for non-Anthropic models
    keeps a provider switch a pure config change with no cache errors.
    """
    return model.startswith("anthropic/") or model.startswith("claude-")


def _tag_message(msg: dict, cache_control: dict = _CACHE_CONTROL_5M) -> dict:
    """
    Return a copy of msg with cache_control appended to its content.

    Handles both plain-string content (converted to a single content block)
    and existing content block lists (cache_control added to the last block).
    Returns msg unchanged if content is None or empty.

    Args:
        msg:           The message dict to annotate.
        cache_control: The cache_control value to attach. Defaults to 5-minute
                       TTL, which is appropriate for tool results (re-read only
                       within a single agent run). Pass _CACHE_CONTROL_1H for
                       content that should persist across queries.
    """
    content = msg.get("content")
    if isinstance(content, str):
        return {**msg, "content": [{"type": "text", "text": content, "cache_control": cache_control}]}
    if isinstance(content, list) and content:
        new_content = list(content)
        new_content[-1] = {**new_content[-1], "cache_control": cache_control}
        return {**msg, "content": new_content}
    return msg


def _estimate_5m_region_tokens(annotated_messages: list[dict]) -> int:
    """
    Estimate the number of tokens in the 5-minute cache region.

    After _inject_cache_control() has run, messages tagged with
    _CACHE_CONTROL_5M sit between the last 1h breakpoint (system prompt) and
    the end of the cached prefix. The Anthropic API returns a single
    cache_creation_input_tokens value with no TTL breakdown; this function
    estimates how many of those tokens fall in the 5m region so the cost
    tracker can bill them at the cheaper 5m write rate.

    The 5m region spans from the message after the last 1h-tagged message up
    to and including the last 5m-tagged message. All messages in that range
    are counted — tagged and untagged alike — because Anthropic caches the
    full prefix up to each breakpoint, not just the tagged message.

    Token counting uses tiktoken cl100k_base, which is a close approximation
    to Anthropic's tokeniser. Minor discrepancies are acceptable given that
    this estimate is only used to split a known total into two billing buckets.

    Returns 0 when there are no 5m breakpoints (e.g. synthesis calls with
    system_only=True, or simple query()/stream_query() calls).
    """
    import tiktoken  # lazy import — only needed when Anthropic caching is active

    enc = tiktoken.get_encoding("cl100k_base")

    # Find the last 1h-tagged message index.
    last_1h_idx = -1
    for i, msg in enumerate(annotated_messages):
        content = msg.get("content")
        if isinstance(content, list):
            for block in content:
                if block.get("cache_control") == _CACHE_CONTROL_1H:
                    last_1h_idx = i
                    break

    if last_1h_idx == -1:
        return 0  # no 1h marks — no 5m region to measure

    # Find the last 5m-tagged message index.
    last_5m_idx = -1
    for i, msg in enumerate(annotated_messages):
        content = msg.get("content")
        if isinstance(content, list):
            for block in content:
                if block.get("cache_control") == _CACHE_CONTROL_5M:
                    last_5m_idx = i
                    break  # break inner only; outer loop finds the last occurrence

    if last_5m_idx == -1:
        return 0  # no 5m marks

    # Count tokens in every message between the two markers (inclusive of last_5m_idx).
    total = 0
    for msg in annotated_messages[last_1h_idx + 1 : last_5m_idx + 1]:
        content = msg.get("content")
        if isinstance(content, str):
            total += len(enc.encode(content))
        elif isinstance(content, list):
            for block in content:
                text = block.get("text") or block.get("content") or ""
                if isinstance(text, str):
                    total += len(enc.encode(text))
    return total


def _inject_cache_control(
    messages: list[dict],
    model: str,
    system_only: bool = False,
) -> list[dict]:
    """
    Return a copy of messages with up to 4 cache_control breakpoints injected.

    Anthropic caches everything up to and including each breakpoint. On repeat
    calls whose prefix matches a cached breakpoint, those tokens are served at
    0.1× the normal input rate. Write costs depend on TTL: 1.25× for 5-minute,
    2× for 1-hour.

    Three breakpoint positions are used, depending on context:

    1. System message — always, with 1-hour TTL. Caches the system prompt
       (role instructions, domain glossary) for one hour. The 2× write cost
       is justified because the system prompt is re-read on every chat() call
       and across multiple queries within the hour.

    2. Conversation prefix — when the final message is a user turn and there
       is prior history (3+ messages total). A breakpoint is placed on
       messages[-2], the last prior assistant turn, using 5-minute TTL.
       This covers follow-up questions within a session.

    3. Accumulated tool results — when the final message is a tool result and
       system_only is False (i.e. we are inside the Haiku routing loop, not the
       Sonnet synthesis call). Breakpoints are placed on the most recent tool
       result messages using 5-minute TTL, up to the remaining budget (max 2,
       since system takes one slot and tool definitions take one).

       Tool results use 5-minute TTL because they are only re-read within a
       single agent run (seconds to minutes). Using 1-hour TTL would pay the
       2× write rate for tokens never read after the run completes.

       Why only Haiku routing turns, not Sonnet synthesis?
       Each Haiku turn re-sends all prior tool results, so caching them means
       turn N reads turns 1…N-1 from cache at 0.1×. This compounds across turns
       and saves significant cost on long agent runs.

       The Sonnet synthesis call is NOT given tool-result breakpoints because
       the accumulated excerpts are query-specific and will never be re-read
       from cache by a subsequent request. Even at 1.25× write rate, caching
       them is pure overhead — the synthesis only benefits from the stable
       system-prompt breakpoint (already placed by step 1).

    Args:
        messages:    Full conversation history to annotate.
        model:       Model string — used to gate Anthropic-specific markup.
        system_only: When True, only the system-prompt breakpoint is placed.
                     Pass True for the Sonnet synthesis call.

    For non-Anthropic models, returns the input list unchanged.
    Does not mutate the input list.
    """
    if not _is_anthropic_model(model):
        return messages

    result = list(messages)
    breakpoints_used = 0

    # Breakpoint 1: system message (always).
    for i, msg in enumerate(result):
        if msg.get("role") == "system" and isinstance(msg.get("content"), str):
            result[i] = {
                "role": "system",
                "content": [{
                    "type": "text",
                    "text": msg["content"],
                    "cache_control": _CACHE_CONTROL_1H,
                }],
            }
            breakpoints_used += 1
            break

    if system_only:
        return result

    remaining = _MAX_CACHE_BREAKPOINTS - _TOOL_DEFINITIONS_BREAKPOINTS - breakpoints_used
    last_role = result[-1].get("role") if result else None

    if last_role == "user":
        # Initial query turn (possibly with conversation history).
        # Cache messages[-2] — the last prior turn before this user query.
        if len(result) >= 3 and remaining > 0:
            idx = len(result) - 2
            result[idx] = _tag_message(result[idx])

    elif last_role == "tool":
        # Haiku routing loop turn.
        # Cache the most recent tool result messages, newest-first, up to budget.
        # Keeping all prior breakpoints active lets each turn read the prefix
        # cached by the previous turn rather than re-processing from scratch.
        tool_indices = [i for i, m in enumerate(result) if m.get("role") == "tool"]
        for idx in tool_indices[-remaining:]:
            result[idx] = _tag_message(result[idx])

    return result


# ── Usage data structures ──────────────────────────────────────────────────────

@dataclass
class CallUsage:
    """
    Aggregated token counts and cost for one or more LLM calls.

    Produced by LiteLLMClient methods and accumulated by the service layer
    so the total cost for a multi-turn agent request can be reported as a
    single figure. All fields default to zero so callers can safely use
    += accumulation without a special first-call case.
    """
    cost_usd: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_1h_tokens: int = 0
    cache_write_5m_tokens: int = 0

    def __iadd__(self, other: "CallUsage") -> "CallUsage":
        self.cost_usd += other.cost_usd
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens
        self.cache_read_tokens += other.cache_read_tokens
        self.cache_write_1h_tokens += other.cache_write_1h_tokens
        self.cache_write_5m_tokens += other.cache_write_5m_tokens
        return self

    @classmethod
    def from_record(cls, rec: UsageRecord | None) -> "CallUsage":
        """Build a CallUsage from a UsageRecord returned by cost_tracker.record()."""
        if rec is None:
            return cls()
        return cls(
            cost_usd=rec.cost_usd,
            prompt_tokens=rec.prompt_tokens or 0,
            completion_tokens=rec.completion_tokens or 0,
            cache_read_tokens=rec.cache_read_tokens or 0,
            cache_write_1h_tokens=rec.cache_write_1h_tokens or 0,
            cache_write_5m_tokens=rec.cache_write_5m_tokens or 0,
        )


# ── Tool-call data structures ──────────────────────────────────────────────────

@dataclass
class ToolCall:
    """
    A single tool call requested by the LLM in a chat response.

    Parsed from the raw provider response so callers never deal with
    provider-specific types. arguments is already a parsed dict (not a JSON string).
    """
    id: str           # Opaque tool-call ID — must be echoed back in the tool result message.
    name: str         # Tool function name (e.g. "query_documents")
    arguments: dict   # Parsed JSON arguments


@dataclass
class ChatResult:
    """
    Result of a single chat() call.

    Either content (text) or tool_calls will be set — rarely both:
      - tool_calls non-empty: Claude wants to call tools; content may be None.
      - tool_calls empty:     Claude produced a final text answer.
    """
    content: str | None                    # None when Claude only returned tool_calls
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: CallUsage = field(default_factory=CallUsage)


# ── Langfuse helpers ───────────────────────────────────────────────────────


def _build_langfuse_usage(usage: Any) -> dict | None:
    """
    Convert a LiteLLM usage object to Langfuse v2's usage dict format.

    Returns None if usage is falsy.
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


def _build_cache_metadata(usage: Any) -> dict:
    """
    Extract cache hit/miss metadata from a LiteLLM usage object.

    Returns a dict suitable for merging into a Langfuse generation's metadata,
    providing at-a-glance cache effectiveness for each LLM call.
    """
    if not usage:
        return {}
    cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
    cache_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
    prompt_tokens = getattr(usage, "prompt_tokens", 0) or 0

    cache_total = cache_read + cache_write
    cache_hit_rate = cache_read / prompt_tokens if prompt_tokens > 0 else 0.0

    return {
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "cache_hit_rate": round(cache_hit_rate, 3),
        "cache_hit": cache_read > 0,
    }


# ── Abstract base ──────────────────────────────────────────────────────────────

class BaseLLM(ABC):
    """
    Abstract base class for LLM clients.

    Mirrors the BaseEmbedder pattern: concrete implementations can be swapped
    without changing the query service or API layer. Both a synchronous and a
    streaming interface are required so the /api/query endpoint can support
    ?stream=true without special-casing the client type.
    """

    @abstractmethod
    def query(
        self,
        system_prompt: str,
        user_message: str,
        model_tier: str = "heavy",
    ) -> str:
        """
        Send a query to the LLM and return the complete response.

        Args:
            system_prompt: The system-role message (role, rules, domain context).
                           Built by prompts.build_system_prompt().
            user_message:  The user-role message (document excerpts + question).
                           Built by prompts.build_user_message().
            model_tier:    "heavy" for main RAG answer generation (Sonnet,
                           citation-critical); "light" for auxiliary tasks
                           (Haiku, query classification, summarisation).

        Returns:
            Complete response text from the LLM.

        Raises:
            ValueError:    If model_tier is not recognised.
            Any exception propagated from the underlying provider SDK.
        """

    @abstractmethod
    def stream_query(
        self,
        system_prompt: str,
        user_message: str,
        model_tier: str = "heavy",
    ) -> Iterator[str]:
        """
        Stream a query, yielding text fragments as they arrive.

        The API endpoint can forward yielded fragments directly to the browser
        as Server-Sent Events, giving the lawyer visible progress on long
        legal-document answers.

        Args:
            system_prompt: Same as query().
            user_message:  Same as query().
            model_tier:    Same as query().

        Yields:
            String text fragments from the LLM response, in order.

        Raises:
            ValueError:    If model_tier is not recognised.
            Any exception propagated from the underlying provider SDK.
        """

    @abstractmethod
    def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        tool_choice: str | dict = "auto",
        model_tier: str = "heavy",
    ) -> ChatResult:
        """
        Send a multi-turn conversation and return a ChatResult.

        Used by AgentService for the tool-calling loop. Unlike query(), which
        takes a simple (system, user) pair, chat() accepts the full message
        history so intermediate tool results remain in context.

        The messages list uses OpenAI format — LiteLLM translates to Anthropic's
        format automatically. Include the system message as the first element:
            [{"role": "system", "content": "..."}, {"role": "user", "content": "..."}]

        Args:
            messages:    Full conversation history in OpenAI message format.
            tools:       Optional list of tool definitions (OpenAI function format).
                         Pass None or omit to prevent tool calling.
            tool_choice: "auto" lets Claude decide; "none" forces a text answer.
            model_tier:  "heavy" (default) or "light".

        Returns:
            ChatResult with either content (final answer) or tool_calls (or both).

        Raises:
            ValueError: If model_tier is not recognised.
            Any exception propagated from the underlying provider SDK.
        """

    @abstractmethod
    def stream_chat(
        self,
        messages: list[dict],
        model_tier: str = "heavy",
        tools: list[dict] | None = None,
        tool_choice: str = "none",
    ) -> Iterator[str]:
        """
        Stream a multi-turn conversation, yielding text fragments as they arrive.

        Used by AgentService to stream the final synthesis after the tool-calling
        loop ends. Always called with tool_choice="none" to prevent the model from
        calling tools during synthesis.

        Anthropic's API requires tool definitions to be present whenever the
        message history contains assistant messages with tool_calls. Pass
        tools=TOOL_DEFINITIONS + tool_choice="none" for synthesis calls so the
        API accepts the request but the model cannot actually call any tools.

        Args:
            messages:    Full conversation history in OpenAI message format.
            model_tier:  "heavy" (default) or "light".
            tools:       Tool definitions to satisfy Anthropic's requirement when
                         the message history contains tool_calls. When None, no
                         tools are sent (safe only if history has no tool_calls).
            tool_choice: "none" prevents any tool calls (default). Only change
                         this when you deliberately want tool calls during synthesis.

        Yields:
            Text fragments from the LLM response, in order.

        Raises:
            ValueError: If model_tier is not recognised.
            Any exception propagated from the underlying provider SDK.
        """

    @abstractmethod
    def get_model_name(self, tier: str = "heavy") -> str:
        """
        Return the model identifier string for the given tier.

        Used by the query service to record which model produced each response
        (stored in QueryResponse.model for display and evaluation).

        Args:
            tier: "heavy" or "light".

        Returns:
            The model identifier string (e.g. "anthropic/claude-sonnet-4-6").

        Raises:
            ValueError: If tier is not recognised.
        """


# ── LiteLLM implementation ─────────────────────────────────────────────────────

class LiteLLMClient(BaseLLM):
    """
    LLM client backed by LiteLLM.

    LiteLLM provides a unified interface for Anthropic, OpenAI, Gemini, and
    100+ other providers. Model strings follow the "provider/model-id" format
    (e.g. "anthropic/claude-sonnet-4-6"). The ANTHROPIC_API_KEY is set from
    settings so it's available even when the environment variable was not
    exported before the process started (e.g. when pydantic-settings loaded
    it from a .env file).

    Two model tiers (both configurable via environment variables):
      - "heavy": MODEL_HEAVY — main RAG answer generation. Defaults to Sonnet.
                 Use here because citation accuracy is non-negotiable.
      - "light": MODEL_LIGHT — lightweight auxiliary tasks such as query
                 classification and figure description. ~20× cheaper than Sonnet.
    """

    def __init__(
        self,
        heavy_model: str | None = None,
        light_model: str | None = None,
    ) -> None:
        """
        Args:
            heavy_model: Override for the heavy model string. Defaults to
                         settings.model_heavy.
            light_model: Override for the light model string. Defaults to
                         settings.model_light.
        """
        self._models: dict[str, str] = {
            "heavy": heavy_model or settings.model_heavy,
            "light": light_model or settings.model_light,
        }
        # LiteLLM reads ANTHROPIC_API_KEY from os.environ. pydantic-settings
        # loads .env into Python attributes but does NOT export to os.environ,
        # so we set it here to ensure LiteLLM finds the key.
        if settings.anthropic_api_key:
            os.environ["ANTHROPIC_API_KEY"] = settings.anthropic_api_key
        # Allow LiteLLM to automatically adapt parameters that are valid for some
        # providers but not others. Specifically: when stream_chat() passes a message
        # history that contains tool_calls (e.g. the finish_research assistant turn),
        # Anthropic requires tools= to be specified. modify_params=True lets LiteLLM
        # handle this incompatibility silently rather than raising UnsupportedParamsError.
        litellm.modify_params = True
        # Token usage and cost from the most recent call that uses a streaming
        # generator (stream_query, stream_chat). Set at the end of the generator
        # body so callers can read it after the for-loop fully consumes the iterator.
        self._last_call_usage: CallUsage = CallUsage()

    def get_model_name(self, tier: str = "heavy") -> str:
        """
        Return the model identifier string for the given tier.

        Raises:
            ValueError: If tier is not "heavy" or "light".
        """
        model = self._models.get(tier)
        if model is None:
            valid = ", ".join(repr(t) for t in self._models)
            raise ValueError(
                f"Unknown model tier {tier!r}. Valid values: {valid}."
            )
        return model

    @property
    def last_call_usage(self) -> CallUsage:
        """
        Usage from the most recent streaming call (stream_query or stream_chat).

        Set at the end of the generator body once the stream is fully consumed.
        Read this after the caller's for-loop exits to get the cost and token
        counts for that call. For blocking calls (query, chat) the usage is
        returned directly in the result or via this property.
        """
        return self._last_call_usage

    def query(
        self,
        system_prompt: str,
        user_message: str,
        model_tier: str = "heavy",
        langfuse_parent: Any = None,
    ) -> str:
        """
        Send a query to the LLM and return the complete response text.

        Uses litellm.completion() which blocks until the full response arrives.
        For long legal-document answers, this can take several seconds.
        Wrap in asyncio.to_thread() when calling from an async FastAPI handler.

        Args:
            system_prompt:   Built by prompts.build_system_prompt().
            user_message:    Built by prompts.build_user_message().
            model_tier:      "heavy" (default) or "light".
            langfuse_parent: Optional Langfuse trace/span for tracing.

        Returns:
            Complete response text, or an empty string if the LLM returned
            no content (should not happen in practice, but guards against
            None from the provider SDK).
        """
        model = self.get_model_name(model_tier)
        logger.info("LiteLLM query: model=%s tier=%s", model, model_tier)

        messages = _inject_cache_control([
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message},
        ], model)

        # Langfuse generation span — captures input/output/usage for this LLM call.
        generation = None
        if langfuse_parent:
            generation = langfuse_parent.start_observation(as_type="generation",
                name="llm_query",
                model=model,
                input={"system_prompt_length": len(system_prompt), "user_message_length": len(user_message)},
                metadata={"model_tier": model_tier, "call_type": "query"},
            )

        response = litellm.completion(model=model, messages=messages, temperature=0)
        if response.usage:
            # query() only caches the system prompt (1h); user message is untagged.
            # No 5m content → all cache writes are 1h.
            rec = cost_tracker.record(response.usage, model=model, call_type=CALL_TYPE_QUERY,
                                      estimated_5m_tokens=0)
            self._last_call_usage = CallUsage.from_record(rec)
        else:
            self._last_call_usage = CallUsage()
        content: str | None = response.choices[0].message.content
        logger.debug("LiteLLM response: %d chars", len(content or ""))

        if generation:
            generation.update(
                output=content or "",
                usage_details=_build_langfuse_usage(response.usage),
                metadata=_build_cache_metadata(response.usage),
            ).end()

        return content or ""

    def stream_query(
        self,
        system_prompt: str,
        user_message: str,
        model_tier: str = "heavy",
        langfuse_parent: Any = None,
    ) -> Iterator[str]:
        """
        Stream a query, yielding text fragments as they arrive.

        Args:
            system_prompt:   Built by prompts.build_system_prompt().
            user_message:    Built by prompts.build_user_message().
            model_tier:      "heavy" (default) or "light".
            langfuse_parent: Optional Langfuse trace/span for tracing.

        Yields:
            Text fragments from the LLM response, in order.
        """
        model = self.get_model_name(model_tier)
        logger.info("LiteLLM stream_query: model=%s tier=%s", model, model_tier)

        generation = None
        if langfuse_parent:
            generation = langfuse_parent.start_observation(as_type="generation",
                name="llm_stream_query",
                model=model,
                input={"system_prompt_length": len(system_prompt), "user_message_length": len(user_message)},
                metadata={"model_tier": model_tier, "call_type": "stream_query"},
            )

        messages = _inject_cache_control([
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message},
        ], model)
        response = litellm.completion(
            model=model,
            messages=messages,
            stream=True,
            stream_options={"include_usage": True},
            temperature=0,
        )
        _stream_usage = None
        _total_chars = 0
        for chunk in response:
            content: str | None = chunk.choices[0].delta.content
            if content is not None:
                _total_chars += len(content)
                yield content
            if hasattr(chunk, "usage") and chunk.usage:
                _stream_usage = chunk.usage
        if _stream_usage:
            # stream_query() only caches the system prompt (1h); no 5m content.
            rec = cost_tracker.record(_stream_usage, model=model, call_type=CALL_TYPE_STREAM_QUERY,
                                      estimated_5m_tokens=0)
            self._last_call_usage = CallUsage.from_record(rec)
        else:
            self._last_call_usage = CallUsage()

        if generation:
            generation.update(
                output={"answer_length": _total_chars},
                usage_details=_build_langfuse_usage(_stream_usage),
                metadata=_build_cache_metadata(_stream_usage),
            ).end()


    def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        tool_choice: str | dict = "auto",
        model_tier: str = "heavy",
        system_only_cache: bool = False,
        max_tokens: int | None = None,
        langfuse_parent: Any = None,
    ) -> ChatResult:
        """
        Send a multi-turn conversation with optional tool definitions.

        Uses litellm.completion() with the full message list. LiteLLM translates
        OpenAI-format tool schemas to Anthropic's format automatically, so the
        agent service can use one schema format for all providers.

        When tools is None, tool_choice is not sent so Claude cannot call any
        tools — use this for the forced-synthesis call after max_turns is reached.

        Args:
            messages:          Full conversation history (system + user + assistant + tool).
            tools:             OpenAI-format tool definitions. None = no tools available.
            tool_choice:       "auto" (Claude decides) or "none" (force text answer).
            model_tier:        "heavy" (default) or "light".
            system_only_cache: When True, only the system-prompt cache breakpoint is
                               placed. Pass True for synthesis calls.
            max_tokens:        Optional upper bound on output tokens.
            langfuse_parent:   Optional Langfuse trace/span for tracing.

        Returns:
            ChatResult with content and/or tool_calls parsed from the response.
        """
        model = self.get_model_name(model_tier)
        logger.info(
            "LiteLLMClient.chat: model=%s tier=%s tools=%s",
            model, model_tier, [t["function"]["name"] for t in (tools or [])],
        )

        annotated = _inject_cache_control(messages, model, system_only=system_only_cache)
        estimated_5m = 0 if system_only_cache else _estimate_5m_region_tokens(annotated)
        kwargs: dict = {"model": model, "messages": annotated, "temperature": 0}
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = tool_choice
            kwargs["parallel_tool_calls"] = False

        # Langfuse generation span for this chat call.
        generation = None
        if langfuse_parent:
            call_type = (
                CALL_TYPE_AGENT_SYNTHESIS if model_tier == "heavy"
                else CALL_TYPE_AGENT_TURN
            )
            generation = langfuse_parent.start_observation(as_type="generation",
                name=f"llm_chat_{call_type}",
                model=model,
                input={"message_count": len(messages), "tool_choice": str(tool_choice)},
                metadata={
                    "model_tier": model_tier,
                    "call_type": call_type,
                    "system_only_cache": system_only_cache,
                    "tools": [t["function"]["name"] for t in (tools or [])],
                },
            )

        # Retry on rate-limit errors with exponential backoff.
        # The agent loop makes several consecutive calls that together can exceed
        # the per-minute token limit on lower-tier API plans (e.g. 30k TPM).
        # Waiting and retrying is preferable to surfacing a 500 to the user.
        _retry_delays = [15, 30, 60]  # seconds between attempts
        for attempt, delay in enumerate([0] + _retry_delays):
            if delay:
                logger.warning(
                    "LiteLLMClient.chat: rate limit hit — retrying in %ds (attempt %d/%d)",
                    delay, attempt, len(_retry_delays) + 1,
                )
                time.sleep(delay)
            try:
                response = litellm.completion(**kwargs)
                break
            except litellm.RateLimitError:
                if attempt == len(_retry_delays):
                    raise  # all retries exhausted — propagate
        message = response.choices[0].message

        call_usage = CallUsage()
        if response.usage:
            call_type = (
                CALL_TYPE_AGENT_SYNTHESIS if model_tier == "heavy"
                else CALL_TYPE_AGENT_TURN
            )
            rec = cost_tracker.record(response.usage, model=model, call_type=call_type,
                                      estimated_5m_tokens=estimated_5m)
            call_usage = CallUsage.from_record(rec)

        # Parse tool calls — each tc.function.arguments is a JSON string
        parsed_tool_calls: list[ToolCall] = []
        if hasattr(message, "tool_calls") and message.tool_calls:
            for tc in message.tool_calls:
                try:
                    args = json.loads(tc.function.arguments)
                except (json.JSONDecodeError, AttributeError):
                    args = {}
                parsed_tool_calls.append(ToolCall(
                    id=tc.id,
                    name=tc.function.name,
                    arguments=args,
                ))

        content: str | None = message.content if hasattr(message, "content") else None
        logger.debug(
            "LiteLLMClient.chat: %d tool_calls, content=%s chars",
            len(parsed_tool_calls),
            len(content or ""),
        )

        if generation:
            generation.update(
                output={
                    "content": content[:500] if content else None,
                    "tool_calls": [{"name": tc.name, "arguments": tc.arguments} for tc in parsed_tool_calls],
                },
                usage_details=_build_langfuse_usage(response.usage),
                metadata=_build_cache_metadata(response.usage),
            ).end()

        return ChatResult(content=content, tool_calls=parsed_tool_calls, usage=call_usage)

    def stream_chat(
        self,
        messages: list[dict],
        model_tier: str = "heavy",
        tools: list[dict] | None = None,
        tool_choice: str = "none",
        langfuse_parent: Any = None,
    ) -> Iterator[str]:
        """
        Stream a multi-turn conversation, yielding text fragments as they arrive.

        Called by AgentService after the tool-calling loop ends to stream the
        final synthesis. Always called with tool_choice="none" to prevent the
        model from calling tools during synthesis.

        Args:
            messages:        Full conversation history (system + all tool turns).
            model_tier:      "heavy" (default) or "light".
            tools:           Tool definitions required by Anthropic when history has
                             tool_calls.
            tool_choice:     "none" prevents any tool calls (default for synthesis).
            langfuse_parent: Optional Langfuse trace/span for tracing.

        Yields:
            Text fragments, in order. None delta.content values are skipped.
        """
        model = self.get_model_name(model_tier)
        logger.info("LiteLLMClient.stream_chat: model=%s tier=%s", model, model_tier)

        # Langfuse generation span for synthesis streaming.
        generation = None
        if langfuse_parent:
            generation = langfuse_parent.start_observation(as_type="generation",
                name="llm_stream_synthesis",
                model=model,
                input={"message_count": len(messages)},
                metadata={
                    "model_tier": model_tier,
                    "call_type": CALL_TYPE_AGENT_SYNTHESIS,
                    "streaming": True,
                },
            )

        # Retry on rate-limit errors — same policy as chat().
        # If the synthesis call hits a rate limit we must retry the entire stream
        # from scratch (streaming responses cannot be resumed mid-way).
        _retry_delays = [15, 30, 60]
        for attempt, delay in enumerate([0] + _retry_delays):
            if delay:
                logger.warning(
                    "LiteLLMClient.stream_chat: rate limit hit — retrying in %ds (attempt %d/%d)",
                    delay, attempt, len(_retry_delays) + 1,
                )
                time.sleep(delay)
            try:
                kwargs: dict = {
                    "model": model,
                    # system_only=True: the synthesis context contains query-specific
                    # tool results that will never be re-read from cache by another
                    # request. Only cache the stable system prompt to avoid paying
                    # the 2× write rate for ephemeral data. (~$0.11 savings per query)
                    "messages": _inject_cache_control(messages, model, system_only=True),
                    "stream": True,
                    "stream_options": {"include_usage": True},
                    "temperature": 0,
                }
                if tools:
                    kwargs["tools"] = tools
                    kwargs["tool_choice"] = tool_choice
                response = litellm.completion(**kwargs)
                break
            except litellm.RateLimitError:
                if attempt == len(_retry_delays):
                    raise

        _stream_usage = None
        _answer_parts: list[str] = []
        try:
            for chunk in response:
                content: str | None = chunk.choices[0].delta.content
                if content is not None:
                    _answer_parts.append(content)
                    yield content
                if hasattr(chunk, "usage") and chunk.usage:
                    _stream_usage = chunk.usage
        except Exception as exc:
            logger.error("LiteLLMClient.stream_chat: error during chunk iteration — %s", exc, exc_info=True)
            raise
        if _stream_usage:
            # stream_chat() is synthesis-only (system_only cache) — all writes are 1h.
            rec = cost_tracker.record(_stream_usage, model=model, call_type=CALL_TYPE_AGENT_SYNTHESIS,
                                      estimated_5m_tokens=0)
            self._last_call_usage = CallUsage.from_record(rec)
        else:
            self._last_call_usage = CallUsage()

        if generation:
            generation.update(
                output={"answer_length": sum(len(p) for p in _answer_parts)},
                usage_details=_build_langfuse_usage(_stream_usage),
                metadata=_build_cache_metadata(_stream_usage),
            ).end()


# ── Factory ────────────────────────────────────────────────────────────────────

def get_llm_client() -> BaseLLM:
    """
    Factory function — construct the configured LLM client.

    Returns a LiteLLMClient configured from settings. Call this once at
    application startup and inject the result into your service classes;
    don't construct a new client per request.

    Returns:
        A BaseLLM instance ready to accept queries.
    """
    return LiteLLMClient()
