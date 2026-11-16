"""Independent pure OBV, reported taker CVD and quantity OI; no I/O or trading vote."""

import hashlib
import json
from decimal import ROUND_HALF_EVEN, Decimal, localcontext

from app.schemas.research import ResearchHistory
from app.schemas.research_momentum import _epoch_ms
from app.schemas.research_participation import (
    DURATION,
    CVDTrace,
    OBVTrace,
    ParticipationInterval,
    QuantityOITrace,
)
from app.services.research_momentum import _supported, momentum_frame

ZERO = Decimal(0)


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


def wire(value):
    with localcontext() as context:
        context.prec, context.rounding = 64, ROUND_HALF_EVEN
        return _supported(+value)


def trace_limit(value):
    if type(value) is not int or not 1 <= value <= 480:
        raise ValueError("participation_trace_limit_invalid")


def price_frame(snapshot, limit):
    trace_limit(limit)
    a = snapshot.analysis
    return dict(
        snapshot_id=snapshot.snapshot_id,
        input_hash=a.input_hash,
        history_document=snapshot.history_document,
        series=a.series,
        source_published_at=snapshot.published_at,
        event_time_ms=a.event_time_ms,
        closed_bars=a.closed_bars,
        limit=limit,
    )


def obv_trace(snapshot, history, *, limit=120):
    """Compute from the complete verified price origin, then clip only the output.

    The first close is an arbitrary zero and has no observed signed delta.
    Subsequent bars use raw native volume: base coins or contract counts.
    The 416-digit guard covers exact sums of <=5000 bounded source values;
    round once at the 64-digit wire boundary, independent of ambient context.
    """
    base = price_frame(snapshot, limit)
    verified = momentum_frame(snapshot, history)
    a = snapshot.analysis
    base["unit"] = a.series.asset if a.series.product == "SPOT" else "contracts"
    if verified.status != "ready":
        return OBVTrace(**base, status=verified.status)
    bars = [b for b in history.candles if a.first_open_ms <= b.ts_open < a.event_time_ms]
    try:
        for b in bars:
            _supported(b.volume, exponent=64)
        points, value = [], ZERO
        with localcontext() as context:
            context.prec, context.rounding = 416, ROUND_HALF_EVEN
            for i, b in enumerate(bars):
                delta = None
                if i:
                    delta = (
                        b.volume
                        if b.close > bars[i - 1].close
                        else -b.volume
                        if b.close < bars[i - 1].close
                        else ZERO
                    )
                    value += delta
                if i >= len(bars) - limit:
                    points.append(
                        dict(
                            close_ms=b.ts_open + a.series.duration_ms,
                            value=wire(value),
                            delta=wire(delta) if delta is not None else None,
                        )
                    )
        return OBVTrace(
            **base,
            status="ready",
            origin_close_ms=bars[0].ts_open + a.series.duration_ms,
            points=points,
        )
    except ValueError as exc:
        if str(exc) != "research_momentum_unsupported_precision":
            raise
        return OBVTrace(**base, status="unsupported_precision")


def coverage_frame(snapshot, data, *, as_of, limit):
    base = price_frame(snapshot, limit)
    as_of = ResearchHistory.aware_utc(as_of)
    a = snapshot.analysis
    if a.series.timeframe != "4h" or a.series.asset != data.asset:
        raise ValueError("participation_price_scope_mismatch")
    if (
        snapshot.published_at > as_of
        or a.event_time_ms > _epoch_ms(as_of)
        or (data.source.published_at is not None and data.source.published_at > as_of)
    ):
        raise ValueError("participation_input_not_known")
    expected = min(limit, a.closed_bars)
    base.update(
        as_of=as_of,
        source=data.source,
        participation_input_hash=digest(data.model_dump(mode="json")),
        requested_start_open_ms=a.event_time_ms - expected * DURATION,
        expected_buckets=expected,
    )
    return base


def _coverage(count, expected):
    return dict(
        status="ready"
        if count == expected
        else "partial_coverage"
        if count
        else "coverage_missing",
        actual_buckets=count,
        missing_buckets=expected - count,
    )


