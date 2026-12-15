"""Exact, causal swing comparisons from immutable prices; no network or database writes."""

import hashlib
import json
from collections import Counter
from decimal import ROUND_HALF_EVEN, Decimal, localcontext

from app.schemas.research_divergence import (
    DivergenceAnchor,
    DivergenceHistogramContext,
    DivergenceHistogramWave,
    DivergenceMetric,
    DivergenceReferenceContact,
    ResearchDivergenceEvent,
    ResearchDivergenceFrame,
    ResearchDivergenceTrace,
    divergence_kind,
)
from app.schemas.research_price import PRICE_EMA_PROFILES
from app.services.research_momentum import _supported, momentum_frame
from app.services.research_price import FORMULA_VERSION, _pivots
from app.services.research_technical import fibonacci

ZERO = Decimal(0)
INDICATORS = ("macd_dif", "macd_histogram", "rsi14")


def divergence_trace(snapshot, history, *, limit=120):
    """Render-only tail; indicators start at the same full archive origin as events."""
    if type(limit) is not int or not 1 <= limit <= 480:
        raise ValueError("divergence_trace_limit_invalid")
    frame = divergence_frame(snapshot, history, limit=1)
    points = []
    if frame.status == "ready":
        bars = [
            b for b in history.candles if frame.first_open_ms <= b.ts_open < frame.event_time_ms
        ]
        series = divergence_series([b.close for b in bars])
        for index in range(max(0, len(bars) - limit), len(bars)):
            points.append(
                dict(
                    open_ms=bars[index].ts_open,
                    dif=series["macd_dif"][index],
                    histogram=series["macd_histogram"][index],
                    rsi=series["rsi14"][index],
                )
            )
    return ResearchDivergenceTrace(frame=frame, points=points)


def _digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


def _rounded(value):
    with localcontext() as context:
        context.prec, context.rounding = 64, ROUND_HALF_EVEN
        return _supported(+value)


def divergence_series(closes):
    """Match published momentum-v1 initialization and 64-digit rounding at every prefix.

    MACD's histogram is line minus EMA9(line), without the display-only x2.
    The first 33 MACD points and first 14 RSI points remain unavailable.
    """
    values = {name: [] for name in INDICATORS}
    with localcontext() as context:
        context.prec, context.rounding = 64, ROUND_HALF_EVEN
        fast = slow = closes[0]
        signal = gain = loss = ZERO
        for index, close in enumerate(closes):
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
            values["macd_dif"].append(_supported(line) if index >= 33 else None)
            values["macd_histogram"].append(_supported(line - signal) if index >= 33 else None)
            values["rsi14"].append(
                _supported(100 * gain / (gain + loss)) if index >= 14 and gain + loss else None
            )
    return values


def _ema_series(closes, periods=PRICE_EMA_PROFILES[FORMULA_VERSION]):
    # Reference levels match research_price._ema's Decimal34 operation order.
    # Each stored point is available only after that bar closes.
    result = {}
    with localcontext() as context:
        context.prec, context.rounding = 34, ROUND_HALF_EVEN
        for period in periods:
            current = closes[0]
            rows = [current]
            alpha = Decimal(2) / (period + 1)
            for value in closes[1:]:
                current += alpha * (value - current)
                rows.append(current)
            result[period] = rows
    return result


def _anchor(pivot, first_open, duration):
    return DivergenceAnchor(
        role=pivot["role"],
        index=(pivot["anchor_open_ms"] - first_open) // duration,
        open_ms=pivot["anchor_open_ms"],
        price=pivot["price"],
        confirmed_at_ms=pivot["confirmed_at_ms"],
    )


