"""Compare movements within each venue. Never subtract a USD price from a USDT price."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, time, timedelta
from decimal import localcontext
from zoneinfo import ZoneInfo

from app.integrations.equity_flow import STOCKS
from app.schemas.equity_flow import EquityPriceDay, SessionGap, SessionGapFrame, SessionGapRead
from app.services.closed_candles import select_closed_window, utc
from app.services.equity_flow_reader import read_series
from app.services.trading_workspace.equity_calendar import EXCHANGE_TIMEZONE, NYSE_US

HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
# Fast local joins need only one frame. Never hold verified token rows for a slow price feed.
_PREVIEW_SECONDS = 0.15


def _change(first, last):
    if first is None or last is None:
        return None
    return (last - first) * 100 / first


def _sessions(start, end):
    # Never skip an unknown calendar day to manufacture an adjacent session.
    start = max(start, NYSE_US.coverage_window[0])
    while start <= end and NYSE_US.covers(start):
        session = NYSE_US.session(start)
        if session.is_trading_day:
            yield session
        start += DAY


def _stamp(ms):
    return datetime.fromtimestamp(ms // 1000, UTC)


def _gap(current, following, last, closes, prices, as_of):
    anchor = _stamp(current.close_ms)
    opening = _stamp(following.open_ms)
    # The 09:00–10:00 ET hourly bar includes the core open at 09:30.
    # Exclude it even when viewing a completed historical interval.
    end = min(last, opening.replace(minute=0))
    count = (end - anchor) // HOUR
    token_start = closes[anchor]
    token_end = closes[end] if count else None
    hourly = [closes[anchor + n * HOUR] for n in range(1, count + 1)]

    # Use local midnights explicitly. DST weekends can span 47 or 49 hours.
    saturday = current.day + timedelta(days=5 - current.day.weekday())
    weekend = saturday < following.day
    start = stop = weekend_pct = None
    if weekend:
        zone = ZoneInfo(EXCHANGE_TIMEZONE)
        start = datetime.combine(saturday, time.min, zone).astimezone(UTC)
        stop = datetime.combine(saturday + 2 * DAY, time.min, zone).astimezone(UTC)
        if anchor <= start and stop <= end:
            weekend_pct = _change(closes[start], closes[stop])

    stock = prices.get(current.day)
    # The independent feed is daily. Never use an opening print until its
    # complete daily record could have been published.
    next_stock = prices.get(following.day) if _stamp(following.close_ms) <= as_of else None
    close = stock.close if stock else None
    opened = next_stock.open if next_stock else None
    return SessionGap(
        day=current.day,
        next_day=following.day,
        close_at=anchor,
        next_open_at=opening,
        through=end,
        weekend=weekend,
        early_close=current.is_early_close,
        token_start=token_start,
        token_end=token_end,
        token_pct=_change(token_start, token_end),
        weekend_pct=weekend_pct,
        weekend_start_at=start,
        weekend_end_at=stop,
        traded_hours=sum(value is not None for value in hourly),
        hourly_pct=[_change(token_start, value) for value in hourly],
        stock_close=close,
        stock_open=opened,
        stock_gap_pct=_change(close, opened),
    )


def session_gaps(instrument_id, candles, prices: list[EquityPriceDay], as_of):
    """Use the verified continuous tail only. Zero-volume candles carry no new trade."""
    window = select_closed_window(candles, "1h", as_of=as_of)
    if not window.candles or any(
        c.instrument_id != instrument_id
        or c.timeframe != "1h"
        or c.source != "okx:history-candles"
        or c.ts_open.minute
        or c.ts_open.second
        or c.ts_open.microsecond
        for c in window.candles
    ):
        return []
    closes = {c.ts_open + HOUR: c.close if c.volume > 0 else None for c in window.candles}
    first, last = min(closes), max(closes)
    if as_of - last >= HOUR or not NYSE_US.covers(last.date()):
        return []
    stock = {p.day: p for p in prices}
    sessions = list(_sessions(first.date(), last.date() + 10 * DAY))
    with localcontext() as ctx:
        ctx.prec = 48
        return [
            _gap(a, b, last, closes, stock, as_of)
            for a, b in zip(sessions, sessions[1:], strict=False)
            if first <= _stamp(a.close_ms) <= last
        ][-20:]


def needs_hourly_close(bundle, result: SessionGapRead) -> bool:
    """Check the comparison's strict boundary again after the price join."""
    return (
        bundle.instrument_id == result.instrument_id
        and bundle.timeframe == "1h"
        and bundle.view_window == "default"
        and bundle.cache_state in {"fresh", "ready"}
        and bundle.freshness_state == "fresh"
        and bool(bundle.candles)
        and utc(bundle.candles[-1].ts_open) + 2 * HOUR <= result.as_of
    )


