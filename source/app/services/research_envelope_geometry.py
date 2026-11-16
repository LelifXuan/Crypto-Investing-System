"""Exact fixed-envelope fits using confirmed anchors and source candles only."""

from fractions import Fraction

from app.schemas.research_envelope import EnvelopeLine, ExactRatio
from app.schemas.research_swing_lifecycle import digest


def geometry_identity(upper, lower):
    # A different reference origin must not disguise the same affine lines.
    return digest(
        [
            [
                line.role,
                ExactRatio.of(line.at(0)).model_dump(),
                ExactRatio.of(line.slope_per_bar.value() / line.duration_ms).model_dump(),
            ]
            for line in (upper, lower)
        ]
    )


def fit_line(anchors, role, origin, duration):
    points = [
        (Fraction(a.point.open_ms - origin, duration), Fraction(a.point.price)) for a in anchors
    ]
    count = len(points)
    sx, sy = sum(x for x, _ in points), sum(y for _, y in points)
    slope = (count * sum(x * y for x, y in points) - sx * sy) / (
        count * sum(x * x for x, _ in points) - sx * sx
    )
    return EnvelopeLine(
        role=role,
        origin_open_ms=origin,
        duration_ms=duration,
        price=ExactRatio.of((sy - slope * sx) / count),
        slope_per_bar=ExactRatio.of(slope),
    )


def classify(upper_drift, lower_drift, tolerance):
    """Names describe geometry only. No implied direction of the next breakout."""
    up, low, tol = upper_drift, lower_drift, tolerance
    if abs(up) <= tol and abs(low) <= tol:
        return "rectangle", "flat"
    if abs(up - low) <= tol and up > tol and low > tol:
        return "ascending_channel", "up"
    if abs(up - low) <= tol and up < -tol and low < -tol:
        return "descending_channel", "down"
    if low - up > tol:
        if abs(up) <= tol and low > tol:
            return "ascending_triangle", "up"
        if abs(low) <= tol and up < -tol:
            return "descending_triangle", "down"
        if up < -tol and low > tol:
            return "symmetric_triangle", "mixed"
        if up > tol and low > tol:
            return "rising_wedge", "up"
        if up < -tol and low < -tol:
            return "falling_wedge", "down"
    if up - low > tol:
        if up > tol and low < -tol:
            return "broadening_triangle", "mixed"
        if up > tol and low > tol:
            return "ascending_broadening_wedge", "up"
        if up < -tol and low < -tol:
            return "descending_broadening_wedge", "down"
    return None


def bounds(model, open_ms):
    return model.upper.at(open_ms), model.lower.at(open_ms), model.tolerance.value()


def usable(upper, lower, tol):
    return lower - tol > 0 and upper - lower > 2 * tol


def band_touch(bar, price, tolerance):
    return bar.high >= price - tolerance and bar.low <= price + tolerance


def fit_seed(anchors, bars, duration):
    """Return a candidate or a precise rejection, never tune to obtain a label.

    All six pivot touches, every close through delayed formation, and 90% of
    full wick ranges must fit. Lines and tolerance freeze on acceptance.
    """
    first, last = anchors[0].point.open_ms, anchors[-1].point.open_ms
    if (last - first) // duration + 1 < 12:
        return None, "short_span", None
    sides = {side: [a for a in anchors if a.point.kind == side] for side in ("high", "low")}
    upper = fit_line(sides["high"], "upper", first, duration)
    lower = fit_line(sides["low"], "lower", first, duration)
    tolerance = max(
        max(Fraction(a.point.atr) for a in anchors) / 2,
        Fraction(anchors[-1].point.price) / 1000,
    )
    if any(
        abs(Fraction(a.point.price) - line.at(a.point.open_ms)) > tolerance
        for side, line in (("high", upper), ("low", lower))
        for a in sides[side]
    ):
        return None, "touch_fit", None
    drift = (last - first) // duration
    family = classify(
        upper.slope_per_bar.value() * drift, lower.slope_per_bar.value() * drift, tolerance
    )
    if family is None:
        return None, "unclassified", None
    wick_inside = 0
    last_contact = first
    projection_span = last - first + duration
    for bar in bars:
        high, low = upper.at(bar.ts_open), lower.at(bar.ts_open)
        if not usable(high, low, tolerance):
            return None, "narrow_or_expired", bar.ts_open + duration
        if bar.ts_open - last_contact > projection_span:
            return None, "projection_horizon_exhausted", bar.ts_open + duration
        if not low - tolerance <= Fraction(bar.close) <= high + tolerance:
            return None, "prebroken", bar.ts_open + duration
        if band_touch(bar, high, tolerance) or band_touch(bar, low, tolerance):
            last_contact = bar.ts_open
        wick_inside += int(bar.high <= high + tolerance and bar.low >= low - tolerance)
    if 10 * wick_inside < 9 * len(bars):
        return None, "wick_coverage", None
    return (family[0], family[1], upper, lower, ExactRatio.of(tolerance), last_contact), None, None
