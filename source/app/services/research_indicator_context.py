"""Exact finite context from immutable OHLCV, without source calls or writes."""

import asyncio
import hashlib
import json
from collections import deque
from decimal import ROUND_HALF_EVEN, Decimal, localcontext

from app.schemas.research_indicator_context import (
    ResearchIndicatorContextFrame,
    ResearchIndicatorContextInputs,
)
from app.services.research_momentum import _supported

ZERO = Decimal(0)
WORKING_PRECISION = 416


def _value(value):
    """Round once at the wire boundary, rather than between cancellable sums."""
    with localcontext() as context:
        context.prec, context.rounding = 64, ROUND_HALF_EVEN
        return _supported(+value)


def indicator_context_points(bars):
    """Keep two closed points; publish 64 digits after guarded arithmetic.

    Inputs have <=64 significant digits and absolute tuple exponent <=64. An
    OHLCV product spans at most 384 decimal places; 416 working digits cover
    exact raw sums/products over <=5000 rows, before recursive/division work.
    CCI uses H+L+C without dividing by three: that common factor cancels from
    both numerator and mean absolute deviation. This avoids an artificial CCI
    on identical recurring typical prices. VWAP divides by three only once.

    DMI seeds with 14 actual consecutive TR/DM pairs (first candle has no DM).
    ADX seeds with the mean of 14 defined DX values, never zero-filled missing
    values. A zero TR resets ADX warmup; nonzero TR with both DM zero has DX=0.
    This explicit mean seed is not claimed identical to other libraries' seeds.
    KDJ carries a documented RSV=50 only for recursive initialization on a flat
    interval; that sentinel is not published as an observed neutral signal.
    VWAP is rolling HLC3 weighted by raw source volume, requiring a FULL window.
    OBV's five-change ratio cancels its arbitrary cumulative starting origin.
    """
    tr_seed, plus_seed, minus_seed = ZERO, ZERO, ZERO
    adx_seed = deque(maxlen=14)
    adx = None
    k = d = Decimal(50)
    obv = ZERO
    signed = deque(maxlen=5)
    volumes = deque(maxlen=5)
    typical = []
    retained = []
    for i, bar in enumerate(bars):
        count = i + 1
        tp = bar.high + bar.low + bar.close
        typical.append(tp)
        dmi = dict(status="insufficient_history", adx_status="insufficient_history")
        if i:
            old = bars[i - 1]
            up, down = bar.high - old.high, old.low - bar.low
            plus = up if up > 0 and up > down else ZERO
            minus = down if down > 0 and down > up else ZERO
            tr = max(bar.high - bar.low, abs(bar.high - old.close), abs(bar.low - old.close))
            change_volume = (
                bar.volume
                if bar.close > old.close
                else -bar.volume
                if bar.close < old.close
                else ZERO
            )
            obv += change_volume
            signed.append(change_volume)
            volumes.append(bar.volume)
            if i <= 14:
                tr_seed += tr
                plus_seed += plus
                minus_seed += minus
            else:
                tr_seed = tr_seed - tr_seed / 14 + tr
                plus_seed = plus_seed - plus_seed / 14 + plus
                minus_seed = minus_seed - minus_seed / 14 + minus
            if i >= 14:
                if tr_seed == 0:
                    adx, adx_seed = None, deque(maxlen=14)
                    dmi = dict(status="zero_range", adx_status="unavailable_range")
                else:
                    p, m = 100 * plus_seed / tr_seed, 100 * minus_seed / tr_seed
                    dx = (
                        100 * abs(plus_seed - minus_seed) / (plus_seed + minus_seed)
                        if plus_seed + minus_seed
                        else ZERO
                    )
                    if adx is None:
                        adx_seed.append(dx)
                        if len(adx_seed) == 14:
                            adx = sum(adx_seed, ZERO) / 14
                    else:
                        adx = (adx * 13 + dx) / 14
                    dmi = dict(
                        status="ready",
                        plus_di=_value(p),
                        minus_di=_value(m),
                        dx=_value(dx),
                        adx_status="ready" if adx is not None else "insufficient_history",
                        adx=_value(adx) if adx is not None else None,
                    )
        sample = bars[max(0, count - 9) : count]
        hi, lo = max(b.high for b in sample), min(b.low for b in sample)
        rsv = 100 * (bar.close - lo) / (hi - lo) if hi != lo else Decimal(50)
        k = (2 * k + rsv) / 3
        d = (2 * d + k) / 3
        if i < len(bars) - 2:
            continue
        kdj = (
            dict(status="insufficient_history")
            if count < 9
            else dict(status="flat_range")
            if hi == lo
            else dict(
                status="ready",
                rsv=_value(rsv),
                k=_value(k),
                d=_value(d),
                j=_value(3 * k - 2 * d),
            )
        )
        cci = dict(status="insufficient_history")
        if count >= 20:
            sample_tp = typical[-20:]
            mean = sum(sample_tp, ZERO) / 20
            mad = sum((abs(t - mean) for t in sample_tp), ZERO) / 20
            cci = (
                dict(status="ready", value=_value((tp - mean) / (Decimal("0.015") * mad)))
                if mad
                else dict(status="flat_typical_price")
            )
        vwap = {}
        for window in (50, 100):
            value = dict(window=window, status="insufficient_history")
            if count >= window:
                volume = sum((b.volume for b in bars[count - window : count]), ZERO)
                value = (
                    dict(window=window, status="zero_volume", volume_sum=ZERO)
                    if not volume
                    else dict(
                        window=window,
                        status="ready",
                        volume_sum=_value(volume),
                        value=_value(
                            sum(
                                (
                                    t * b.volume
                                    for t, b in zip(
                                        typical[-window:], bars[count - window : count], strict=True
                                    )
                                ),
                                ZERO,
                            )
                            / (3 * volume)
                        ),
                    )
                )
            vwap[f"vwap{window}"] = value
        obv_point = dict(status="insufficient_history", value=_value(obv))
        if count >= 6:
            delta, volume = sum(signed, ZERO), sum(volumes, ZERO)
            obv_point = dict(
                status="ready" if volume else "zero_volume",
                value=_value(obv),
                delta5=_value(delta),
                volume_sum5=_value(volume),
                ratio5=_value(delta / volume) if volume else None,
                price_change5=_value(bar.close - bars[i - 5].close),
            )
        retained.append(
            dict(
                event_time_ms=bar.ts_open,
                closed_bars=count,
                dmi=dmi,
                kdj=kdj,
                cci=cci,
                obv=obv_point,
                **vwap,
            )
        )
    return retained


