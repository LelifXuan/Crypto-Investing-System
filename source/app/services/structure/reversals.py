"""Closed-bar M/W observations. Anchor discovery advances only with the available prefix."""

from decimal import Decimal, localcontext
from operator import neg

from app.services.closed_candles import candle_close_at, select_closed_window

from .common import build_structure_id
from .pivots import adaptive_pivot_parameters


def _anchor(rows, index, price, role):
    return {
        "time": rows[index].ts_open.isoformat(),
        "index": index,
        "price": format(price, "f"),
        "role": role,
    }


def _observe(
    rows, instrument, timeframe, left, lag, top, extremes, opposite, closes, *, reference=False
):
    # Work in the coordinates of a top. Negating W prices mirrors every ordering,
    # so top and bottom share exactly the same trigger and retirement clocks.
    price = (lambda value: value) if top else neg
    peak = extremes[left]
    prior = min(closes[max(0, left - 4 * lag) : left])
    neck = left + 1
    outer_seen = peak
    after_neck = None
    right = confirmed = ended = None
    stage = None
    for i in range(left + 1, len(rows)):
        if confirmed is None:
            # A provisional second test may still be rising into an unequal
            # right peak. Only the reference layer follows it until its lag
            # elapses. A mature pair retains the original cancellation rule.
            if (
                right is not None
                and closes[i] > max(peak, extremes[right])
                and not (reference and i - right <= lag)
            ):
                return None
            if i - left > 120:
                return None
            if right is None:
                # Spacing limits which bars may anchor a pattern. It must never
                # hide an intervening wick, even when that bar moves the neck.
                outer_seen = max(outer_seen, extremes[i])
                # A neckline must have turned before the second test. The current
                # bar's range cannot create both anchors in an unknowable order.
                if opposite[i] <= opposite[neck]:
                    neck = i
                    after_neck = None
                    continue
                after_neck = extremes[i] if after_neck is None else max(after_neck, extremes[i])
                depth = peak - opposite[neck]
                if neck - left < lag or i - neck < lag or depth <= 0:
                    continue
                # Only the separate observation layer admits unequal extrema.
                # Keep the original near-equality gate for existing consumers.
                tolerance = depth * Decimal(".35")
                if not reference:
                    tolerance = min(abs(peak) * Decimal(".035"), tolerance)
                if outer_seen > peak + tolerance:
                    return None
                # A weaker later bar cannot stand in for a premature second
                # extreme. The two anchors must also span the entire pattern.
                if (
                    extremes[i] < after_neck
                    or max(peak, extremes[i]) < outer_seen
                    or prior >= opposite[neck]
                    or depth < abs(peak) * Decimal(".01")
                    or abs(extremes[i] - peak) > tolerance
                ):
                    continue
                right = i
            # A further test before confirmation can move the right anchor.
            # Retain the first extreme and the known neckline.
            if right != i and extremes[i] > extremes[right]:
                if extremes[i] > peak + tolerance:
                    return None
                if reference and (
                    opposite[i] <= opposite[neck] or min(opposite[right:i]) < opposite[neck]
                ):
                    # A new wick must not be skipped. A bar testing both the
                    # neck and the new peak cannot order those events either.
                    return None
                right = i
            outer = max(peak, extremes[right])
            height = outer - opposite[neck]
            target = opposite[neck] - height
            if price(target) <= 0 or closes[i] > outer:
                return None
            if closes[i] < opposite[neck]:
                confirmed = i
                stage = "confirmed"
            elif i - right >= lag:
                stage = "awaiting_neckline"
            else:
                stage = "testing_second_extreme"
        if confirmed is not None:
            if closes[i] > outer or closes[i] <= target:
                stage = "invalidated" if closes[i] > outer else "completed"
                ended = i
                break
    if right is None:
        return None
    kind = "double_top" if top else "double_bottom"
    trigger = "breakdown_confirm" if top else "breakout_confirm"
    if ended is not None:
        status = stage
    elif confirmed is not None:
        status = "breakdown_confirmed" if top else "breakout_confirmed"
    else:
        status = "near_breakout" if closes[-1] - opposite[neck] <= height / 4 else "forming"
    result = {
        "id": build_structure_id(
            instrument, timeframe, kind, rows[left].ts_open, rows[neck].ts_open
        ),
        "pattern_type": kind,
        "display_name": "M 顶" if top else "W 底",
        "direction_bias": "bearish" if top else "bullish",
        "status": status,
        "stage": stage,
        "levels": {
            "neckline": format(price(opposite[neck]), "f"),
            trigger: format(price(opposite[neck]), "f"),
            "take_profit_1": format(price(target), "f"),
            "invalidation": format(price(outer), "f"),
            "pattern_height": format(height, "f"),
        },
        "anchors": [
            _anchor(rows, left, price(peak), "first_extreme"),
            _anchor(rows, neck, price(opposite[neck]), "neckline"),
            _anchor(rows, right, price(extremes[right]), "second_extreme"),
        ],
        "confirmation_time": candle_close_at(rows[confirmed].ts_open, timeframe).isoformat()
        if confirmed is not None
        else None,
        "ended_at": candle_close_at(rows[ended].ts_open, timeframe).isoformat()
        if ended is not None
        else None,
    }
    if reference and ended is None:
        _describe_observation(result, rows, timeframe, top, extremes, opposite, closes, confirmed)
    return result


