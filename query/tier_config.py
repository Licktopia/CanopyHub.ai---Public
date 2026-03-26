"""
Quality/cost tier configuration for agent queries.

Each tier defines a set of parameters that control how thorough (and expensive)
the agent's research loop is. The user selects a tier in the frontend; the
agent service resolves it to a TierConfig and uses those values throughout
the request lifecycle.

Four tiers:
  - deep:       Exhaustive research. More turns, full context at synthesis,
                Sonnet for the final answer. For complex multi-document questions
                where missing information is unacceptable.
  - analytical: Thorough research for most queries. Fewer turns, condensed
                history and synthesis context, Sonnet for the final answer.
                Nudges the agent to finish research from turn 5 onwards,
                escalating to a final warning on the penultimate turn.
  - focused:    Brief multi-turn research with Haiku synthesis. Supports
                follow-up questions. Good balance of cost and capability.
  - quick:      Fast lookups. Single retrieval turn, Haiku synthesis. For
                simple factual questions ("what's the compliance deadline?").
"""

from dataclasses import dataclass

from shared.config import settings
from shared.models.schemas import QualityTier


@dataclass(frozen=True)
class TierConfig:
    """
    Resolved parameters for a single quality tier.

    All fields have concrete values — no Nones. The agent service reads these
    directly instead of consulting settings for per-request parameters.

    Tunable fields (max_turns, default_n_results, top_k_rerank) are read from
    settings at resolve time so they can be overridden via env vars:
      TIER_DEEP_MAX_TURNS, TIER_DEEP_DEFAULT_N_RESULTS, TIER_DEEP_TOP_K_RERANK, etc.
    """
    # Agent loop
    max_turns: int
    nudge_turn: int | None          # Inject "consider finishing" message after this turn; None = no nudge
    default_n_results: int          # Default excerpts per query_documents call

    # Retrieval
    top_k_rerank: int               # Chunks kept after cross-encoder reranking

    # Context
    include_conversation_history: bool  # Send prior Q&A pairs for follow-up awareness

    # Synthesis
    synthesis_model_tier: str       # "heavy" (Sonnet) or "light" (Haiku)
    synthesis_condensing: bool      # Rebuild synthesis as clean [system, user] from _all_sources
    history_condensing: bool        # Condense older tool results after condense_after_turn
    condense_after_turn: int | None # Turn number after which to condense; None = never

    # Post-answer
    suggested_followups: bool       # Append follow-up suggestion instructions to system prompt

    # Continuation
    allow_continuation: bool        # Offer "Continue Researching?" when forced synthesis fires


def resolve_tier(tier: QualityTier) -> TierConfig:
    """
    Return the TierConfig for a quality tier.

    Tunable parameters (max_turns, default_n_results, top_k_rerank) are read
    from settings so they can be overridden via env vars without code changes.
    Structural parameters (condensing, model tier, nudge timing) remain fixed.
    """
    if tier == QualityTier.DEEP:
        return TierConfig(
            max_turns=settings.tier_deep_max_turns,
            nudge_turn=None,
            default_n_results=settings.tier_deep_default_n_results,
            top_k_rerank=settings.tier_deep_top_k_rerank,
            include_conversation_history=True,
            synthesis_model_tier="heavy",
            synthesis_condensing=False,
            history_condensing=False,
            condense_after_turn=None,
            suggested_followups=False,
            allow_continuation=True,
        )
    elif tier == QualityTier.ANALYTICAL:
        return TierConfig(
            max_turns=settings.tier_analytical_max_turns,
            nudge_turn=None,  # No nudge — user controls stopping via continuation choice
            default_n_results=settings.tier_analytical_default_n_results,
            top_k_rerank=settings.tier_analytical_top_k_rerank,
            include_conversation_history=True,
            synthesis_model_tier="heavy",
            synthesis_condensing=True,
            history_condensing=True,
            condense_after_turn=3,
            suggested_followups=True,
            allow_continuation=True,
        )
    elif tier == QualityTier.FOCUSED:
        return TierConfig(
            max_turns=settings.tier_focused_max_turns,
            nudge_turn=settings.tier_focused_max_turns - 1,
            default_n_results=settings.tier_focused_default_n_results,
            top_k_rerank=settings.tier_focused_top_k_rerank,
            include_conversation_history=True,
            synthesis_model_tier="light",
            synthesis_condensing=True,
            history_condensing=False,
            condense_after_turn=None,
            suggested_followups=True,
            allow_continuation=False,
        )
    elif tier == QualityTier.QUICK:
        return TierConfig(
            max_turns=settings.tier_quick_max_turns,
            nudge_turn=None,
            default_n_results=settings.tier_quick_default_n_results,
            top_k_rerank=settings.tier_quick_top_k_rerank,
            include_conversation_history=False,
            synthesis_model_tier="light",
            synthesis_condensing=False,
            history_condensing=False,
            condense_after_turn=None,
            suggested_followups=False,
            allow_continuation=False,
        )
    else:
        raise KeyError(f"Unknown quality tier: {tier}")
