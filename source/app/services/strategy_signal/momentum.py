"""Real multi-horizon momentum inputs from one closed candle publication."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from app.quant.indicators import macd_series, rsi_wilder_series
from app.services.closed_candles import (
    REFERENCE_INPUT_CONTRACT,
    candle_close_at,
    input_hash,
    select_closed_window,
)

MOMENTUM_FORMULA_VERSION = "rsi-wilder-5-20-60-macd-12-26-9-offset-symmetric-v1"


def build_momentum_inputs(
    analysis: dict[str, Any],
    *,
    instrument: str,
    timeframe: str,
    now: datetime,
    config: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Calculate each horizon from verified closed bars, without fallback scores.

    MACD is the project's standard EMA(12)-EMA(26) minus its EMA(9) signal;
    each horizon compares that histogram with the value N bars earlier. RSI
    uses Wilder's formula and a complete 90-value RSI percentile window.
    """
    inputs: dict[str, Any] = {}
    meta: dict[str, Any] = {
        "formula_version": MOMENTUM_FORMULA_VERSION,
        "source": "closed_analysis_candles",
        "publication_id": analysis.get("publication_id"),
        "status": "unavailable",
        "scales": {},
    }
    if (
        analysis.get("cache_state") != "fresh"
        or analysis.get("decision_state") != "ready"
        or analysis.get("candle_contract_version") != REFERENCE_INPUT_CONTRACT
        or not analysis.get("publication_id")
    ):
        meta["reason"] = "closed_analysis_unavailable"
        return inputs, meta
    raw = analysis.get("candles") or []
    window = select_closed_window(raw, timeframe, as_of=now)
    candles = window.candles
    if (
        not candles
        or window.quality != "continuous"
        or len(candles) != len(raw)
        or any(
            row.instrument_id != instrument
            or row.timeframe not in {timeframe, "1M" if timeframe == "30d" else timeframe}
            for row in candles
        )
    ):
        meta["reason"] = "closed_candle_history_incomplete"
        return inputs, meta

    config_scales = config.get("momentum_scale_definitions") or {}
    percentile_window = config.get("momentum_percentile_window")
    if not isinstance(percentile_window, int) or percentile_window < 1:
        meta["reason"] = "momentum_configuration_invalid"
        return inputs, meta
    meta.update(
        input_hash=input_hash(instrument, timeframe, candles),
        last_closed_at=candle_close_at(candles[-1].ts_open, timeframe).isoformat(),
        candle_count=len(candles),
        percentile_window=percentile_window,
        macd_parameters={"fast": 12, "slow": 26, "signal": 9},
    )
    closes = [row.close for row in candles]
    histogram = macd_series(closes, fast=12, slow=26, signal=9).histogram.series
    # The historical comparison itself must also be beyond MACD's 34-bar
    # minimum lookback; values emitted during EMA warm-up are not evidence.
    macd_ready_index = 26 + 9 - 2
    ready = 0
    for scale in ("short", "mid", "long"):
        entry = config_scales.get(scale) or {}
        rsi_window = entry.get("rsi_lookback")
        macd_offset = entry.get("macd_lookback")
        scale_meta = {
            "status": "unavailable",
            "rsi_period": rsi_window,
            "macd_offset_bars": macd_offset,
        }
        meta["scales"][scale] = scale_meta
        if (
            not isinstance(rsi_window, int)
            or rsi_window < 1
            or not isinstance(macd_offset, int)
            or macd_offset < 1
        ):
            scale_meta["reason"] = "momentum_configuration_invalid"
            continue
        rsi_series = rsi_wilder_series(closes, window=rsi_window).series
        history = rsi_series[-percentile_window:]
        previous_index = len(histogram) - 1 - macd_offset
        if len(history) < percentile_window or any(value is None for value in history):
            scale_meta["reason"] = "rsi_history_incomplete_or_undefined"
            continue
        if (
            previous_index < macd_ready_index
            or histogram[-1] is None
            or histogram[previous_index] is None
        ):
            scale_meta["reason"] = "macd_history_incomplete"
            continue
        inputs[f"rsi_{scale}"] = float(history[-1])
        inputs[f"rsi_history_{scale}"] = [float(value) for value in history]
        inputs[f"macd_{scale}"] = float(histogram[-1])
        inputs[f"macd_prev_{scale}"] = float(histogram[previous_index])
        scale_meta["status"] = "ready"
        scale_meta["rsi_samples"] = len(history)
        ready += 1
    meta["status"] = "ready" if ready == 3 else "partial" if ready else "unavailable"
    return inputs, meta