def _anchors(bars, duration):
    raw = _pivots(bars, duration)
    ambiguous = {t for t, n in Counter(p["anchor_open_ms"] for p in raw).items() if n > 1}
    confirmed = [
        _anchor(p, bars[0].ts_open, duration) for p in raw if p["anchor_open_ms"] not in ambiguous
    ]
    candidates = []
    # Only already-closed tail bars can form candidates. No future right bars
    # are assumed, and simultaneous high/low candidates remain ambiguous.
    for i in range(max(2, len(bars) - 2), len(bars)):
        segment = bars[i - 2 :]
        found = []
        for field, role, extreme in (("low", "support", min), ("high", "resistance", max)):
            sample = [getattr(b, field) for b in segment]
            price = getattr(bars[i], field)
            if price == extreme(sample) and sample.count(price) == 1:
                found.append(
                    DivergenceAnchor(
                        role=role,
                        index=i,
                        open_ms=bars[i].ts_open,
                        price=price,
                    )
                )
        if len(found) == 1:
            candidates.extend(found)
        elif len(found) > 1:
            ambiguous.add(bars[i].ts_open)
    return confirmed, candidates, ambiguous


def _pairs(confirmed, candidates, ambiguous):
    for role in ("support", "resistance"):
        rows = [p for p in confirmed if p.role == role]
        pairs = list(zip(rows, rows[1:], strict=False))
        if rows:
            pairs.extend((rows[-1], p) for p in candidates if p.role == role)
        for first, second in pairs:
            if any(first.open_ms <= t <= second.open_ms for t in ambiguous):
                continue
            middle = [
                p for p in confirmed if p.role != role and first.index < p.index < second.index
            ]
            if not middle:
                continue
            # The intervening actual swing, not the latest close, is the price
            # confirmation boundary. Equal prices select the earlier anchor.
            price = (max if role == "support" else min)(p.price for p in middle)
            neckline = next(p for p in middle if p.price == price)
            yield first, second, neckline


def _metrics(first, second, series):
    result = []
    for name in INDICATORS:
        left, right = series[name][first.index], series[name][second.index]
        status = "observed"
        if left is None or right is None:
            status = (
                "insufficient_history"
                if first.index < (14 if name == "rsi14" else 33)
                else "flat_undefined"
            )
        result.append(
            DivergenceMetric(
                name=name,
                first=left,
                second=right,
                status=status,
                kind=divergence_kind(first.role, first.price, second.price, left, right),
            )
        )
    return tuple(result)


def _histogram_index(values):
    """O(n) run boundaries and prefix aggregates, including partial waves."""
    runs, by_index, aggregates = [], {}, {}
    index = 0
    while index < len(values):
        current = values[index]
        if current is None or not current:
            index += 1
            continue
        start, positive = index, current > 0
        with localcontext() as context:
            context.prec, context.rounding = 416, ROUND_HALF_EVEN
            area = peak = ZERO
            peak_index = start
            while (
                index < len(values)
                and values[index] is not None
                and values[index] != 0
                and (values[index] > 0) == positive
            ):
                magnitude = values[index].copy_abs()
                area += magnitude
                if magnitude > peak:
                    peak, peak_index = magnitude, index
                aggregates[index] = (area, peak, peak_index)
                by_index[index] = len(runs)
                index += 1
        runs.append((start, index, positive))
    return runs, by_index, aggregates


