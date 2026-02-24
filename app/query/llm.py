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

import logging
import os
from abc import ABC, abstractmethod
from collections.abc import Iterator

import litellm

from app.config import settings

logger = logging.getLogger(__name__)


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
