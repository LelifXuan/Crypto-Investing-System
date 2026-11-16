"""A 60-day gold drawdown must come from a complete daily price window."""

from datetime import UTC, datetime, timedelta, timezone

import pytest
from test_gold_workbench import _decisions

from app.services.xaut_market_state import build_xaut_market_state_from_candles


def _candles(count):
    start = datetime(2026, 1, 1, tzinfo=UTC)
    return [
        {
            "ts_open": start + timedelta(days=index),
            "open": 100,
            "high": 101,
            "low": 79 if index == count - 1 else 99,
            "close": 80 if index == count - 1 else 100,
            "volume": 1,
            "source": "synthetic-source",
        }
        for index in range(count)
    ]


@pytest.mark.parametrize("count", [1, 21, 59])
def test_insufficient_history_cannot_trigger_60_day_dip(count):
    state = build_xaut_market_state_from_candles(_candles(count))
    assert state["drawdown_60d"] is None
    decision = _decisions(drawdown_60d=state["drawdown_60d"])
    assert decision["dip_add"]["status"] == "DATA_DEGRADED"


def test_complete_60_day_window_uses_its_actual_closes():
    state = build_xaut_market_state_from_candles(_candles(60))
    assert state["drawdown_60d"] == pytest.approx(-0.2)


def test_prices_outside_the_60_day_window_do_not_set_the_high():
    candles = _candles(61)
    candles[0]["close"] = 1000
    state = build_xaut_market_state_from_candles(candles)
    assert state["drawdown_60d"] == pytest.approx(-0.2)


@pytest.mark.parametrize(
    "problem",
    ["gap", "duplicate", "invalid", "zero", "missing_time", "missing_source", "different_source"],
)
def test_discontinuous_or_unverifiable_window_has_no_60_day_drawdown(problem):
    candles = _candles(60)
    if problem == "gap":
        candles = _candles(61)
        del candles[20]
    elif problem == "duplicate":
        candles[20]["ts_open"] = candles[19]["ts_open"]
    elif problem == "invalid":
        candles[20]["close"] = None
    elif problem == "zero":
        candles[20]["close"] = 0
    elif problem == "missing_time":
        candles[20]["ts_open"] = None
    elif problem == "missing_source":
        candles[20]["source"] = None
    else:
        candles[20]["source"] = "other-source"
    assert build_xaut_market_state_from_candles(candles)["drawdown_60d"] is None


def test_daily_clocks_are_compared_in_utc():
    candles = _candles(60)
    for index, candle in enumerate(candles):
        if index % 2:
            candle["ts_open"] = (
                candle["ts_open"].astimezone(timezone(timedelta(hours=8))).isoformat()
            )
        else:
            candle["ts_open"] = candle["ts_open"].replace(tzinfo=None)
    state = build_xaut_market_state_from_candles(candles)
    assert state["drawdown_60d"] == pytest.approx(-0.2)


@pytest.mark.parametrize(
    "clock",
    [
        datetime(2026, 6, 1, 0),
        datetime(2026, 6, 1, 8, tzinfo=timezone(timedelta(hours=8))),
        "2026-06-01T00:00:00Z",
    ],
)
def test_snapshot_time_has_explicit_utc_zone(clock):
    candle = _candles(1)[0]
    candle["ts_open"] = clock
    state = build_xaut_market_state_from_candles([candle])
    assert state["updated_at"] == "2026-06-01T00:00:00+00:00"
