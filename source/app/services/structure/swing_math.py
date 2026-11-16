"""Exact, unit-independent measurements of an observed swing sequence.

The legacy pivot detector projects prices to float. Validate that projection
against its source candle, then use the original Decimal prices for every ratio
and persisted coordinate. No statistic here establishes a BOS/CHoCH event.
"""

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from math import isfinite

from app.services.closed_candles import candle_close_at as candle_close_at

SWING_FORMULA_VERSION = "swing-relative-observation-v2"
MIN_SWING_BARS = 8


def price(value):
    if value is None or isinstance(value, bool):
        raise ValueError("missing_price")
    number = value if isinstance(value, Decimal) else Decimal(str(value))
    if not number.is_finite() or number <= 0:
        raise ValueError("invalid_price")
    if abs(number.adjusted()) > 128 or len(number.as_tuple().digits) > 100:
        raise OverflowError("unsupported_precision")
    return number


def price_text(value):
    text = format(price(value), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def validated_pivot_point(pivot, candles):
    error = {"index": pivot.index, "ts": str(pivot.ts)}
    if (
        isinstance(pivot.index, bool)
        or not isinstance(pivot.index, int)
        or not 0 <= pivot.index < len(candles)
    ):
        return None, {**error, "reason": "index_out_of_range"}
    candle = candles[pivot.index]
    if pivot.ts != candle.ts_open:
        return None, {**error, "reason": "timestamp_index_mismatch"}
    if pivot.kind not in {"high", "low"}:
        return None, {**error, "reason": "invalid_pivot_kind"}
    if pivot.index + 2 >= len(candles):
        return None, {**error, "reason": "unclosed_confirmation_window"}
    try:
        high, low = price(candle.high), price(candle.low)
        actual = high if pivot.kind == "high" else low
        # This comparison only validates the old detector's lossy projection;
        # the exact original candle price is the arithmetic/identity input.
        matches = (
            (isfinite(pivot.price) and pivot.price == float(actual))
            if isinstance(pivot.price, float)
            else price(pivot.price) == actual
        )
    except (ValueError, TypeError, InvalidOperation, OverflowError):
        return None, {**error, "reason": "invalid_pivot_price"}
    if not matches:
        return None, {**error, "reason": "price_candle_mismatch"}
    return {
        "ts": candle.ts_open.astimezone(UTC).isoformat(),
        "price": price_text(actual),
        "label": pivot.kind,
        "index": pivot.index,
        "confirmed": True,
        "candle_high": price_text(high),
        "candle_low": price_text(low),
    }, None


def symmetry(prices):
    tail = prices[-6:]
    if len(tail) < 4:
        return None
    distances = [abs(right - left) for left, right in zip(tail, tail[1:], strict=False)]
    average = sum(distances) / len(distances)
    if not average:
        return None
    deviation = sum(abs(item - average) for item in distances) / len(distances)
    return float(max(Fraction(1, 5), 1 - deviation / average))


def measure(candles, pivots, timeframe):
    result = {"availability": "insufficient_sample", "points": [], "errors": []}
    if not candles:
        return result
    hours = {"1h": 1, "4h": 4, "1d": 24, "1w": 168, "30d": 720}.get(timeframe)
    if hours is None or len(candles) > 5000:
        return {**result, "availability": "unsupported_input"}
    rows = []
    try:
        previous = None
        for candle in candles:
            stamp = candle.ts_open
            if not isinstance(stamp, datetime) or stamp.utcoffset() is None:
                raise ValueError("invalid_clock")
            if previous is not None and stamp != candle_close_at(previous, timeframe):
                return {**result, "availability": "discontinuous_history"}
            if candle_close_at(stamp, timeframe) is None:
                return {**result, "availability": "unsupported_input"}
            previous = stamp
            op, high, low, close = (
                price(getattr(candle, key)) for key in ("open", "high", "low", "close")
            )
            if low > min(op, close) or high < max(op, close) or low > high:
                raise ValueError("invalid_ohlc")
            rows.append(tuple(Fraction(value) for value in (op, high, low, close)))
    except OverflowError:
        return {**result, "availability": "unsupported_precision"}
    except (ValueError, TypeError, AttributeError, InvalidOperation):
        return {**result, "availability": "invalid_input"}
    for pivot in pivots:
        point, error = validated_pivot_point(pivot, candles)
        if point is not None:
            result["points"].append(point)
        else:
            result["errors"].append(error)
    points = result["points"]
    if result["errors"]:
        return {**result, "availability": "invalid_anchors"}
    if any(
        right["index"] <= left["index"] or right["label"] == left["label"]
        for left, right in zip(points, points[1:], strict=False)
    ):
        return {**result, "availability": "ambiguous_anchor_order"}
    highs = [Fraction(Decimal(p["price"])) for p in points if p["label"] == "high"]
    lows = [Fraction(Decimal(p["price"])) for p in points if p["label"] == "low"]
    if len(rows) < MIN_SWING_BARS or min(len(highs), len(lows)) < 2:
        return result
    recent = rows[-6:]
    recent_low, recent_high = min(row[2] for row in recent), max(row[1] for row in recent)
    width = recent_high - recent_low
    regularity = symmetry([Fraction(Decimal(p["price"])) for p in points])
    if not width or regularity is None:
        return {**result, "availability": "degenerate_range"}
    counts = {
        "higher_highs": sum(b > a for a, b in zip(highs, highs[1:], strict=False)),
        "lower_highs": sum(b < a for a, b in zip(highs, highs[1:], strict=False)),
        "higher_lows": sum(b > a for a, b in zip(lows, lows[1:], strict=False)),
        "lower_lows": sum(b < a for a, b in zip(lows, lows[1:], strict=False)),
    }
    trend = Fraction(
        counts["higher_highs"]
        + counts["higher_lows"]
        - counts["lower_highs"]
        - counts["lower_lows"],
        len(points),
    )
    closes = [row[3] for row in rows[-MIN_SWING_BARS:]]
    close_range = max(closes) - min(closes)
    # A genuinely flat close window has observed zero displacement. It is
    # distinct from absent prices and from a completely degenerate OHLC range.
    displacement = (closes[-1] - closes[0]) / close_range if close_range else Fraction(0)
    room = min(closes[-1] - recent_low, recent_high - closes[-1]) / width
    direction = Fraction(65, 100) * trend + Fraction(35, 100) * displacement
    return {
        **result,
        **counts,
        "availability": "ready",
        "direction_score": float(direction),
        "displacement": float(displacement),
        "symmetry": regularity,
        "room": float(max(Fraction(1, 5), min(Fraction(1), room))),
        "close_displacement_state": "observed" if close_range else "flat_close_window",
    }
