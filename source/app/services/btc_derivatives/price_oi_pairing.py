"""Pair a public OI point with the preceding closed mark candle at the same hour.

Only endpoint prices and base-asset OI quantities of one contract enter a 24h
comparison. USD notional OI, cross-provider prices, forming closes and an arbitrary
first/last point from a long chart history cannot fill this input.
"""

from datetime import datetime, timedelta, timezone

from app.schemas.btc_price_oi import PerpPriceOiWindow

HOUR_MS = 3_600_000
DAY_MS = 24 * HOUR_MS
SOURCES = {
    "bybit": (
        "https://api.bybit.com/v5/market/open-interest",
        "https://api.bybit.com/v5/market/mark-price-kline",
    ),
    "binance_futures": (
        "https://fapi.binance.com/futures/data/openInterestHist",
        "https://fapi.binance.com/fapi/v1/markPriceKlines",
    ),
}


def hour(value):
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError("price_oi_timestamp_invalid")
    parsed = int(value)
    if str(parsed) != str(value) or parsed <= 0 or parsed % HOUR_MS:
        raise ValueError("price_oi_timestamp_invalid")
    return parsed


def unique_points(rows, key):
    points = {}
    for row in rows:
        stamp = hour(key(row))
        if stamp in points and row != points[stamp]:
            raise ValueError("price_oi_conflicting_observations")
        points[stamp] = row
    return points


def public_price_oi_window(provider, oi_payload, marks_payload, *, as_of):
    """Return a recent exact pair, or None without inventing either endpoint."""
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("price_oi_aware_clock_required")
    as_of = as_of.astimezone(timezone.utc)
    if provider not in SOURCES or not oi_payload or not marks_payload:
        return None
    try:
        if provider == "bybit":
            for payload in (oi_payload, marks_payload):
                result = payload.get("result", {})
                if (
                    type(payload.get("retCode")) is not int
                    or payload.get("retCode") != 0
                    or result.get("symbol") != "BTCUSDT"
                    or result.get("category") != "linear"
                ):
                    return None
            raw_oi = oi_payload["result"]["list"]
            raw_marks = marks_payload["result"]["list"]
        else:
            raw_oi, raw_marks = oi_payload, marks_payload
            if not isinstance(raw_oi, list) or any(
                row.get("symbol") != "BTCUSDT" for row in raw_oi
            ):
                return None
        if not isinstance(raw_oi, list) or not isinstance(raw_marks, list):
            return None
        oi = unique_points(raw_oi, lambda row: row["timestamp"])
        marks = unique_points(raw_marks, lambda row: row[0])
        now_ms = int(as_of.timestamp() * 1000)
        for end in sorted(oi, reverse=True):
            start = end - DAY_MS
            # A mark candle labelled t-1h closes at OI's time t; its current,
            # still-forming successor is never used for this comparison.
            if not 0 <= now_ms - end <= 2 * HOUR_MS or start not in oi:
                continue
            if start - HOUR_MS not in marks or end - HOUR_MS not in marks:
                continue
            first, last = oi[start], oi[end]
            field = (
                "sumOpenInterest"
                if provider == "binance_futures"
                else (
                    "singleOpenInterest"
                    if all(row.get("singleOpenInterest") is not None for row in (first, last))
                    else "openInterest"
                )
            )
            if provider == "binance_futures" and any(
                len(row) < 7 or int(row[6]) != stamp + HOUR_MS - 1
                for stamp, row in (
                    (start - HOUR_MS, marks[start - HOUR_MS]),
                    (end - HOUR_MS, marks[end - HOUR_MS]),
                )
            ):
                continue
            return PerpPriceOiWindow(
                provider=provider,
                oi_field=field,
                start_at=datetime.fromtimestamp(start // 1000, timezone.utc),
                end_at=datetime.fromtimestamp(end // 1000, timezone.utc),
                price_start=marks[start - HOUR_MS][4],
                price_end=marks[end - HOUR_MS][4],
                oi_start=first[field],
                oi_end=last[field],
                source_urls=SOURCES[provider],
            )
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        return None
    return None


def select_price_oi_window(windows, *, as_of):
    if as_of is None:
        return None
    candidates = [
        window
        for window in windows
        if timedelta(0)
        <= as_of - window.end_at
        <= (timedelta(hours=2) if window.availability == "ready" else timedelta(days=1))
    ]
    # Never add quantities or average signs across exchanges. A fallback is a
    # visibly named contract, not an implied all-market aggregate.
    return max(
        candidates,
        key=lambda w: (w.availability == "ready", w.end_at, w.provider == "bybit"),
        default=None,
    )
