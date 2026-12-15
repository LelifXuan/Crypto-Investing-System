"""Pure Decimal RSI/MACD/BOLL on a verified immutable price calculation segment."""

import asyncio
import hashlib
import json
from collections import deque
from decimal import ROUND_HALF_EVEN, Decimal, localcontext

from app.schemas.research_momentum import (
    ResearchMomentumFrame,
    ResearchMomentumInputs,
    canonical_momentum_decimal,
)

ZERO = Decimal(0)


def _supported(value, *, exponent=160):
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError("research_momentum_unsupported_precision")
    value = canonical_momentum_decimal(value)
    if (
        not isinstance(value, Decimal)
        or not value.is_finite()
        or len(value.as_tuple().digits) > 64
        or abs(value.as_tuple().exponent) > exponent
    ):
        raise ValueError("research_momentum_unsupported_precision")
    return value


def _point_values(closes):
    """O(n) calculation; retain just the two latest fully closed samples.

    RSI uses the mean of the first fourteen differences then Wilder smoothing.
    Both means zero leaves RSI undefined, rather than fabricating 100 or 50.
    MACD is EMA12-EMA26, EMA9 of that line, and histogram=line-signal (no x2).
    Its finite first-close seed is the formula, not a claim of infinite-history
    convergence. Period counts are separate from a statistical confidence.
    BOLL uses SMA20 +/- 2 population standard deviations via Decimal.sqrt.
    """
    fast = slow = closes[0]
    signal = ZERO
    gain = loss = ZERO
    sample = deque(maxlen=20)
    retained = []
    for index, close in enumerate(closes):
        count = index + 1
        if index:
            delta = close - closes[index - 1]
            up, down = max(delta, ZERO), max(-delta, ZERO)
            if index <= 14:
                gain += up
                loss += down
                if index == 14:
                    gain /= 14
                    loss /= 14
            else:
                gain = (gain * 13 + up) / 14
                loss = (loss * 13 + down) / 14
            fast += Decimal(2) / 13 * (close - fast)
            slow += Decimal(2) / 27 * (close - slow)
        line = fast - slow
        signal += Decimal(2) / 10 * (line - signal)
        sample.append(close)
        if index < len(closes) - 2:
            continue
        rsi = {"status": "insufficient_history"}
        if count >= 15:
            rsi = (
                {"status": "ready", "value": _supported(100 * gain / (gain + loss))}
                if gain + loss
                else {"status": "flat_undefined"}
            )
        macd = {"status": "insufficient_history"}
        if count >= 34:
            macd = dict(
                status="ready",
                line=_supported(line),
                signal=_supported(signal),
                histogram=_supported(line - signal),
            )
        boll = {"status": "insufficient_history"}
        if count >= 20:
            middle = sum(sample, ZERO) / 20
            variance = sum(((v - middle) ** 2 for v in sample), ZERO) / 20
            deviation = variance.sqrt()
            upper, lower = middle + 2 * deviation, middle - 2 * deviation
            # A zero width does not provide a defined %B or a direction.
            spread = upper - lower
            boll = dict(
                status="ready" if spread else "degenerate_band",
                middle=_supported(middle),
                upper=_supported(upper),
                lower=_supported(lower),
                bandwidth=_supported(spread / middle),
                percent_b=_supported((close - lower) / spread) if spread else None,
            )
        retained.append(dict(closed_bars=count, rsi=rsi, macd=macd, bollinger=boll))
    return retained


def momentum_frame(snapshot, history):
    """Accept a history already verified by publication.history; bind it again."""
    analysis = snapshot.analysis
    base = dict(
        snapshot_id=snapshot.snapshot_id,
        input_hash=analysis.input_hash,
        series=analysis.series,
        source_available_at=analysis.available_at,
        source_published_at=snapshot.published_at,
        first_open_ms=analysis.first_open_ms,
        event_time_ms=analysis.event_time_ms,
        closed_bars=analysis.closed_bars,
    )
    if history.series != analysis.series:
        raise ValueError("research_momentum_history_market_mismatch")
    if analysis.formula_version not in {"crypto-price-v2", "crypto-price-v3"}:
        return ResearchMomentumFrame(**base, status="unsupported_profile")
    if analysis.gaps or analysis.quality != "closed_candles":
        return ResearchMomentumFrame(**base, status="history_gapped")
    bars = [
        b for b in history.candles if analysis.first_open_ms <= b.ts_open <= analysis.last_open_ms
    ]
    duration = analysis.series.duration_ms
    if (
        len(bars) != analysis.closed_bars
        or not bars
        or bars[-1].close != analysis.close
        or bars[0].ts_open != analysis.first_open_ms
        or bars[-1].ts_open + duration != analysis.event_time_ms
        or any(
            not b.closed or b.ts_open != analysis.first_open_ms + i * duration
            for i, b in enumerate(bars)
        )
    ):
        raise ValueError("research_momentum_history_segment_invalid")
    identity = {
        "series": history.series.model_dump(),
        "formula_version": analysis.formula_version,
        "candles": [b.model_dump(mode="json") for b in bars],
    }
    digest = hashlib.sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    if digest != analysis.input_hash or history.source_url != analysis.source_url:
        raise ValueError("research_momentum_history_identity_invalid")
    try:
        closes = [_supported(b.close, exponent=64) for b in bars]
        with localcontext() as context:
            context.prec, context.rounding = 64, ROUND_HALF_EVEN
            points = _point_values(closes)
        for point in points:
            point["event_time_ms"] = analysis.first_open_ms + point["closed_bars"] * duration
        return ResearchMomentumFrame(
            **base,
            status="ready",
            current=points[-1],
            previous=points[-2] if len(points) > 1 else None,
        )
    except ValueError as exc:
        if str(exc) != "research_momentum_unsupported_precision":
            raise
        return ResearchMomentumFrame(**base, status="unsupported_precision")


async def build_momentum_inputs(publications, snapshot, history, *, as_of, day_snapshot_id):
    four = await asyncio.to_thread(momentum_frame, snapshot, history)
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
                raise ValueError("research_momentum_daily_market_mismatch")
            if day.analysis.event_time_ms > snapshot.analysis.event_time_ms:
                status = "after_four_hour_close"
            else:
                try:
                    day_history = await publications.history(day)
                    daily = await asyncio.to_thread(momentum_frame, day, day_history)
                    status = "projected"
                except (ValueError, OSError, TypeError):
                    status = "unreadable"
    return ResearchMomentumInputs(
        as_of=as_of,
        four_hour=four,
        daily_snapshot_id=day_snapshot_id,
        daily_status=status,
        daily=daily,
    )
