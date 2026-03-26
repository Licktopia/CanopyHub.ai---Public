"""Tests for query/tier_config.py — quality/cost tier resolution."""

import pytest

from shared.models.schemas import QualityTier
from query.tier_config import TierConfig, resolve_tier


def test_resolve_tier_deep():
    cfg = resolve_tier(QualityTier.DEEP)
    assert isinstance(cfg, TierConfig)
    assert cfg.max_turns == 15
    assert cfg.nudge_turn is None
    assert cfg.default_n_results == 10
    assert cfg.top_k_rerank == 15
    assert cfg.synthesis_model_tier == "heavy"
    assert cfg.include_conversation_history is True
    assert cfg.synthesis_condensing is False
    assert cfg.history_condensing is False
    assert cfg.suggested_followups is False
    assert cfg.allow_continuation is True


def test_resolve_tier_analytical():
    cfg = resolve_tier(QualityTier.ANALYTICAL)
    assert cfg.max_turns == 8
    assert cfg.nudge_turn is None
    assert cfg.default_n_results == 8
    assert cfg.top_k_rerank == 12
    assert cfg.synthesis_model_tier == "heavy"
    assert cfg.include_conversation_history is True
    assert cfg.synthesis_condensing is True
    assert cfg.history_condensing is True
    assert cfg.condense_after_turn == 3
    assert cfg.suggested_followups is True
    assert cfg.allow_continuation is True


def test_resolve_tier_focused():
    cfg = resolve_tier(QualityTier.FOCUSED)
    assert cfg.max_turns == 4
    assert cfg.nudge_turn == 3
    assert cfg.default_n_results == 8
    assert cfg.top_k_rerank == 10
    assert cfg.synthesis_model_tier == "light"
    assert cfg.include_conversation_history is True
    assert cfg.synthesis_condensing is True
    assert cfg.history_condensing is False
    assert cfg.condense_after_turn is None
    assert cfg.suggested_followups is True
    assert cfg.allow_continuation is False


def test_resolve_tier_quick():
    cfg = resolve_tier(QualityTier.QUICK)
    assert cfg.max_turns == 1
    assert cfg.nudge_turn is None
    assert cfg.default_n_results == 10
    assert cfg.top_k_rerank == 10
    assert cfg.synthesis_model_tier == "light"
    assert cfg.include_conversation_history is False
    assert cfg.synthesis_condensing is False
    assert cfg.suggested_followups is False
    assert cfg.allow_continuation is False


def test_all_tiers_resolve():
    """Every QualityTier enum value must have a corresponding config."""
    for tier in QualityTier:
        cfg = resolve_tier(tier)
        assert cfg.max_turns >= 1
        assert cfg.default_n_results >= 1
        assert cfg.top_k_rerank >= 1
        assert cfg.synthesis_model_tier in ("heavy", "light")


def test_tier_config_is_frozen():
    """TierConfig instances should be immutable."""
    cfg = resolve_tier(QualityTier.FOCUSED)
    with pytest.raises(AttributeError):
        cfg.max_turns = 99  # type: ignore[misc]
