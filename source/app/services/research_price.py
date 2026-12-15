"""Pure closed-candle research. Display length never enters calculation identity."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal, localcontext

from app.schemas.research import ResearchCandle, ResearchHistory
from app.schemas.research_price import PRICE_EMA_PROFILES, TREND_EMA_PROFILES

FORMULA_VERSION = "crypto-price-v3"
EMA_PROFILES = PRICE_EMA_PROFILES
EMA_PERIODS = EMA_PROFILES[FORMULA_VERSION]
SEED_TOLERANCE = Decimal("0.000001")


def _text(value: Decimal | None) -> str | None:
    return format(value, "f") if value is not None else None


def _ema(values: list[Decimal], period: int) -> dict:
    if not values:
        return {"value": None, "status": "missing", "seed_weight": None}
    with localcontext() as ctx:
        ctx.prec = 34
        alpha = Decimal(2) / (period + 1)
        current = values[0]
        for value in values[1:]:
            current += alpha * (value - current)
        # First-price seed, matching the existing EMA family. This weight is a
        # sensitivity diagnostic, not a statistical confidence or win rate.
        seed_weight = (1 - alpha) ** (len(values) - 1)
        status = "ready" if seed_weight <= SEED_TOLERANCE else "warming"
        if len(values) < period:
            status = "immature"
        return {
            "value": _text(current) if len(values) >= period else None,
            "status": status,
            "seed_weight": _text(seed_weight),
            "period": period,
            "seed": "first_price",
        }


def _pivots(bars: list[ResearchCandle], duration: int) -> list[dict]:
    found = []
    # A pivot at i becomes knowable only when i+2 closes. No final two-bar
    # provisional extremes are promoted into confirmed structural anchors.
    for index in range(2, len(bars) - 2):
        segment = bars[index - 2 : index + 3]
        for field, role, compare in (
            ("high", "resistance", max),
            ("low", "support", min),
        ):
            value = getattr(bars[index], field)
            values = [getattr(row, field) for row in segment]
            if value == compare(values) and values.count(value) == 1:
                found.append(
                    {
                        "role": role,
                        "price": _text(value),
                        "anchor_open_ms": bars[index].ts_open,
                        "confirmed_at_ms": bars[index + 2].ts_open + duration,
                        "formula": "unique_fractal_2_2",
                    }
                )
    return found


def analyze_history(
    history: ResearchHistory,
    *,
    now: datetime | None = None,
    formula_version: str = FORMULA_VERSION,
) -> dict:
    # Historical publications retain their original parameter set and hash.
    if formula_version not in EMA_PROFILES:
        raise ValueError("unsupported_price_formula")
    periods = EMA_PROFILES[formula_version]
    calculated_at = now or datetime.now(timezone.utc)
    if calculated_at.tzinfo is None or calculated_at.utcoffset() is None:
        raise ValueError("calculation time requires timezone")
    calculated_at = calculated_at.astimezone(timezone.utc)
    if calculated_at < history.received_at:
        raise ValueError("history_not_available_at_calculation_time")
    duration = history.series.duration_ms
    now_ms = int(calculated_at.timestamp() * 1000)
    bars = [row for row in history.candles if row.closed and row.ts_open + duration <= now_ms]
    if not bars:
        raise ValueError("no_closed_candles")
    gaps = [
        {"after_ms": a.ts_open, "before_ms": b.ts_open}
        for a, b in zip(bars, bars[1:], strict=False)
        if b.ts_open - a.ts_open != duration
    ]
    # A gap breaks EMA's equal-time spacing assumption. Use the last continuous
    # segment; retaining older bars would silently compress missing intervals.
    if gaps:
        bars = [row for row in bars if row.ts_open >= gaps[-1]["before_ms"]]
    closes = [row.close for row in bars]
    emas = {str(period): _ema(closes, period) for period in periods}
    fast = [emas[str(period)]["value"] for period in TREND_EMA_PROFILES[formula_version]]
    trend = "unavailable"
    if all(value is not None for value in fast):
        a, b, c = (Decimal(value) for value in fast)
        trend = "mixed"
        if closes[-1] > a > b > c:
            trend = "bullish_alignment"
        elif closes[-1] < a < b < c:
            trend = "bearish_alignment"
    pivots = _pivots(bars, duration)
    latest = bars[-1]
    levels = []
    for role in ("support", "resistance"):
        candidates = [item for item in pivots if item["role"] == role]
        if candidates:
            level = candidates[-1].copy()
            price = Decimal(level["price"])
            broken = latest.close < price if role == "support" else latest.close > price
            level["state"] = "closed_breach" if broken else "unbreached_anchor"
            levels.append(level)
    true_ranges = [
        max(row.high - row.low, abs(row.high - prev.close), abs(row.low - prev.close))
        for prev, row in zip(bars, bars[1:], strict=False)
    ]
    atr = None
    if len(true_ranges) >= 14:
        atr = sum(true_ranges[:14]) / 14
        for value in true_ranges[14:]:
            atr = (atr * 13 + value) / 14
    volume_ratio = None
    if len(bars) >= 21:
        baseline = sum(row.quote_volume for row in bars[-21:-1]) / 20
        if baseline > 0:
            volume_ratio = latest.quote_volume / baseline
    identity = {
        "series": history.series.model_dump(),
        "formula_version": formula_version,
        "candles": [row.model_dump(mode="json") for row in bars],
    }
    input_hash = hashlib.sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return {
        "formula_version": formula_version,
        "series": history.series.model_dump(),
        "series_key": history.series.key,
        "source_url": history.source_url,
        "event_time_ms": latest.ts_open + duration,
        # Historical backfill is first known to this system at retrieval, never
        # at historical bar close. Replay must enforce this separate clock.
        "available_at": history.received_at.isoformat(),
        "calculated_at": calculated_at.isoformat(),
        "input_hash": input_hash,
        "closed_bars": len(bars),
        "first_open_ms": bars[0].ts_open,
        "last_open_ms": latest.ts_open,
        "close": _text(latest.close),
        "gaps": gaps,
        "ema": emas,
        "trend": trend,
        "quality": "gapped" if gaps else "closed_candles",
        "key_levels": levels,
        "atr_14": _text(atr),
        "natr_14": _text(atr / latest.close if atr else None),
        "quote_volume_ratio_20": _text(volume_ratio),
        "interpretation": {
            "direction_is": "ema_alignment_only",
            "entry_permission": "requires_explicit_plan",
            "reversal_confirmation": "closed_break_and_retest_of_structural_anchor",
            "invalidation": "plan_specific_structure_cap_loss_and_expiry",
        },
    }