def histogram_context(
    values, bars, first_index, second_index, evaluated_index, duration, *, indexed=None
):
    """Clip prefix aggregates at formation; a future run ending is never evidence."""
    runs, by_index, aggregates = indexed or _histogram_index(values)

    def wave_at(anchor):
        identity = by_index.get(anchor)
        if identity is None or anchor > evaluated_index:
            return None
        start, end, positive = runs[identity]
        retained_end = min(end, evaluated_index + 1)
        area, peak, peak_index = aggregates[retained_end - 1]
        with localcontext() as context:
            context.prec, context.rounding = 416, ROUND_HALF_EVEN
            return DivergenceHistogramWave(
                side="positive" if positive else "negative",
                first_open_ms=bars[start].ts_open,
                last_close_ms=bars[retained_end - 1].ts_open + duration,
                bars=retained_end - start,
                peak_abs=peak,
                peak_open_ms=bars[peak_index].ts_open,
                area_abs=_rounded(area),
                mean_abs=_rounded(area / (retained_end - start)),
                complete_at_ms=(
                    bars[end].ts_open + duration
                    if end <= evaluated_index and values[end] is not None
                    else None
                ),
                left_censored=start == 0 or values[start - 1] is None,
            )

    a, b = by_index.get(first_index), by_index.get(second_index)
    first, second = wave_at(first_index), wave_at(second_index)
    peak = area_relation = "unavailable"
    if first is not None and second is not None:
        if a == b:
            peak = area_relation = "same_wave"
        elif first.side != second.side:
            peak = area_relation = "opposite_sides"
        else:
            if not first.left_censored and not second.left_censored:
                peak = (
                    "contracting"
                    if second.peak_abs < first.peak_abs
                    else "expanding"
                    if second.peak_abs > first.peak_abs
                    else "equal"
                )
            area_relation = "partial_wave"
            if (
                not first.left_censored
                and not second.left_censored
                and first.complete_at_ms is not None
                and second.complete_at_ms is not None
            ):
                area_relation = (
                    "smaller"
                    if second.area_abs < first.area_abs
                    else "larger"
                    if second.area_abs > first.area_abs
                    else "equal"
                )
    previous = values[evaluated_index - 1] if evaluated_index else None
    latest, motion = values[evaluated_index], "unavailable"
    if previous is not None and latest is not None:
        if previous * latest < 0:
            motion = "crossed_zero"
        else:
            motion = (
                "contracting"
                if latest.copy_abs() < previous.copy_abs()
                else "expanding"
                if latest.copy_abs() > previous.copy_abs()
                else "unchanged"
            )
    return DivergenceHistogramContext(
        evaluated_close_ms=bars[evaluated_index].ts_open + duration,
        previous=previous,
        latest=latest,
        motion=motion,
        first_wave=first,
        second_wave=second,
        peak_relation=peak,
        area_relation=area_relation,
    )


def _lifecycle(first, second, neckline, bars, duration, expiry_bars):
    if second.confirmed_at_ms is None:
        return dict(
            lifecycle="candidate",
            formed_close_ms=None,
            pending_right_bars=second.index + 3 - len(bars),
        )
    formed = second.confirmed_at_ms
    expiry = formed + expiry_bars * duration
    confirmation = invalidation = None
    for row in bars[second.index + 2 :]:
        close_ms = row.ts_open + duration
        if close_ms > expiry:
            break
        failed = row.close < second.price if first.role == "support" else row.close > second.price
        if failed:
            invalidation = close_ms
            break
        recovered = (
            row.close > neckline.price if first.role == "support" else row.close < neckline.price
        )
        if recovered and confirmation is None:
            confirmation = close_ms
    state = (
        "invalidated"
        if invalidation is not None
        else "expired"
        if bars[-1].ts_open + duration >= expiry
        else "price_confirmed"
        if confirmation is not None
        else "watching"
    )
    return dict(
        lifecycle=state,
        formed_close_ms=formed,
        pending_right_bars=0,
        confirmation_close_ms=confirmation,
        invalidation_close_ms=invalidation,
        expiry_close_ms=expiry,
    )


def _wave_kinds(histogram, first, second):
    """A negative trough comparison is distinct from two positive peaks.

    Complete area and observed-so-far peaks remain separate MACD descriptions,
    without treating them as independent confirmations.
    """
    waves = histogram.first_wave, histogram.second_wave
    expected_side = "negative" if first.role == "support" else "positive"
    sign = Decimal(-1 if expected_side == "negative" else 1)
    result = {}
    for name, relation in (("peak", histogram.peak_relation), ("area", histogram.area_relation)):
        valid = all(w is not None and w.side == expected_side for w in waves) and relation in {
            "contracting",
            "expanding",
            "equal",
            "smaller",
            "larger",
        }
        result[f"{name}_kind"] = divergence_kind(
            first.role,
            first.price,
            second.price,
            getattr(waves[0], f"{name}_abs").copy_sign(sign) if valid else None,
            getattr(waves[1], f"{name}_abs").copy_sign(sign) if valid else None,
        )
    return histogram.model_copy(update=result)