def _initial_read(instrument_id, bundle):
    symbol = STOCKS[instrument_id]
    now = datetime.now(UTC)
    output = SessionGapRead(
        instrument_id=instrument_id, symbol=symbol, as_of=now, status="unavailable"
    )
    if (
        bundle.instrument_id != instrument_id
        or bundle.timeframe != "1h"
        or bundle.view_window != "default"
    ):
        return output
    if bundle.cache_state not in {"ready", "fresh"} or bundle.freshness_state != "fresh":
        if bundle.refresh_task_key:
            output.status = "warming"
            output.refresh_task_key = bundle.refresh_task_key
        return output

    if needs_hourly_close(bundle, output):
        return output
    return None


def _snapshot(instrument_id, bundle, prices, as_of):
    rows = session_gaps(instrument_id, bundle.candles, prices, as_of)
    return SessionGapRead(
        instrument_id=instrument_id,
        symbol=STOCKS[instrument_id],
        as_of=as_of,
        status="ready" if rows else "unavailable",
        prices_through=prices[-1].day if prices and rows else None,
        token_through=as_of.replace(minute=0, second=0, microsecond=0) if rows else None,
        rows=rows,
    )


async def _join_prices(instrument_id, bundle):
    receipt, prices = await read_series("prices", STOCKS[instrument_id])
    as_of = datetime.now(UTC)
    if (
        receipt.source == "prices"
        and receipt.status == "ready"
        and prices
        and receipt.count == len(prices)
        and receipt.through == prices[-1].day
        and receipt.fetched_at is not None
        and utc(receipt.fetched_at) <= as_of
    ):
        # Only completed regular sessions can provide an original stock price.
        prices = [
            p
            for p in prices
            if NYSE_US.covers(p.day)
            and (session := NYSE_US.session(p.day)).is_trading_day
            and _stamp(session.close_ms) <= utc(receipt.fetched_at)
        ]
    else:
        prices = []
    return _snapshot(instrument_id, bundle, prices, as_of)


async def read_session_gaps(instrument_id, bundle):
    initial = _initial_read(instrument_id, bundle)
    if initial is not None:
        return initial
    return await _join_prices(instrument_id, bundle)


async def stream_session_gaps(instrument_id, bundle) -> AsyncIterator[SessionGapFrame]:
    """A single checked bundle and one shared price read. Recheck the hour at each emission."""
    initial = _initial_read(instrument_id, bundle)
    if initial is not None:
        yield SessionGapFrame(complete=True, snapshot=initial)
        return
    task = asyncio.create_task(_join_prices(instrument_id, bundle))
    try:
        done, _ = await asyncio.wait({task}, timeout=_PREVIEW_SECONDS)
        if not done:
            preview = _snapshot(instrument_id, bundle, [], datetime.now(UTC))
            if preview.rows:
                yield SessionGapFrame(complete=False, snapshot=preview)
        final = await task
        # The consumer may have paused on a preview across the next hour.
        now = datetime.now(UTC)
        if final.token_through and final.token_through + HOUR <= now:
            final = _snapshot(instrument_id, bundle, [], now)
        yield SessionGapFrame(complete=True, snapshot=final)
    finally:
        # Cancel only this waiter. read_series shields the bounded refresh
        # shared with the main cash-equity panel.
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
