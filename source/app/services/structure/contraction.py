"""Nested, completed swing legs for a candidate volatility contraction."""

from decimal import Decimal

from app.services.closed_candles import candle_close_at


def _outer_swings(pivots, radius):
    # A shallow internal swing must not be substituted for the outer turn.
    kept = []
    for point in pivots:
        sign = 1 if point.kind == "high" else -1
        if any(
            q.kind == point.kind
            and 0 < abs(q.index - point.index) <= radius
            and sign * q.price > sign * point.price
            for q in pivots
        ):
            continue
        if kept and kept[-1].kind == point.kind:
            if sign * point.price > sign * kept[-1].price:
                kept[-1] = point
        else:
            kept.append(point)
    return kept


def _volume_state(rows, indices):
    means = []
    for start, end in zip(indices, indices[1:], strict=False):
        volumes = []
        for row in rows[start + 1 : end + 1]:
            value = getattr(row, "volume", None)
            if value is None:
                return "unavailable"
            amount = Decimal(str(value))
            if not amount.is_finite() or amount < 0:
                return "unavailable"
            volumes.append(amount)
        means.append(sum(volumes) / len(volumes))
    declines = sum(b < a for a, b in zip(means, means[1:], strict=False))
    if means[0] > 0 and means[-1] <= means[0] * Decimal(".8") and 2 * declines > len(means) - 1:
        return "contracting"
    return "not_contracting"


def contraction_windows(rows, pivots, timeframe):
    """Yield nested swings at several scales; every anchor is already confirmed."""
    # An OHLC bar carrying two turns supplies no reliable high/low ordering.
    # Only a fresh sequence strictly after such an ambiguous pivot is eligible.
    ambiguous = max(
        (b.index for a, b in zip(pivots, pivots[1:], strict=False) if b.index <= a.index),
        default=-1,
    )
    pivots = [p for p in pivots if p.index > ambiguous]
    seen = set()
    for radius in (0, 4, 8, 12):
        turns = _outer_swings(pivots, radius)
        for count in (7, 6, 5):
            if len(turns) < count:
                continue
            points = turns[-count:]
            identity = tuple(p.index for p in points)
            if identity in seen:
                continue
            seen.add(identity)
            start, end = identity[0], identity[-1]
            if end - start < 19 or len(rows) - 1 - end > 12:
                continue
            segment = rows[start:]
            if any(
                candle_close_at(a.ts_open, timeframe) != b.ts_open
                or any(
                    getattr(a, key, None) != getattr(b, key, None)
                    for key in ("source", "instrument_id", "timeframe")
                )
                for a, b in zip(segment, segment[1:], strict=False)
            ):
                continue
            highs = [p for p in points if p.kind == "high"]
            lows = [p for p in points if p.kind == "low"]
            if any(b.price >= a.price for a, b in zip(highs, highs[1:], strict=False)) or any(
                b.price <= a.price for a, b in zip(lows, lows[1:], strict=False)
            ):
                continue
            extremes = [getattr(rows[p.index], p.kind) for p in points]
            prices = [Decimal(str(v)) for v in extremes]
            ranges = [
                abs(a - b) / max(a, b) * 100 for a, b in zip(prices, prices[1:], strict=False)
            ]
            if any(b >= a for a, b in zip(ranges, ranges[1:], strict=False)) or ranges[-1] > ranges[
                0
            ] * Decimal(".75"):
                continue
            anchors = [
                {
                    "index": p.index,
                    "time": rows[p.index].ts_open.isoformat(),
                    "price": format(price, "f"),
                    "kind": p.kind,
                }
                for p, price in zip(points, prices, strict=True)
            ]
            yield (
                highs,
                lows,
                {
                    "leg_ranges_pct": [format(v, ".4f") for v in ranges],
                    "volume_state": _volume_state(rows, identity),
                    "anchors": anchors,
                },
            )