def indicator_context_frame(snapshot, history):
    """Verify exact publication identity before deriving any contextual value."""
    a = snapshot.analysis
    base = dict(
        snapshot_id=snapshot.snapshot_id,
        input_hash=a.input_hash,
        series=a.series,
        source_available_at=a.available_at,
        source_published_at=snapshot.published_at,
        first_open_ms=a.first_open_ms,
        event_time_ms=a.event_time_ms,
        closed_bars=a.closed_bars,
    )
    if history.series != a.series:
        raise ValueError("research_indicator_history_market_mismatch")
    if a.formula_version not in {"crypto-price-v2", "crypto-price-v3"}:
        return ResearchIndicatorContextFrame(**base, status="unsupported_profile")
    if a.gaps or a.quality != "closed_candles":
        return ResearchIndicatorContextFrame(**base, status="history_gapped")
    bars = [b for b in history.candles if a.first_open_ms <= b.ts_open <= a.last_open_ms]
    duration = a.series.duration_ms
    if (
        len(bars) != a.closed_bars
        or not bars
        or bars[-1].close != a.close
        or bars[0].ts_open != a.first_open_ms
        or bars[-1].ts_open + duration != a.event_time_ms
        or any(
            not b.closed or b.ts_open != a.first_open_ms + i * duration for i, b in enumerate(bars)
        )
    ):
        raise ValueError("research_indicator_history_segment_invalid")
    identity = dict(
        series=history.series.model_dump(),
        formula_version=a.formula_version,
        candles=[b.model_dump(mode="json") for b in bars],
    )
    digest = hashlib.sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    if digest != a.input_hash or history.source_url != a.source_url:
        raise ValueError("research_indicator_history_identity_invalid")
    try:
        for bar in bars:
            for v in (bar.high, bar.low, bar.close, bar.volume):
                _supported(v, exponent=64)
        with localcontext() as context:
            context.prec, context.rounding = WORKING_PRECISION, ROUND_HALF_EVEN
            points = indicator_context_points(bars)
        for point in points:
            point["event_time_ms"] += duration
        return ResearchIndicatorContextFrame(
            **base,
            status="ready",
            current=points[-1],
            previous=points[-2] if len(points) > 1 else None,
        )
    except ValueError as exc:
        if str(exc) != "research_momentum_unsupported_precision":
            raise
        return ResearchIndicatorContextFrame(**base, status="unsupported_precision")


async def build_indicator_context_inputs(
    publications, snapshot, history, *, as_of, day_snapshot_id
):
    four = await asyncio.to_thread(indicator_context_frame, snapshot, history)
    daily, status = None, "not_requested"
    if day_snapshot_id:
        status = "not_known"
        day = await publications.snapshot(day_snapshot_id, as_of=as_of)
        if day:
            if (
                day.analysis.series.asset,
                day.analysis.series.product,
                day.analysis.series.timeframe,
            ) != (snapshot.analysis.series.asset, snapshot.analysis.series.product, "1d"):
                raise ValueError("research_indicator_daily_market_mismatch")
            if day.analysis.event_time_ms > snapshot.analysis.event_time_ms:
                status = "after_four_hour_close"
            else:
                try:
                    daily = await asyncio.to_thread(
                        indicator_context_frame, day, await publications.history(day)
                    )
                    status = "projected"
                except (ValueError, OSError, TypeError):
                    status = "unreadable"
    return ResearchIndicatorContextInputs(
        as_of=as_of,
        four_hour=four,
        daily_snapshot_id=day_snapshot_id,
        daily_status=status,
        daily=daily,
        volume_unit="contracts" if snapshot.analysis.series.product == "SWAP" else "base_asset",
    )
