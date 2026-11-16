"""An uncalibrated win rate must not affect rule-based strategy triggers."""

import math

import pytest
from test_strategy_signal_snapshot import _call_feature_components

from app.services.strategy_signal import strategy_generator
from app.services.strategy_signal.config_loader import load_strategy_signal_config
from app.services.strategy_signal.scoring_engine import DirectionScores, DirectionScoringEngine
from app.services.strategy_signal.setup_lifecycle import (
    apply_lifecycle_to_decision,
    evaluate_setup_lifecycle,
)
from app.services.strategy_signal.strategy_generator import StrategyGenerator


def scores(side, rr):
    return DirectionScores(
        data_quality_score=100,
        long_score=90 if side == "long" else 10,
        short_score=90 if side == "short" else 10,
        neutral_score=10,
        confidence=80,
        conflict_score=0,
        rr_long=rr if side == "long" else 2,
        rr_short=rr if side == "short" else 2,
        long_penalty=0,
        short_penalty=0,
    )


@pytest.mark.parametrize("side", ["long", "short"])
@pytest.mark.parametrize("fake_probability", [None, 0, 0.4, 1, "invalid-old-value"])
def test_trigger_at_minimum_rr_ignores_historical_probability(monkeypatch, side, fake_probability):
    monkeypatch.setattr(
        strategy_generator, "evaluate_strong_trend_follow", lambda *args: {"ready": False}
    )
    snapshot = {
        f"{side}_setup_ready": True,
        f"{side}_trigger_ready": True,
        "setup_probability": fake_probability,
    }
    result = StrategyGenerator(load_strategy_signal_config())._state(snapshot, scores(side, 1.5))
    assert result["state"] == f"{side.upper()}_TRIGGERED"


@pytest.mark.parametrize("side", ["long", "short"])
@pytest.mark.parametrize("rr", [None, 0, 1.49, math.nan, math.inf])
def test_normal_or_strong_trigger_never_bypasses_minimum_rr(monkeypatch, side, rr):
    snapshot = {f"{side}_setup_ready": True, f"{side}_trigger_ready": True}
    monkeypatch.setattr(
        strategy_generator, "evaluate_lower_tf_trigger", lambda *args: {"missing": False}
    )
    generator = StrategyGenerator(load_strategy_signal_config())
    monkeypatch.setattr(
        strategy_generator, "evaluate_strong_trend_follow", lambda *args: {"ready": False}
    )
    normal = generator._state(snapshot, scores(side, rr))
    assert not normal["state"].endswith("TRIGGERED")
    monkeypatch.setattr(
        strategy_generator,
        "evaluate_strong_trend_follow",
        lambda *args: {
            "ready": True,
            "state": "TREND_FOLLOW_TRIGGERED",
            "entry_mode": "strong_trend_chase",
        },
    )
    strong = generator._state(snapshot, scores(side, rr))
    assert not strong["state"].endswith("TRIGGERED")
    assert strong.get("blocking_gates")


@pytest.mark.parametrize("side", ["long", "short"])
def test_strong_trend_keeps_its_trigger_when_rr_is_valid(monkeypatch, side):
    monkeypatch.setattr(
        strategy_generator,
        "evaluate_strong_trend_follow",
        lambda *args: {
            "ready": True,
            "state": "TREND_FOLLOW_TRIGGERED",
            "entry_mode": "strong_trend_chase",
        },
    )
    result = StrategyGenerator(load_strategy_signal_config())._state({}, scores(side, 1.5))
    assert result["state"] == "TREND_FOLLOW_TRIGGERED"


@pytest.mark.parametrize("side", ["long", "short"])
@pytest.mark.parametrize("strong", [False, True])
def test_missing_required_lower_period_cannot_trigger(monkeypatch, side, strong):
    monkeypatch.setattr(
        strategy_generator,
        "evaluate_strong_trend_follow",
        lambda *args: {"ready": strong, "state": "TREND_FOLLOW_TRIGGERED"},
    )
    snapshot = {
        "timeframe": "4h",
        "lower_tf_payload": None,
        f"{side}_setup_ready": True,
        f"{side}_trigger_ready": True,
    }
    generator = StrategyGenerator(load_strategy_signal_config())
    assert generator._state(snapshot, scores(side, 2))["state"] == "WAIT_LOWER_TF_CONFIRMATION"
    snapshot["lower_tf_payload"] = {"cache_state": "fresh"}
    assert generator._state(snapshot, scores(side, 2))["state"].endswith("TRIGGERED")


