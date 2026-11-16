"""Observed zero indicators are distinct from absent or undefined inputs."""

from datetime import UTC, datetime, timedelta

from app.services.gold_dca_dip import Candle, build_indicator_snapshot


def candles(*, flat=False):
    now = datetime.now(UTC)
    result = []
    for index in range(25):
        price = 100.0 if flat else 100.0 + index
        result.append(
            Candle(
                ts=now - timedelta(days=24 - index),
                open=price,
                high=price if flat else price + 1,
                low=price if flat else price - 1,
                close=price,
                volume=1,
            )
        )
    return result


def test_valid_precomputed_zero_is_not_replaced_by_a_different_observation():
    keys = ("rsi_14", "ema_20", "ema_50", "ema_200", "percent_b", "cci_20", "atr_14", "natr_14")
    result = build_indicator_snapshot(candles(), {key: 0 for key in keys})
    assert result is not None
    assert {key: getattr(result, key) for key in keys} == dict.fromkeys(keys, 0.0)


def test_zero_atr_yields_zero_normalized_atr_not_missing():
    result = build_indicator_snapshot(candles(flat=True))
    assert result is not None
    assert result.atr_14 == 0
    assert result.natr_14 == 0
    assert result.rsi_14 is None
    assert result.percent_b is None
    assert result.cci_20 is None