def _reference_contacts(snapshot, bars, emas, touch, *, source_series=None):
    """Use levels known from bars closed before the contact candle opens.

    The immutable snapshot may have been collected later. That knowledge clock
    remains in source_published_at; these are mathematical historical contacts,
    not a claim that the system observed them in real time.
    """
    series = source_series or snapshot.analysis.series
    prior = [b for b in bars if b.ts_open + series.duration_ms <= touch.ts_open]
    if not prior:
        return ()
    count = len(prior)
    base = dict(
        source_snapshot_id=snapshot.snapshot_id,
        source_input_hash=snapshot.analysis.input_hash,
        source_series=series,
        source_published_at=snapshot.published_at,
        basis_close_ms=prior[-1].ts_open + series.duration_ms,
        prefix_hash=_digest([series.model_dump(), [b.model_dump(mode="json") for b in prior]]),
    )
    result = []

    def add(kind, label, low, high, anchors=()):
        if low > 0 and touch.low <= high and touch.high >= low:
            result.append(
                DivergenceReferenceContact(
                    **base,
                    kind=kind,
                    label=label,
                    lower=low,
                    upper=high,
                    fib_anchors=anchors,
                )
            )

    for period in emas:
        if period >= 144:
            continue
        if count >= period:
            add("ema", f"EMA{period}", emas[period][count - 1], emas[period][count - 1])
    for low, high, name in ((144, 169, "fast"), (576, 676, "slow")):
        if count >= high:
            values = [emas[p][count - 1] for p in (low, high)]
            add(f"vegas_{name}", f"VEGAS{low}/{high}", min(values), max(values))
    with localcontext() as context:
        context.prec, context.rounding = 64, ROUND_HALF_EVEN
        fib = fibonacci(prior, series.duration_ms, prior[-1].close)
    if fib.status == "ready":
        anchors = tuple(
            DivergenceAnchor(
                role=a.role,
                index=(a.anchor_open_ms - bars[0].ts_open) // series.duration_ms,
                open_ms=a.anchor_open_ms,
                price=a.price,
                confirmed_at_ms=a.confirmed_at_ms,
            )
            for a in fib.anchors
        )
        for level in fib.levels:
            if level.kind == "extension" and fib.extension_status != "ready":
                continue
            add(
                f"fib_{level.kind}",
                f"Fib {level.kind} {level.ratio}",
                level.price,
                level.price,
                anchors,
            )
    return tuple(result)


