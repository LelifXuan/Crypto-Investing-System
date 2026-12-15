"""UTC closed-bar selection for reference calculations, without I/O.

A forming candle cannot refresh a closed analysis. Missing/bad observations
break the equal-time sequence: only the subsequent contiguous valid tail is
eligible, never a synthetic bridge over a gap.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.core.timeframes import utc_month_close
from app.schemas.market import CandleRead

CORE_EMA_PROFILE_VERSION = "ema-price-decimal-v3"
LEGACY_CORE_EMA_PROFILE = "ema-price-decimal-v2"
REFERENCE_INPUT_CONTRACT = "analysis-closed-decimal-v1"
REFERENCE_NUMERIC_CODEC = "decimal-text-context28-v1"


def utc(value):
    stamp = (
        value
        if isinstance(value, datetime)
        else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    )
    return stamp.replace(tzinfo=UTC) if stamp.tzinfo is None else stamp.astimezone(UTC)


def has_okx_daily_calendars(instrument_id, timeframe):
    if timeframe != "1d":
        return False
    # The workspace also consumes chart services. Avoid a module import cycle.
    from app.services.trading_workspace.traditional_spot import TRADITIONAL_SPOT

    return instrument_id in TRADITIONAL_SPOT


def chart_calendar_matches(instrument_id, timeframe, candles, *, local=(), native_only=False):
    """A published OKX chart must use one day boundary throughout its window."""
    if not has_okx_daily_calendars(instrument_id, timeframe):
        return True
    if not candles or not isinstance(candles, (list, tuple)):
        return False
    # Old UTC-only charts are valid until the archive has verified native days.
    # A standalone dataset cache cannot establish that, so re-read UTC from storage.
    hour = 16 if native_only else None
    if local:
        hour = utc(local[-1].ts_open).hour
    for row in candles:
        try:
            candle = row if isinstance(row, CandleRead) else CandleRead.model_validate(row)
            opened = utc(candle.ts_open)
        except (ValueError, TypeError, OverflowError):
            return False
        if hour is None:
            hour = opened.hour
        if (
            candle.instrument_id != instrument_id
            or candle.timeframe != timeframe
            or candle.source != "okx:history-candles"
            or hour not in (0, 16)
            or opened.hour != hour
            or opened.minute
            or opened.second
            or opened.microsecond
        ):
            return False
    return True


def candle_close_at(opened, timeframe):
    if not isinstance(opened, datetime) or opened.utcoffset() is None:
        return None
    opened = opened.astimezone(UTC)
    if timeframe in {"30d", "1M"}:
        return utc_month_close(opened)
    minutes = {"1m": 1, "5m": 5, "15m": 15, "1h": 60, "4h": 240, "1d": 1440, "1w": 10080}.get(
        timeframe
    )
    return opened + timedelta(minutes=minutes) if minutes is not None else None


@dataclass
class ClosedWindow:
    candles: list[CandleRead]
    source_count: int
    excluded_unclosed: int
    quality: str
    reason: str | None = None


def _valid(row):
    values = [row.open, row.high, row.low, row.close, row.volume]
    return (
        all(v.is_finite() for v in values)
        and all(
            not v or abs(v.adjusted()) <= 128 and len(v.as_tuple().digits) <= 100 for v in values
        )
        and all(v > 0 for v in values[:4])
        and row.volume >= 0
        and row.low <= min(row.open, row.close) <= max(row.open, row.close) <= row.high
    )


def select_closed_window(rows, timeframe, *, as_of, limit=None):
    cutoff = utc(as_of)
    tail, excluded, issue = [], 0, None
    for raw in rows:
        try:
            row = raw if isinstance(raw, CandleRead) else CandleRead.model_validate(raw)
            row = row.model_copy(update={"ts_open": utc(row.ts_open)})
            end = candle_close_at(row.ts_open, timeframe)
        except (ValueError, TypeError, AttributeError):
            return ClosedWindow(
                [], len(rows), excluded, "unavailable", "invalid_candle_clock_or_shape"
            )
        if end is None:
            return ClosedWindow([], len(rows), excluded, "unavailable", "unsupported_bar_clock")
        if end > cutoff:
            excluded += 1
            continue
        if not _valid(row):
            tail = []
            issue = "invalid_closed_candle"
            continue
        if tail:
            previous = tail[-1]
            if row.ts_open <= previous.ts_open:
                return ClosedWindow([], len(rows), excluded, "unavailable", "ambiguous_bar_order")
            if row.ts_open != candle_close_at(previous.ts_open, timeframe) or (
                row.instrument_id,
                row.source,
                row.timeframe,
            ) != (previous.instrument_id, previous.source, previous.timeframe):
                tail = []
                issue = "discontinuous_history"
        tail.append(row)
    quality = "partial" if issue else "continuous"
    if limit is not None and len(tail) >= limit:
        tail, quality, issue = tail[-limit:], "continuous", None
    if not tail:
        return ClosedWindow([], len(rows), excluded, "unavailable", issue or "no_closed_candles")
    return ClosedWindow(tail, len(rows), excluded, quality, issue)


def decimal_text(value):
    number = value if isinstance(value, Decimal) else Decimal(str(value))
    if not number.is_finite():
        raise ValueError("nonfinite_reference_value")
    if not number:
        return "0"
    text = format(number, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def input_hash(instrument_id, timeframe, candles):
    rows = [
        [
            utc(c.ts_open).isoformat(),
            c.source,
            *[decimal_text(getattr(c, key)) for key in ("open", "high", "low", "close", "volume")],
        ]
        for c in candles
    ]
    value = [REFERENCE_INPUT_CONTRACT, instrument_id, timeframe, rows]
    return hashlib.sha256(json.dumps(value, separators=(",", ":")).encode()).hexdigest()


def output_hash(core, secondary):
    return hashlib.sha256(
        json.dumps([core, secondary], sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def series_hash(values):
    data = {key: value for key, value in values.items() if key not in {"_cache", "_values_hash"}}
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def valid_candle(row):
    return _valid(row)
