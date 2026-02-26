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
    from app.query.llm import get_llm_client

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

import litellm

from app.config import settings

logger = logging.getLogger(__name__)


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
        tool_choice: str = "auto",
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
    ) -> Iterator[str]:
        """
        Stream a multi-turn conversation, yielding text fragments as they arrive.

        Used by AgentService to stream the final synthesis after the tool-calling
        loop ends. Unlike chat(), stream_chat() never receives tool definitions —
        it is called exclusively for the synthesis step (tools=None).

        The full message history (including all tool results) is passed in so
        Claude has the complete evidence base when writing its final answer.

        Args:
            messages:   Full conversation history in OpenAI message format.
            model_tier: "heavy" (default) or "light".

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

    def query(
        self,
        system_prompt: str,
        user_message: str,
        model_tier: str = "heavy",
    ) -> str:
        """
        Send a query to the LLM and return the complete response text.

        Uses litellm.completion() which blocks until the full response arrives.
        For long legal-document answers, this can take several seconds.
        Wrap in asyncio.to_thread() when calling from an async FastAPI handler.

        Args:
            system_prompt: Built by prompts.build_system_prompt().
            user_message:  Built by prompts.build_user_message().
            model_tier:    "heavy" (default) or "light".

        Returns:
            Complete response text, or an empty string if the LLM returned
            no content (should not happen in practice, but guards against
            None from the provider SDK).
        """
        model = self.get_model_name(model_tier)
        logger.info("LiteLLM query: model=%s tier=%s", model, model_tier)

        response = litellm.completion(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
        )
        content: str | None = response.choices[0].message.content
        logger.debug("LiteLLM response: %d chars", len(content or ""))
        return content or ""

    def stream_query(
        self,
        system_prompt: str,
        user_message: str,
        model_tier: str = "heavy",
    ) -> Iterator[str]:
        """
        Stream a query, yielding text fragments as they arrive.

        Uses litellm.completion(stream=True). Each yielded value is one or
        more characters. The SSE endpoint in api/query.py can forward these
        directly to the browser without buffering the full response.

        Args:
            system_prompt: Built by prompts.build_system_prompt().
            user_message:  Built by prompts.build_user_message().
            model_tier:    "heavy" (default) or "light".

        Yields:
            Text fragments from the LLM response, in order.
            None delta.content values (e.g. the final [DONE] chunk) are
            silently skipped so callers never receive None.
        """
        model = self.get_model_name(model_tier)
        logger.info("LiteLLM stream_query: model=%s tier=%s", model, model_tier)

        response = litellm.completion(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
            stream=True,
        )
        for chunk in response:
            content: str | None = chunk.choices[0].delta.content
            if content is not None:
                yield content


    def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        tool_choice: str = "auto",
        model_tier: str = "heavy",
    ) -> ChatResult:
        """
        Send a multi-turn conversation with optional tool definitions.

        Uses litellm.completion() with the full message list. LiteLLM translates
        OpenAI-format tool schemas to Anthropic's format automatically, so the
        agent service can use one schema format for all providers.

        When tools is None, tool_choice is not sent so Claude cannot call any
        tools — use this for the forced-synthesis call after max_turns is reached.

        Args:
            messages:    Full conversation history (system + user + assistant + tool).
            tools:       OpenAI-format tool definitions. None = no tools available.
            tool_choice: "auto" (Claude decides) or "none" (force text answer).
            model_tier:  "heavy" (default) or "light".

        Returns:
            ChatResult with content and/or tool_calls parsed from the response.
        """
        model = self.get_model_name(model_tier)
        logger.info(
            "LiteLLMClient.chat: model=%s tier=%s tools=%s",
            model, model_tier, [t["function"]["name"] for t in (tools or [])],
        )

        kwargs: dict = {"model": model, "messages": messages}
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = tool_choice
            # Prevent Claude from calling multiple tools in a single response.
            # parallel_tool_calls=False is the OpenAI-format parameter; LiteLLM
            # maps it to Anthropic's disable_parallel_tool_use as a top-level kwarg
            # (distinct from embedding it inside the tool_choice dict, which LiteLLM
            # does not forward correctly).
            kwargs["parallel_tool_calls"] = False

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
        return ChatResult(content=content, tool_calls=parsed_tool_calls)

    def stream_chat(
        self,
        messages: list[dict],
        model_tier: str = "heavy",
    ) -> Iterator[str]:
        """
        Stream a multi-turn conversation, yielding text fragments as they arrive.

        Called by AgentService after the tool-calling loop ends to stream the
        final synthesis. No tool definitions are passed — this is a pure
        text-generation call over the full conversation history.

        Args:
            messages:   Full conversation history (system + all tool turns).
            model_tier: "heavy" (default) or "light".

        Yields:
            Text fragments, in order. None delta.content values are skipped.
        """
        model = self.get_model_name(model_tier)
        logger.info("LiteLLMClient.stream_chat: model=%s tier=%s", model, model_tier)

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
                response = litellm.completion(
                    model=model,
                    messages=messages,
                    stream=True,
                )
                break
            except litellm.RateLimitError:
                if attempt == len(_retry_delays):
                    raise

        try:
            for chunk in response:
                content: str | None = chunk.choices[0].delta.content
                if content is not None:
                    yield content
        except Exception as exc:
            logger.error("LiteLLMClient.stream_chat: error during chunk iteration — %s", exc, exc_info=True)
            raise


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