@pytest.mark.parametrize("side", ["long", "short"])
@pytest.mark.parametrize(
    "rr,expected",
    [
        (1.0, "WAIT_PULLBACK_CONFIRMATION"),
        (1.49996, "WAIT_PULLBACK_CONFIRMATION"),
        (1.5, "TRIGGERED"),
    ],
)
def test_frozen_trigger_also_respects_the_minimum_rr(side, rr, expected):
    entry = 100
    stop = 96 if side == "long" else 104
    target = entry + 4 * rr if side == "long" else entry - 4 * rr
    setup = {
        "direction": side,
        "entry_price": entry,
        "stop_price": stop,
        "take_profit_1": target,
        "take_profit_2": 110 if side == "long" else 90,
        "last_lifecycle_state": f"{side.upper()}_TRIGGERED",
    }
    result = evaluate_setup_lifecycle(
        setup, {"current_price": entry, "atr_14": 2}, load_strategy_signal_config()
    )
    assert result["state"] == (f"{side.upper()}_TRIGGERED" if expected == "TRIGGERED" else expected)
    if expected != "TRIGGERED":
        decision = {"strategy_state": f"{side.upper()}_TRIGGERED", "strategy_permission": "allow"}
        applied = apply_lifecycle_to_decision(
            decision, setup, result, load_strategy_signal_config()
        )
        assert applied["strategy_state"] == "WAIT_PULLBACK_CONFIRMATION"
        assert applied["strategy_permission"] == "conditional"


def test_frozen_trigger_cannot_override_the_current_decision_gate():
    decision = {"strategy_state": "WAIT_LONG_CONFIRMATION", "strategy_permission": "conditional"}
    setup = {"direction": "long", "entry_price": 100, "stop_price": 96}
    lifecycle = {"state": "LONG_TRIGGERED", "reason": "old frozen state"}
    applied = apply_lifecycle_to_decision(decision, setup, lifecycle, load_strategy_signal_config())
    assert applied["strategy_state"] == "WAIT_LONG_CONFIRMATION"
    assert applied["strategy_permission"] == "conditional"


@pytest.mark.parametrize("current_bias", ["short", "risk_off", "neutral"])
def test_frozen_plan_cannot_replace_opposite_or_risk_off_current_decision(current_bias):
    decision = {
        "strategy_state": "SHORT_TRIGGERED" if current_bias == "short" else "RISK_OFF",
        "strategy_bias": current_bias,
        "strategy_permission": "allow" if current_bias == "short" else "blocked",
        "primary_strategy": {"direction": current_bias},
    }
    setup = {"direction": "long", "entry_price": 100, "stop_price": 96}
    applied = apply_lifecycle_to_decision(
        decision, setup, {"state": "LONG_TRIGGERED"}, load_strategy_signal_config()
    )
    assert applied["strategy_state"] == decision["strategy_state"]
    assert applied["strategy_bias"] == current_bias
    assert applied["primary_strategy"] == decision["primary_strategy"]
    assert applied["strategy_permission"] == decision["strategy_permission"]
    assert applied["active_setup"] is None and applied["historical_setup"] == setup


def test_risk_reward_subscores_are_not_reinterpreted_as_ratios_or_probabilities():
    config = {
        "long_weights": {"long_risk_reward": 1},
        "short_weights": {"short_risk_reward": 1},
        "neutral_weights": {},
        "data_quality_weights": {},
    }
    engine = DirectionScoringEngine(config)
    a = engine.compute({"long_risk_reward": 60, "short_risk_reward": 40, "setup_probability": 0.01})
    b = engine.compute({"long_risk_reward": 60, "short_risk_reward": 40, "setup_probability": 0.99})
    assert (a.long_score, a.short_score) == (60, 40) == (b.long_score, b.short_score)


def test_new_features_have_no_uncalibrated_probability():
    features = _call_feature_components(indicators={})
    assert "setup_probability" not in features
    versions = load_strategy_signal_config()["model_versions"]
    assert versions["strategy_model"] == "strategy-signal-v1.7-real-momentum-v3"
    assert versions["scoring_engine"] == "direction-scoring-v1.7-real-momentum-v3"
