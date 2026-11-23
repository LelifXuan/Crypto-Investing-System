"""Price references independent of saved plans; never grant trading permission."""

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from app.services.trading_workspace.history_assembly import duration_ms_for_bar_interval


def price_reference(rows, *, interval, now):
    """Use only a contiguous, single-source closed tail with valid OHLC values.

    Range extremes are observations, not confirmed support/resistance or orders.
    A gap/bad row breaks the window instead of compressing missing market time.
    """
    duration = duration_ms_for_bar_interval(interval)
    tail = []
    previous = None
    source = None
    for row in rows:
        get = row.get if isinstance(row, dict) else lambda key, row=row: getattr(row, key, None)
        opened = get("ts_open_ms") or get("ts_open")
        if isinstance(opened, datetime):
            opened = int(
                (opened.replace(tzinfo=UTC) if opened.tzinfo is None else opened).timestamp() * 1000
            )
        if not isinstance(opened, int) or opened + duration > int(now.timestamp() * 1000):
            continue
        try:
            values = [Decimal(str(get(key))) for key in ("open", "high", "low", "close")]
            o, h, low, c = values
            valid = (
                all(v.is_finite() and v > 0 for v in values) and low <= min(o, c) <= max(o, c) <= h
            )
        except (InvalidOperation, ValueError):
            valid = False
        current_source = get("source")
        if not valid or not current_source:
            tail, previous, source = [], None, None
            continue
        if previous is not None and (opened - previous != duration or current_source != source):
            tail = []
        tail.append((opened, h, low, c))
        previous, source = opened, current_source
    if not tail:
        return {"levels": [], "reason": "no_valid_closed_tail"}
    window = tail[-20:]
    count = len(window)
    levels = [
        {"label": "前根高点", "price": str(tail[-1][1])},
        {"label": "前根低点", "price": str(tail[-1][2])},
    ]
    if count > 1:
        levels += [
            {"label": f"近{count}根区间上沿", "price": str(max(row[1] for row in window))},
            {"label": f"近{count}根区间下沿", "price": str(min(row[2] for row in window))},
        ]
    return {
        "levels": levels,
        "source": source,
        "bar_count": count,
        "last_bar_close": datetime.fromtimestamp((tail[-1][0] + duration) / 1000, UTC).isoformat(),
        "basis": "closed-range-reference-v1",
    }