def divergence_frame(snapshot, history, *, limit=12, expiry_bars=12, daily_reference=None):
    """Bounded pure projection; caller must check publication availability at as_of.

    Expiry is an explicit observation horizon, not a fitted trading parameter.
    Formation metrics are frozen; subsequent closes only update lifecycle.
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 64:
        raise ValueError("divergence_limit_invalid")
    if (
        isinstance(expiry_bars, bool)
        or not isinstance(expiry_bars, int)
        or not 1 <= expiry_bars <= 120
    ):
        raise ValueError("divergence_expiry_invalid")
    verified = momentum_frame(snapshot, history)
    base = {
        key: getattr(verified, key)
        for key in (
            "snapshot_id",
            "input_hash",
            "series",
            "source_available_at",
            "source_published_at",
            "first_open_ms",
            "event_time_ms",
            "closed_bars",
        )
    }
    base.update(history_document=snapshot.history_document, limit=limit, expiry_bars=expiry_bars)
    if verified.status != "ready":
        return ResearchDivergenceFrame(**base, status=verified.status)
    bars = [
        b for b in history.candles if verified.first_open_ms <= b.ts_open < verified.event_time_ms
    ]
    duration = verified.series.duration_ms
    try:
        for bar in bars:
            for value in (bar.open, bar.high, bar.low, bar.close):
                _supported(value, exponent=64)
        closes = [b.close for b in bars]
        series = divergence_series(closes)
        emas = _ema_series(closes, PRICE_EMA_PROFILES[snapshot.analysis.formula_version])
        daily = None
        if daily_reference:
            day_snapshot, day_history = daily_reference
            base.update(
                daily_reference_status="unavailable",
                daily_reference_snapshot_id=day_snapshot.snapshot_id,
            )
            frame = momentum_frame(day_snapshot, day_history)
            if (
                frame.series.model_copy(update={"timeframe": verified.series.timeframe})
                != verified.series
            ):
                raise ValueError("divergence_daily_reference_market_mismatch")
            if frame.series.timeframe != "1d":
                raise ValueError("divergence_daily_reference_timeframe")
            if frame.status == "ready":
                daily_bars = [
                    b
                    for b in day_history.candles
                    if frame.first_open_ms <= b.ts_open < frame.event_time_ms
                ]
                try:
                    for bar in daily_bars:
                        for value in (bar.open, bar.high, bar.low, bar.close):
                            _supported(value, exponent=64)
                    daily = (
                        day_snapshot,
                        daily_bars,
                        _ema_series(
                            [b.close for b in daily_bars],
                            PRICE_EMA_PROFILES[day_snapshot.analysis.formula_version],
                        ),
                    )
                    base["daily_reference_status"] = "projected"
                except ValueError as exc:
                    if str(exc) != "research_momentum_unsupported_precision":
                        raise
        confirmed, candidates, ambiguous = _anchors(bars, duration)
        histogram_index = _histogram_index(series["macd_histogram"])
        checked, matched = 0, []
        for first, second, neckline in _pairs(confirmed, candidates, ambiguous):
            checked += 1
            metrics = _metrics(first, second, series)
            evaluated = second.index + 2 if second.confirmed_at_ms is not None else len(bars) - 1
            histogram = _wave_kinds(
                histogram_context(
                    series["macd_histogram"],
                    bars,
                    first.index,
                    second.index,
                    evaluated,
                    duration,
                    indexed=histogram_index,
                ),
                first,
                second,
            )
            if (
                any(m.kind != "none" for m in metrics)
                or histogram.peak_kind != "none"
                or histogram.area_kind != "none"
            ):
                matched.append((first, second, neckline, metrics, histogram))
        matched.sort(key=lambda item: (item[1].index, item[1].role))
        events = []
        for first, second, neckline, metrics, histogram in matched[-limit:]:
            contacts = _reference_contacts(snapshot, bars, emas, bars[second.index])
            if daily:
                contacts += _reference_contacts(*daily, bars[second.index])
            events.append(
                ResearchDivergenceEvent(
                    event_id="research-divergence:"
                    + _digest(
                        [
                            "research-divergence-v1",
                            verified.series.model_dump(),
                            first.role,
                            first.open_ms,
                            second.open_ms,
                        ]
                    ),
                    first=first,
                    second=second,
                    neckline=neckline,
                    metrics=metrics,
                    histogram=histogram,
                    contacts=contacts,
                    **_lifecycle(first, second, neckline, bars, duration, expiry_bars),
                )
            )
        return ResearchDivergenceFrame(
            **base,
            status="ready",
            checked_pairs=checked,
            ambiguous_anchor_count=len(ambiguous),
            matched_events=len(matched),
            omitted_older_events=max(0, len(matched) - limit),
            events=tuple(events),
        )
    except ValueError as exc:
        if str(exc) != "research_momentum_unsupported_precision":
            raise
        return ResearchDivergenceFrame(**base, status="unsupported_precision")