def _volume_comparison(value, previous):
    if value is None or not value or not previous:
        return None
    return "higher" if value > previous else "lower" if value < previous else "equal"


def _describe_observation(item, rows, timeframe, top, extremes, opposite, closes, confirmed):
    """Describe the price evidence only. Neither participant intent nor orders are inferred."""
    left, neck, right = (point["index"] for point in item["anchors"])
    peak = extremes[left]
    difference = extremes[right] - peak
    wick = opposite[neck]
    near = min(abs(peak) * Decimal(".035"), (peak - wick) * Decimal(".35"))
    if abs(difference) <= near:
        variant = "equal"
    else:
        side = "right" if difference > 0 else "left"
        variant = f"{side}_higher" if top else f"{side}_lower"

    # Both limits belong to the interval strictly between the two extrema.
    # The lowest close need not be the candle with the lowest wick. Neither a
    # later breakdown nor a recovery may move the original reference band.
    body = min(closes[left + 1 : right])
    low, high = (wick, body) if top else (-body, -wick)

    def closed(index):
        return candle_close_at(rows[index].ts_open, timeframe).isoformat()

    retest = reclaim = None
    if confirmed is not None:
        for i in range(confirmed + 1, len(rows)):
            if closes[i] > body:
                reclaim = reclaim or closed(i)
                item["stage"] = "reclaimed"
            elif closes[i] >= wick:
                retest = retest or closed(i)
                item["stage"] = "retested"
            else:
                item["stage"] = "confirmed"

    first, second = rows[left].volume, rows[right].volume
    volume = rows[confirmed].volume if confirmed is not None else None
    item.update(
        id=build_structure_id("mw-band-v1", rows[left].source, item["id"]),
        instrument_id=rows[left].instrument_id,
        source=rows[left].source,
        timeframe=timeframe,
        variant=variant,
        neckline_band={"low": format(low, "f"), "high": format(high, "f")},
        retest_time=retest,
        reclaim_time=reclaim,
        latest_close=format(rows[-1].close, "f"),
        latest_closed_at=closed(-1),
        volume_evidence={
            "first": format(first, "f"),
            "second": format(second, "f"),
            "confirmation": format(volume, "f") if volume is not None else None,
            "second_vs_first": _volume_comparison(second, first),
            "confirmation_vs_second": _volume_comparison(volume, second),
        },
    )


def reversal_scenarios(instrument, timeframe, rows):
    """Project active and most recently resolved reversals independently of region ranking."""
    return _project(instrument, timeframe, rows, reference=False)


def reversal_observations(instrument, timeframe, rows):
    """Return one live M and W at most, separate from signals and classic region ranking.

    Supply the same time-ordered closed-bar prefix as for reversal_scenarios.
    Confirmation is historical; the current stage describes the latest close.
    """
    active, _ = _project(instrument, timeframe, rows, reference=True)
    return active


def _project(instrument, timeframe, rows, *, reference):
    if not rows:
        return [], []
    cutoff = candle_close_at(rows[-1].ts_open, timeframe)
    if cutoff is None:
        return [], []
    # The caller supplies closed bars. Use the reference-analysis continuity,
    # OHLCV and source checks without backdating this last bar's close.
    window = select_closed_window(rows, timeframe, as_of=cutoff)
    tail = window.candles
    if not tail or window.excluded_unclosed or not tail[-1].source.strip():
        return [], []
    last = tail[-1]
    if last.instrument_id != instrument or last.timeframe not in (
        timeframe,
        "1M" if timeframe == "30d" else timeframe,
    ):
        return [], []
    offset = len(rows) - len(tail)
    with localcontext() as ctx:
        # Closed reference inputs admit 100 digits and adjusted exponents ±128.
        ctx.prec = 384
        active, recent = _scan(instrument, timeframe, tail, reference=reference)
    for item in active + recent:
        for point in item["anchors"]:
            point["index"] += offset
    return active, recent


def _scan(instrument, timeframe, rows, *, reference=False):
    active, recent = [], []
    lag, _ = adaptive_pivot_parameters(timeframe, len(rows))
    for top in (True, False):
        extremes = [row.high if top else -row.low for row in rows]
        opposite = [row.low if top else -row.high for row in rows]
        closes = [row.close if top else -row.close for row in rows]
        observations = []
        for left in range(lag, len(rows) - 2 * lag):
            if extremes[left] <= max(extremes[left - lag : left]) or extremes[left] < max(
                extremes[left + 1 : left + lag + 1]
            ):
                continue
            item = _observe(
                rows,
                instrument,
                timeframe,
                left,
                lag,
                top,
                extremes,
                opposite,
                closes,
                reference=reference,
            )
            if item is not None:
                observations.append(item)
        live = [item for item in observations if item["ended_at"] is None]
        if live:
            # A new test must not displace an already confirmed or fully formed peer.
            maturity = {
                "confirmed": 2,
                "retested": 2,
                "reclaimed": 2,
                "awaiting_neckline": 1,
                "testing_second_extreme": 0,
            }
            active.append(
                max(live, key=lambda item: (maturity[item["stage"]], item["anchors"][-1]["index"]))
            )
        history = [item for item in observations if item["ended_at"]]
        if history:
            recent.append(max(history, key=lambda item: item["ended_at"]))
    return active, recent