def cvd_trace(snapshot, data, *, as_of, limit=120):
    """Each taker market owns its coverage; neither another market nor OI is required.

    A gap starts a new local calculation origin. This is not a provider reset
    or market-wide cumulative origin. Current-price-future buckets are excluded
    before precision validation. Clipping a tail never reseeds its visible line.
    """
    base = coverage_frame(snapshot, data, as_of=as_of, limit=limit)
    base.update(
        flow_product=data.product,
        relation_to_price="same_market"
        if snapshot.analysis.series.product == data.product
        else "cross_market_context",
    )
    start, end = base["requested_start_open_ms"], base["event_time_ms"]
    try:
        points, segments, current = [], [], None
        with localcontext() as context:
            context.prec, context.rounding = 416, ROUND_HALF_EVEN
            for bucket in data.buckets:
                if bucket.open_ms + DURATION > end:
                    continue
                buy, sell = (_supported(v, exponent=64) for v in (bucket.buy_usd, bucket.sell_usd))
                delta = buy - sell
                if current is None or bucket.open_ms != current["last_close_ms"]:
                    if current is not None:
                        segments.append(current)
                    identity = [
                        data.asset,
                        data.product,
                        "coinglass_reported_OKX_USD_4h",
                        bucket.open_ms,
                        bucket.row_sha256,
                    ]
                    current = dict(
                        segment_id="research-cvd-segment:" + digest(identity),
                        origin_open_ms=bucket.open_ms,
                        last_close_ms=bucket.open_ms,
                        buckets=0,
                        restart_reason="coverage_gap" if current is not None else "capture_start",
                        delta=ZERO,
                    )
                current["last_close_ms"] = bucket.open_ms + DURATION
                current["buckets"] += 1
                current["delta"] += delta
                if bucket.open_ms >= start:
                    points.append(
                        dict(
                            close_ms=bucket.open_ms + DURATION,
                            value=wire(current["delta"]),
                            delta=wire(delta),
                            segment_id=current["segment_id"],
                            row_sha256=bucket.row_sha256,
                        )
                    )
            if current is not None:
                segments.append(current)
        visible = {p["segment_id"] for p in points}
        segments = [
            {**s, "delta": wire(s["delta"])} for s in segments if s["segment_id"] in visible
        ]
        return CVDTrace(
            **base,
            **_coverage(len(points), base["expected_buckets"]),
            points=points,
            segments=segments,
        )
    except ValueError as exc:
        if str(exc) != "research_momentum_unsupported_precision":
            raise
        return CVDTrace(
            **base,
            status="unsupported_precision",
            actual_buckets=0,
            missing_buckets=base["expected_buckets"],
        )


def quantity_oi_trace(snapshot, data, *, as_of, limit=120):
    """Publish native quantity and adjacent-close change; never substitute USD OI.

    The first available quantity remains observed even with no preceding close.
    Missing previous coverage leaves delta unknown. A real zero preceding close
    allows absolute change while percentage remains undefined.
    """
    base = coverage_frame(snapshot, data, as_of=as_of, limit=limit)
    base["unit"] = data.asset
    base["relation_to_price"] = (
        "same_market" if snapshot.analysis.series.product == "SWAP" else "cross_market_context"
    )
    start, end = base["requested_start_open_ms"], base["event_time_ms"]
    rows = {b.open_ms: b for b in data.buckets}
    try:
        points = []
        with localcontext() as context:
            context.prec, context.rounding = 416, ROUND_HALF_EVEN
            for row in data.buckets:
                if not start <= row.open_ms < end:
                    continue
                value = _supported(row.close, exponent=64)
                prior = rows.get(row.open_ms - DURATION)
                before = _supported(prior.close, exponent=64) if prior is not None else None
                change = value - before if before is not None else None
                points.append(
                    dict(
                        close_ms=row.open_ms + DURATION,
                        quantity=value,
                        previous_quantity=before,
                        change=wire(change) if change is not None else None,
                        percent_change=wire(change / before * 100)
                        if before is not None and before != 0
                        else None,
                        row_sha256=row.row_sha256,
                    )
                )
        return QuantityOITrace(
            **base, **_coverage(len(points), base["expected_buckets"]), points=points
        )
    except ValueError as exc:
        if str(exc) != "research_momentum_unsupported_precision":
            raise
        return QuantityOITrace(
            **base,
            status="unsupported_precision",
            actual_buckets=0,
            missing_buckets=base["expected_buckets"],
        )


def cvd_interval(data, *, first_open_ms, second_open_ms):
    """Compare intervening raw deltas, never two rounded cumulative display values.

    Both anchors and every intervening bucket must be present in this source.
    The first anchor delta is excluded. No independent market or OI requirement.
    """
    if (
        type(first_open_ms) is not int
        or type(second_open_ms) is not int
        or first_open_ms % DURATION
        or second_open_ms % DURATION
        or not 0 <= first_open_ms < second_open_ms
    ):
        raise ValueError("participation_interval_bounds_invalid")
    expected = (second_open_ms - first_open_ms) // DURATION + 1
    if expected > 1000:
        raise ValueError("participation_interval_budget_exceeded")
    rows = [b for b in data.buckets if first_open_ms <= b.open_ms <= second_open_ms]
    base = dict(
        first_open_ms=first_open_ms,
        second_open_ms=second_open_ms,
        required_buckets=expected,
        actual_buckets=len(rows),
    )
    if len(rows) != expected:
        return ParticipationInterval(**base, status="coverage_missing")
    try:
        with localcontext() as context:
            context.prec, context.rounding = 416, ROUND_HALF_EVEN
            delta = ZERO
            for b in rows[1:]:
                delta += _supported(b.buy_usd, exponent=64) - _supported(b.sell_usd, exponent=64)
        return ParticipationInterval(
            **base, status="observed", delta=wire(delta), known_at=data.source.published_at
        )
    except ValueError as exc:
        if str(exc) != "research_momentum_unsupported_precision":
            raise
        return ParticipationInterval(**base, status="unsupported_precision")
