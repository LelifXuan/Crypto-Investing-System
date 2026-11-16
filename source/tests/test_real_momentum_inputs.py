"""The three strategy horizons must use real, contiguous, closed prices."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.quant.indicators import macd_series, rsi_wilder_series
from app.services.closed_candles import REFERENCE_INPUT_CONTRACT
from app.services.strategy_signal import service as strategy_service
from app.services.strategy_signal import snapshot_builder as builder_module
from app.services.strategy_signal.confidence_dimensions import build_confidence_report
from app.services.strategy_signal.config_loader import load_strategy_signal_config
from app.services.strategy_signal.momentum import build_momentum_inputs
from app.services.strategy_signal.scoring_engine import DirectionScores
from app.services.strategy_signal.setup_lifecycle import evaluate_strong_trend_follow
from app.services.strategy_signal.snapshot_builder import (
    StrategySnapshotBuilder,
    _compute_momentum_at_scale,
)
from app.services.strategy_signal.strategy_generator import StrategyGenerator

START = datetime(2026, 1, 1, tzinfo=UTC)
NOW = START + timedelta(days=40)


def analysis(count=180, *, flat=False):
    candles = []
    for index in range(count):
        price = (
            Decimal("100")
            if flat
            else (Decimal("100") + Decimal(index) / 10 + Decimal(index % 7 - 3) / 4)
        )
        candles.append(
            {
                "candle_id": index + 1,
                "instrument_id": "BTC-USDT",
                "timeframe": "1h",
                "ts_open": (START + timedelta(hours=index)).isoformat(),
                "open": str(price),
                "high": str(price + 1),
                "low": str(price - 1),
                "close": str(price),
                "volume": "100",
                "source": "gateio",
            }
        )
    return {
        "cache_state": "fresh",
        "decision_state": "ready",
        "candle_contract_version": REFERENCE_INPUT_CONTRACT,
        "publication_id": "analysis:" + "a" * 32,
        "candles": candles,
    }


def calculate(payload):
    return build_momentum_inputs(
        payload,
        instrument="BTC-USDT",
        timeframe="1h",
        now=NOW,
        config=load_strategy_signal_config(),
    )


def test_horizons_use_distinct_wilder_rsi_and_standard_macd_offsets():
    data = analysis()
    inputs, meta = calculate(data)
    prices = [Decimal(row["close"]) for row in data["candles"]]
    histogram = macd_series(prices, 12, 26, 9).histogram.series
    assert meta["status"] == "ready"
    assert len(meta["input_hash"]) == 64
    assert meta["publication_id"] == data["publication_id"]
    for name, period in (("short", 5), ("mid", 20), ("long", 60)):
        rsi = rsi_wilder_series(prices, period).series
        assert inputs[f"rsi_{name}"] == pytest.approx(float(rsi[-1]))
        assert inputs[f"rsi_history_{name}"] == pytest.approx([float(x) for x in rsi[-90:]])
        assert inputs[f"macd_{name}"] == pytest.approx(float(histogram[-1]))
        assert inputs[f"macd_prev_{name}"] == pytest.approx(float(histogram[-1 - period]))
    assert len({inputs[f"rsi_{name}"] for name in ("short", "mid", "long")}) == 3


def test_short_history_suspends_only_horizons_without_enough_evidence():
    inputs, meta = calculate(analysis(100))
    assert meta["status"] == "partial"
    assert meta["scales"]["short"]["status"] == "ready"
    assert meta["scales"]["mid"]["status"] == "unavailable"
    assert meta["scales"]["long"]["status"] == "unavailable"
    assert "rsi_short" in inputs and "rsi_mid" not in inputs and "rsi_long" not in inputs


def test_flat_price_rsi_is_undefined_not_a_fabricated_neutral_score():
    inputs, meta = calculate(analysis(flat=True))
    assert inputs == {}
    assert meta["status"] == "unavailable"
    assert all(
        v["reason"] == "rsi_history_incomplete_or_undefined" for v in meta["scales"].values()
    )


@pytest.mark.parametrize("case", ["unverified", "gap", "future", "wrong_symbol"])
def test_unverified_discontinuous_or_forming_candles_never_feed_momentum(case):
    payload = analysis()
    if case == "unverified":
        payload["candle_contract_version"] = None
    elif case == "gap":
        del payload["candles"][100]
    elif case == "future":
        payload["candles"][-1]["ts_open"] = NOW.isoformat()
    else:
        payload["candles"][-1]["instrument_id"] = "ETH-USDT"
    inputs, meta = calculate(payload)
    assert inputs == {}
    assert meta["status"] == "unavailable"


def test_missing_or_invalid_momentum_inputs_do_not_become_fixed_scores():
    assert _compute_momentum_at_scale(
        rsi=50, macd_hist=1, macd_prev=0, rsi_history=[50.0] * 89
    ) == (None, None)
    assert _compute_momentum_at_scale(
        rsi=50, macd_hist=1, macd_prev=0, rsi_history=[50.0] * 89 + [float("nan")]
    ) == (None, None)


@pytest.mark.parametrize("rsi", [17, 44, 71])
def test_momentum_baseline_is_symmetric_without_macd_change(rsi):
    bullish, bearish = _compute_momentum_at_scale(
        rsi=rsi, macd_hist=1, macd_prev=1, rsi_history=list(range(90))
    )
    assert bullish + bearish == pytest.approx(100.0)
    if rsi == 44:
        assert bullish == pytest.approx(50.0)
        assert bearish == pytest.approx(50.0)


def test_incomplete_momentum_suspends_entry_and_remains_missing_in_evidence():
    snapshot = {
        "momentum_evidence": {"required_missing": ["long"]},
        "momentum_short": 90,
        "momentum_mid": 80,
        "momentum_long": None,
        "momentum_short_bearish": 20,
        "momentum_mid_bearish": 25,
        "momentum_long_bearish": None,
        "current_price": 100,
        "long_entry": 100,
        "long_stop": 90,
        "long_tp1": 120,
        "long_tp2": 130,
        "short_entry": 100,
        "short_stop": 110,
        "short_tp1": 80,
        "short_tp2": 70,
        "long_setup_ready": True,
        "long_trigger_ready": True,
    }
    scores = DirectionScores(
        data_quality_score=100,
        long_score=95,
        short_score=10,
        neutral_score=10,
        confidence=90,
        conflict_score=0,
        rr_long=2,
        rr_short=2,
        long_penalty=0,
        short_penalty=0,
    )
    decision = StrategyGenerator(load_strategy_signal_config()).build_decision(snapshot, scores)
    assert decision["strategy_state"] == "OBSERVE"
    assert decision["strategy_permission"] == "observe_only"
    assert any("长期动量" in reason for reason in decision["no_trade_reasons"])
    evidence = next(item for item in decision["evidence_matrix"] if item["name"] == "动量与成交")
    assert evidence["long_score"] is None and evidence["short_score"] is None
    report = build_confidence_report(snapshot, scores)
    bucket = next(item for item in report["confidence_buckets"] if item["key"] == "momentum")
    assert bucket["score"] is None and bucket["missing"] is True
    trend = evaluate_strong_trend_follow("long", snapshot)
    assert trend["ready"] is False
    assert (
        next(item for item in trend["diagnostics"] if item["code"] == "strong_trend_momentum")[
            "status"
        ]
        == "missing"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("lifecycle_state", ["LONG_TRIGGERED", "STOP_HIT"])
async def test_missing_momentum_pauses_entry_but_preserves_stop_exit(monkeypatch, lifecycle_state):
    config = load_strategy_signal_config()
    snapshot = {
        "instrument_id": "btc-usdt-perp",
        "timeframe": "1h",
        "current_price": "100",
        "momentum_evidence": {"required_missing": ["long"]},
        "momentum_short": 90,
        "momentum_mid": 80,
        "momentum_long": None,
        "momentum_short_bearish": 20,
        "momentum_mid_bearish": 25,
        "momentum_long_bearish": None,
        "long_entry": 100,
        "long_stop": 90,
        "long_tp1": 120,
        "long_tp2": 130,
        "short_entry": 100,
        "short_stop": 110,
        "short_tp1": 80,
        "short_tp2": 70,
        **{key: 100 for key in config["data_quality_weights"]},
    }
    monkeypatch.setattr(
        strategy_service.StrategySnapshotBuilder, "build", AsyncMock(return_value=snapshot)
    )
    monkeypatch.setattr(
        strategy_service,
        "evaluate_setup_lifecycle",
        lambda *_: {"state": lifecycle_state, "is_terminal": lifecycle_state == "STOP_HIT"},
    )
    monkeypatch.setattr(
        strategy_service,
        "apply_lifecycle_to_decision",
        lambda decision, *_: {
            **decision,
            "strategy_state": lifecycle_state,
            "setup_lifecycle": {"state": lifecycle_state},
        },
    )
    monkeypatch.setattr(strategy_service.ReviewEngine, "build_review", AsyncMock(return_value={}))
    monkeypatch.setattr(strategy_service.IterationEngine, "proposals_for_review", lambda *_: [])
    service = strategy_service.StrategySignalService(object())
    service._get_active_setup = AsyncMock(
        return_value={
            "setup_id": "frozen",
            "last_lifecycle_state": "SETUP_DETECTED",
        }
    )
    service._update_setup_state = AsyncMock()
    service._auto_save = AsyncMock()
    result = await service.build_bundle_uncached("btc-usdt-perp", "1h")
    decision = result["decision"]
    if lifecycle_state == "LONG_TRIGGERED":
        assert decision["strategy_state"] == "OBSERVE"
        assert decision["setup_lifecycle"]["paused_for_momentum"] is True
        service._update_setup_state.assert_not_awaited()
        service._auto_save.assert_not_awaited()
    else:
        assert decision["strategy_state"] == "STOP_HIT"
        service._update_setup_state.assert_awaited_once_with("frozen", "STOP_HIT")


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [100, 180])
async def test_snapshot_builder_uses_verified_candle_horizons(monkeypatch, count):
    payload = analysis(count)
    latest_hour = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    for index, row in enumerate(payload["candles"]):
        row["instrument_id"] = "btc-usdt-perp"
        row["ts_open"] = (latest_hour - timedelta(hours=count - index)).isoformat()
    bundle = SimpleNamespace(model_dump=lambda **_: payload)
    blank = SimpleNamespace(model_dump=lambda **_: {"cache_state": "fresh"})
    monkeypatch.setattr(
        builder_module.AnalysisBundleService, "get_bundle", AsyncMock(return_value=bundle)
    )
    monkeypatch.setattr(
        builder_module.AlertsBundleService, "get_bundle", AsyncMock(return_value=blank)
    )
    monkeypatch.setattr(
        builder_module.MonitoringDashboardService, "get_bundle", AsyncMock(return_value=blank)
    )
    monkeypatch.setattr(
        builder_module.MarketContextBuilder,
        "get_context",
        AsyncMock(return_value=SimpleNamespace()),
    )
    monkeypatch.setattr(StrategySnapshotBuilder, "_structure_payload", AsyncMock(return_value={}))
    monkeypatch.setattr(
        StrategySnapshotBuilder, "_load_lower_tf_snapshot", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(StrategySnapshotBuilder, "_persist_strategy_cache", AsyncMock())
    result = await StrategySnapshotBuilder(object()).build("btc-usdt-perp", "1h")
    inputs, meta = build_momentum_inputs(
        payload,
        instrument="btc-usdt-perp",
        timeframe="1h",
        now=datetime.now(UTC),
        config=load_strategy_signal_config(),
    )
    expected, _ = _compute_momentum_at_scale(
        rsi=inputs["rsi_short"],
        macd_hist=inputs["macd_short"],
        macd_prev=inputs["macd_prev_short"],
        rsi_history=inputs["rsi_history_short"],
    )
    assert result["momentum_short"] == expected
    assert result["momentum_evidence"]["input_hash"] == meta["input_hash"]
    if count == 100:
        assert result["momentum_evidence"]["required_missing"] == ["long", "mid"]
        assert result["momentum_mid"] is None and result["momentum_long"] is None
    else:
        assert result["momentum_evidence"]["required_missing"] == []
        assert all(result[f"momentum_{scale}"] is not None for scale in ("short", "mid", "long"))
