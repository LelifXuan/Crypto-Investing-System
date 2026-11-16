"""Unavailable divergence data must never masquerade as neutral observations."""

import pytest

from app.schemas.market import TechnicalRiskDivergenceRead
from app.services.divergence import DivergenceService
from app.services.strategy_signal.confidence_dimensions import build_confidence_report
from app.services.strategy_signal.config_loader import load_strategy_signal_config
from app.services.strategy_signal.scoring_engine import DirectionScoringEngine
from app.services.strategy_signal.strategy_generator import StrategyGenerator
from app.services.technical_risk import build_divergence_risk, score_divergence_for_snapshot


@pytest.mark.parametrize(
    "summary",
    [
        None,
        {},
        {"overall": {"score": 0, "confidence": 0, "message": "insufficient_data"}, "signals": []},
        {"overall": {"score": 0, "confidence": 0, "message": "insufficient_pivots"}, "signals": []},
        {"overall": {"score": float("nan"), "confidence": 0}, "signals": []},
        {"overall": {"score": 0, "confidence": 0}, "signals": [None]},
    ],
)
def test_unavailable_does_not_become_a_neutral_or_complete_observation(summary):
    risk = build_divergence_risk(summary)
    assert risk["status"] == "unavailable"
    assert risk["direction"] is risk["score"] is risk["confidence"] is None
    assert "无法评估" in risk["summary"]
    assert TechnicalRiskDivergenceRead.model_validate(risk).status == "unavailable"
    scores = score_divergence_for_snapshot(risk)
    assert scores == {
        "technical_risk_availability": 0.0,
        "divergence_support_long": None,
        "divergence_support_short": None,
        "opposite_divergence_risk_score": None,
    }


def test_real_insufficient_candles_remain_unavailable():
    summary = DivergenceService().analyze("btc-usdt-perp", "4h", [])
    assert summary["overall"]["availability_reason"] == "insufficient_data"
    assert summary["overall"]["score"] is summary["overall"]["confidence"] is None
    assert build_divergence_risk(summary)["status"] == "unavailable"
    assert TechnicalRiskDivergenceRead().status == "unavailable"
    assert TechnicalRiskDivergenceRead().score is None


def test_valid_neutral_observation_remains_available():
    summary = {
        "overall": {"tone": "neutral", "score": 0, "confidence": 0, "message": "未发现背离"},
        "signals": [],
    }
    risk = build_divergence_risk(summary)
    assert risk["status"] == "none" and risk["direction"] == "neutral"
    assert score_divergence_for_snapshot(risk)["technical_risk_availability"] == 100


def test_missing_risk_is_visible_and_does_not_inflate_data_quality():
    missing = score_divergence_for_snapshot(build_divergence_risk(None))
    valid = score_divergence_for_snapshot(
        build_divergence_risk({"overall": {"score": 0, "confidence": 0}, "signals": []})
    )
    base = {
        "candle_completeness": 100,
        "candle_freshness": 100,
        "multi_timeframe_availability": 100,
        "macro_event_availability": 100,
        "execution_quality": 100,
    }
    engine = DirectionScoringEngine(load_strategy_signal_config())
    missing_score = engine.compute({**base, **missing})
    valid_score = engine.compute({**base, **valid})
    assert valid_score.data_quality_score - missing_score.data_quality_score == pytest.approx(10)
    report = build_confidence_report({**base, **missing}, missing_score)
    risk_bucket = next(
        item for item in report["confidence_buckets"] if item["key"] == "technical_risk"
    )
    assert (
        risk_bucket["missing"]
        and risk_bucket["score"] is None
        and risk_bucket["impact"] == "missing"
    )
    generator = StrategyGenerator(load_strategy_signal_config())
    evidence = next(
        item
        for item in generator._evidence_matrix({**base, **missing}, missing_score)
        if item["name"] == "背离风险"
    )
    assert evidence["long_score"] is evidence["short_score"] is None
    assert (
        generator._components({**base, **missing}, missing_score)["divergence_support_long"] is None
    )
