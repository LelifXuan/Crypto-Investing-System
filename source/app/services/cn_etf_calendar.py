"""Exchange-calendar gate for the ETF execution plan.

The exchange notice is authoritative for holidays.  Never infer an unknown
year from weekdays: an absent or incomplete calendar disables sell advice.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

CHINA_TIME = timezone(timedelta(hours=8))
CALENDAR_SOURCE = (
    "https://www.sse.com.cn/disclosure/announcement/general/c/c_20251222_10802507.shtml"
)

# SSE 2026 holiday notice (published 2025-12-22). Weekends are closed too.
# Do not extend this table to another year without an exchange notice.
_CLOSED_2026: tuple[tuple[date, date], ...] = (
    (date(2026, 1, 1), date(2026, 1, 3)),
    (date(2026, 2, 15), date(2026, 2, 23)),
    (date(2026, 4, 4), date(2026, 4, 6)),
    (date(2026, 5, 1), date(2026, 5, 5)),
    (date(2026, 6, 19), date(2026, 6, 21)),
    (date(2026, 9, 25), date(2026, 9, 27)),
    (date(2026, 10, 1), date(2026, 10, 7)),
)


def _is_trading_day(day: date) -> bool | None:
    if day.year != 2026:
        return None
    return day.weekday() < 5 and not any(start <= day <= end for start, end in _CLOSED_2026)


def _review_day(year: int, month: int, offset: int) -> date | None:
    next_month = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    day = next_month - timedelta(days=1)
    while True:
        status = _is_trading_day(day)
        if status is None:
            return None
        if status:
            break
        day -= timedelta(days=1)
    for _ in range(offset):
        while True:
            day += timedelta(days=1)
            status = _is_trading_day(day)
            if status is None:
                return None
            if status:
                break
    return day


def quarterly_review_status(now: datetime, offset: int) -> str:
    """Return ``review``, ``outside_review``, or ``calendar_unavailable``.

    The user's local trading date is China time; ``now`` must be aware. Only
    the exact last trading day of a quarter or its configured offset permits
    sell advice. Previously stored calendars are not extrapolated.
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    if not 0 <= offset <= 5:
        raise ValueError("rebalance_offset_out_of_range")
    today = now.astimezone(CHINA_TIME).date()
    if _is_trading_day(today) is None:
        return "calendar_unavailable"
    # A holiday can move a review across a month/year boundary. A 35-day
    # window safely covers the published closures plus five trading days.
    for year in (today.year - 1, today.year):
        for month in (3, 6, 9, 12):
            quarter_end = date(year, month, 31 if month in (3, 12) else 30)
            if not -7 <= (today - quarter_end).days <= 35:
                continue
            review = _review_day(year, month, offset)
            if review is None:
                return "calendar_unavailable"
            if today == review:
                return "review"
    return "outside_review"
