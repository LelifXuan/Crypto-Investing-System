"""Refine an existing neckline with same-source lower-period evidence only."""

from datetime import UTC, datetime
from decimal import Decimal

from app.services.closed_candles import candle_close_at, valid_candle

# This ladder is independent of the intrabar sampling rate used to estimate Delta.
# One step per chart. Each parent keeps its own anchors and confirmation clock.
NECKLINE_LOWER = {"1w": "1d", "1d": "4h", "4h": "1h"}


def _time(value: datetime) -> datetime:
    if value.utcoffset() is None:
        raise ValueError("neckline_utc_clock_required")
    return value.astimezone(UTC)


def _price(value: Decimal | str) -> Decimal:
    if not isinstance(value, Decimal | str):
        raise ValueError("neckline_exact_price_required")
    number = Decimal(value)
    if not number.is_finite() or number <= 0:
        raise ValueError("neckline_invalid_price")
    return number


def _sides(values, center, low, high, lag, *, top):
    """Nearest by time on each side. The neighbors of a pivot must be strict."""
    left = right = None
    for i in range(lag, len(values) - lag):
        if not low < values[i] < high:
            continue
        neighbors = values[i - lag : i] + values[i + 1 : i + lag + 1]
        is_swing = values[i] < min(neighbors) if top else values[i] > max(neighbors)
        if not is_swing:
            continue
        if i < center:
            left = i
        elif i > center:
            right = i
            break
    return left, right


def _select(lows, highs, center, low, high, lag, *, top):
    # Retain the original M/W same-kind flanks. Also test support and
    # resistance across the central reversal. Pick by time, never by how
    # tight the resulting range looks or by the latest market price.
    supports = _sides(lows, center, low, high, lag, top=True)
    resistances = _sides(highs, center, low, high, lag, top=False)
    left, right = supports if top else resistances
    fallback = ((left, top), (right, top))
    if left is not None and right is not None:
        values = lows if top else highs
        low, high = sorted((values[left], values[right]))
    choices = []
    for s, r in ((supports[0], resistances[1]), (supports[1], resistances[0])):
        if s is None or r is None or not low <= lows[s] < highs[r] <= high:
            continue
        # A mixed pair must not widen or move an established flank range.
        if lows[s] == low and highs[r] == high:
            continue
        choices.append((abs(s - r), tuple(sorted(((s, True), (r, False))))))
    if len(choices) == 2 and choices[0][0] == choices[1][0]:
        return fallback
    return min(choices)[1] if choices else fallback


def refine_neckline_band(
    rows,
    *,
    instrument_id: str,
    source: str,
    timeframe: str,
    left_at: datetime,
    right_at: datetime,
    as_of: datetime,
    outer_low: Decimal | str,
    outer_high: Decimal | str,
    pattern_type: str = "double_top",
    session_opens=None,
) -> dict:
    """Screen an already known band on closed lower bars in [left_at, right_at).

    The caller supplies ordered CandleRead rows, the parent identity, the lower
    timeframe and the decision clock. The parent anchors and outer band must
    already have been observable at that clock. For non-24/7 sources provide the
    expected session opens for this interval from the source's session calendar.
    Never interpolate a missed bar, translate a ticker or splice price sources.
    """
    if pattern_type not in {"double_top", "double_bottom"}:
        raise ValueError("neckline_unknown_pattern")
    start, end, cutoff = map(_time, (left_at, right_at, as_of))
    low, high = _price(outer_low), _price(outer_high)
    if start >= end or low > high or not source.strip() or not instrument_id.strip():
        raise ValueError("neckline_invalid_scope")
    result = {
        "status": "unchanged",
        "outer_low": format(low, "f"),
        "outer_high": format(high, "f"),
        "low": format(low, "f"),
        "high": format(high, "f"),
        "left": None,
        "center": None,
        "right": None,
        "sensitive": None,
        "reason": None,
    }
    if cutoff < end:
        return {**result, "reason": "window_not_closed"}
    if low == high:
        return {**result, "reason": "zero_width_band"}

    bars = [row for row in rows if start <= _time(row.ts_open) < end]
    if not bars:
        return {**result, "reason": "no_closed_bars"}
    if any(
        row.instrument_id != instrument_id
        or row.source != source
        or row.timeframe != timeframe
        or not valid_candle(row)
        for row in bars
    ):
        return {**result, "reason": "incompatible_candles"}
    opens = [_time(row.ts_open) for row in bars]
    ends = [candle_close_at(opened, timeframe) for opened in opens]
    if any(stamp is None or stamp > end for stamp in ends):
        return {**result, "reason": "incomplete_lower_bar"}
    if session_opens is None:
        complete = opens[0] == start and ends[-1] == end and opens[1:] == ends[:-1]
    else:
        expected = [stamp for stamp in map(_time, session_opens) if start <= stamp < end]
        complete = expected == opens and all(
            a <= b for a, b in zip(ends[:-1], opens[1:], strict=True)
        )
    if not complete:
        return {**result, "reason": "discontinuous_history"}

    top = pattern_type == "double_top"
    lows, highs = [row.low for row in bars], [row.high for row in bars]
    values = lows if top else highs
    extremum = min(values) if top else max(values)
    if extremum != (low if top else high):
        return {**result, "reason": "outer_extreme_mismatch"}
    if values.count(extremum) != 1:
        return {**result, "reason": "ambiguous_center"}
    center = values.index(extremum)

    def point(index, known_at, price):
        return {
            "time": opens[index].isoformat(),
            "price": format(price, "f"),
            "confirmed_at": known_at.isoformat(),
        }

    # Finding the center itself requires the full interval. No pivot counts
    # until the second subsequent lower bar has actually closed.
    result["center"] = point(center, end, extremum)
    pair = _select(lows, highs, center, low, high, 2, top=top)
    result["sensitive"] = any(
        _select(lows, highs, center, low, high, lag, top=top) != pair for lag in (1, 3)
    )
    prices = []
    for side, (index, support) in zip(("left", "right"), pair, strict=True):
        if index is None:
            continue
        price = (lows if support else highs)[index]
        prices.append(price)
        result[side] = {
            **point(index, ends[index + 2], price),
            "role": "support" if support else "resistance",
        }
    if len(prices) < 2:
        return {**result, "reason": "missing_flanking_swing"}
    if prices[0] == prices[1]:
        return {**result, "reason": "coincident_swings"}
    inner_low, inner_high = sorted(prices)
    return {
        **result,
        "status": "refined",
        "low": format(inner_low, "f"),
        "high": format(inner_high, "f"),
    }
