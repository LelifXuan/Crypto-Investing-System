"""Pure provenance checks for a published closed reference analysis."""

import re

from app.quant.directional import DMI_FORMULA_VERSION
from app.services.closed_candles import (
    CORE_EMA_PROFILE_VERSION,
    LEGACY_CORE_EMA_PROFILE,
    REFERENCE_INPUT_CONTRACT,
    REFERENCE_NUMERIC_CODEC,
    candle_close_at,
    decimal_text,
    input_hash,
    output_hash,
    select_closed_window,
    series_hash,
    utc,
)


class AnalysisInputUnavailable(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(f"analysis_input_unavailable:{code}")


def input_metadata(instrument_id, timeframe, window, *, as_of, requested):
    rows = window.candles
    return {
        "version": REFERENCE_INPUT_CONTRACT,
        "numeric_codec": REFERENCE_NUMERIC_CODEC,
        "input_hash": input_hash(instrument_id, timeframe, rows),
        "as_of": utc(as_of).isoformat(),
        "last_closed_at": candle_close_at(rows[-1].ts_open, timeframe).isoformat(),
        "bars": len(rows),
        "requested_bars": requested,
        "source_count": window.source_count,
        "excluded_unclosed": window.excluded_unclosed,
        "quality": window.quality,
        "reason": window.reason,
    }


def claims_closed(payload):
    return isinstance(payload, dict) and (
        "_closed_input" in payload
        or "publication_id" in payload
        or any(
            isinstance(payload.get(group), dict) and "_input_contract" in payload[group]
            for group in ("core_indicator_series", "secondary_indicator_series")
        )
    )


def verified_ema_profile(payload, instrument_id, timeframe, *, as_of):
    core = payload.get("core_indicator_series")
    if not isinstance(core, dict):
        return None
    profile = core.get("_ema_profile_version", LEGACY_CORE_EMA_PROFILE)
    if profile not in (CORE_EMA_PROFILE_VERSION, LEGACY_CORE_EMA_PROFILE):
        return None
    if current_payload(payload, instrument_id, timeframe, as_of=as_of, ema_profile=profile):
        return profile
    return None


def current_payload(
    payload, instrument_id, timeframe, *, as_of, ema_profile=CORE_EMA_PROFILE_VERSION
):
    """Check identity/shape only; GET must never recalculate indicators."""
    try:
        meta = payload.get("_closed_input") or {}
        if (
            meta.get("version") != REFERENCE_INPUT_CONTRACT
            or meta.get("numeric_codec") != REFERENCE_NUMERIC_CODEC
        ):
            return False
        cutoff = utc(meta["as_of"])
        if cutoff > as_of:
            return False
        window = select_closed_window(payload["candles"], timeframe, as_of=cutoff)
        rows = window.candles
        if (
            not rows
            or window.quality != "continuous"
            or len(rows) != len(payload["candles"])
            or meta.get("bars") != len(rows)
        ):
            return False
        if any(
            row.instrument_id != instrument_id
            or row.timeframe not in {timeframe, "1M" if timeframe == "30d" else timeframe}
            for row in rows
        ):
            return False
        digest = input_hash(instrument_id, timeframe, rows)
        if meta.get("input_hash") != digest or utc(meta["last_closed_at"]) != candle_close_at(
            rows[-1].ts_open, timeframe
        ):
            return False
        core, secondary = payload["core_indicator_series"], payload["secondary_indicator_series"]
        if ema_profile == CORE_EMA_PROFILE_VERSION:
            periods = (6, 24, 52)
            if core.get("_ema_profile_version") != ema_profile or {
                "ema_30",
                "ema_60",
                "ema_90",
            }.intersection(core):
                return False
        elif ema_profile == LEGACY_CORE_EMA_PROFILE:
            periods = (30, 60, 90)
            if core.get("_ema_profile_version", LEGACY_CORE_EMA_PROFILE) != ema_profile or {
                "ema_6",
                "ema_24",
                "ema_52",
            }.intersection(core):
                return False
        else:
            return False
        if (
            not {
                *(f"ema_{period}" for period in periods),
                "ema_12",
                "rsi_14",
                "macd_line",
                "macd_signal",
                "macd_hist",
            }
            <= core.keys()
            or not {"adx_14", "plus_di", "minus_di", "bbands_width", "bbands_upper", "bbands_lower"}
            <= secondary.keys()
        ):
            return False
        for group in (core, secondary):
            if (
                group.get("_input_contract") != REFERENCE_INPUT_CONTRACT
                or group.get("_input_hash") != digest
                or group.get("_numeric_codec") != REFERENCE_NUMERIC_CODEC
            ):
                return False
            if group.get("_values_hash") != series_hash(group):
                return False
            for key, values in group.items():
                if key.startswith("_"):
                    continue
                if not isinstance(values, list) or len(values) != len(rows):
                    return False
                for value in values:
                    if value is not None and (
                        not isinstance(value, str) or decimal_text(value) is None
                    ):
                        return False
        return (
            secondary.get("_dmi_formula") == DMI_FORMULA_VERSION
            and payload.get("_series_hash") == output_hash(core, secondary)
            and re.fullmatch(r"analysis:[0-9a-f]{32}", str(payload.get("publication_id")))
            is not None
        )
    except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError):
        return False
