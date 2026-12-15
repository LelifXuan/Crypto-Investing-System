"""Descriptive cross-checks for US shares. Never update a trading signal or a token chart."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext

from app.integrations.equity_flow import BENCHMARKS, STOCKS
from app.schemas.equity_flow import (
    EquityFlowFrame,
    EquityFlowRead,
    FlowWindow,
    MarketFlowRead,
    MarketFlowRow,
)
from app.services.equity_flow_reader import READERS, read_series
from app.services.equity_relative_flow import compare_flows, market_days


def _calendar_days(start, end):
    from app.services.trading_workspace.equity_calendar import NYSE_US

    if end < start or (end - start).days > 730:
        return None
    result = set()
    day = start
    while day <= end:
        if not NYSE_US.covers(day):
            return None
        if NYSE_US.is_trading_day(day):
            result.add(day)
        day += timedelta(days=1)
    return result


def _change(previous, latest):
    # No holiday interpolation and no treating a multi-session gap as a day.
    if previous is None or _calendar_days(previous.day, latest.day) != {previous.day, latest.day}:
        return None
    return (latest.close - previous.close) * 100 / previous.close


def annotate(flows, prices):
    by_date = {bar.day: (bar, prices[i - 1] if i else None) for i, bar in enumerate(prices)}
    result = []
    for row in flows:
        bar, prior = by_date.get(row.day, (None, None))
        mismatch = bar is not None and abs(bar.close - row.close) > Decimal("0.01")
        # A conservative coverage diagnostic only. Independent feeds may
        # exclude different venues, late prints or trades without a direction.
        narrow = bar is not None and row.turnover * 2 < bar.low * bar.volume
        result.append(
            row.model_copy(
                update={
                    "change_pct": _change(prior, bar) if bar and not mismatch else None,
                    "coverage_warning": narrow,
                    "price_mismatch": mismatch,
                }
            )
        )
    return result


def summarize(window):
    dates = _calendar_days(window[0].day, window[-1].day)
    comparable = [
        r
        for r in window
        if r.change_pct is not None and not r.coverage_warning and not r.price_mismatch
    ]
    return FlowWindow(
        count=len(window),
        start=window[0].day,
        end=window[-1].day,
        negative=sum(r.total.net < 0 for r in window),
        net=sum(r.total.net for r in window),
        **{key: sum(getattr(r, key).net for r in window) for key in ("large", "medium", "small")},
        flagged=sum(r.coverage_warning or r.price_mismatch for r in window),
        missing_sessions=len(dates - {r.day for r in window}) if dates is not None else None,
        comparable=len(comparable),
        up_out=sum(r.change_pct > 0 and r.total.net < 0 for r in comparable),
        down_in=sum(r.change_pct < 0 and r.total.net > 0 for r in comparable),
    )


async def equity_flows(instrument_id: str, force: bool = False, *, as_of: datetime | None = None):
    if as_of is not None:
        if force or as_of.utcoffset() is None or as_of > datetime.now(UTC):
            raise ValueError("invalid equity replay cutoff")
        as_of = as_of.astimezone(UTC)
    symbol = STOCKS.get(instrument_id)
    if not symbol:
        return EquityFlowRead(instrument_id=instrument_id, symbol="", status="unsupported")
    if as_of is not None:
        results = await asyncio.gather(*(read_series(k, symbol, as_of=as_of) for k in READERS))
    else:
        results = await asyncio.gather(*(read_series(k, symbol, force) for k in READERS))
    return _stock_snapshot(instrument_id, symbol, results, as_of=as_of)


def _stock_snapshot(instrument_id, symbol, results, *, as_of=None) -> EquityFlowRead:
    sources = [pair[0] for pair in results]
    inputs = {meta.source: rows for meta, rows in results}
    status = (
        "ready"
        if len(sources) == len(READERS) and all(s.status == "ready" for s in sources)
        else ("partial" if any(s.count for s in sources) else "unavailable")
    )
    with localcontext() as ctx:
        ctx.prec = 40
        flows = annotate(inputs.pop("coinglass", []), inputs.get("prices", []))
        sizes = sorted({min(n, len(flows)) for n in (5, 10, 20, 60) if flows})
        return EquityFlowRead(
            instrument_id=instrument_id,
            symbol=symbol,
            as_of=as_of,
            status=status,
            sources=sources,
            flows=flows,
            windows=[summarize(flows[-n:]) for n in sizes],
            **inputs,
        )


async def stream_equity_flows(
    instrument_id: str, force: bool = False
) -> AsyncIterator[EquityFlowFrame]:
    """Read each provider once. Every frame is self-contained and in catalog order."""
    symbol = STOCKS.get(instrument_id)
    if not symbol:
        yield EquityFlowFrame(
            complete=True,
            snapshot=EquityFlowRead(instrument_id=instrument_id, symbol="", status="unsupported"),
        )
        return

    tasks = [asyncio.create_task(read_series(k, symbol, force)) for k in READERS]
    pending = set(tasks)
    try:
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            # Failed providers add no new chart data. Their diagnostics still
            # accompany the next useful update, or the mandatory final frame.
            if pending and all(task.result()[0].status != "ready" for task in done):
                continue
            results = [task.result() for task in tasks if task not in pending]
            # Daily prices only annotate another chart. Do not present a
            # price-only receipt as an empty panel while other reads are running.
            if pending and not any(
                meta.status == "ready" and meta.source != "prices" and rows
                for meta, rows in results
            ):
                continue
            yield EquityFlowFrame(
                complete=not pending,
                snapshot=_stock_snapshot(instrument_id, symbol, results),
            )
    finally:
        # A disconnected reader releases its waiters. The bounded, shared
        # provider refresh remains shielded inside read_series.
        for task in pending:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def market_flows(*, instrument_id: str | None = None, as_of: datetime | None = None):
    if instrument_id is not None and instrument_id not in STOCKS:
        raise ValueError("invalid comparison instrument")
    if as_of is not None:
        if as_of.utcoffset() is None or as_of > datetime.now(UTC):
            raise ValueError("invalid market replay cutoff")
        as_of = as_of.astimezone(UTC)
    # ETF trades do not represent fund creations or redemptions. Each
    # comparator must have an observation for the same date. Never carry
    # yesterday's flow into a newer peer's column or sum overlapping funds.
    slots = asyncio.Semaphore(3)

    async def series(symbol):
        async with slots:
            if as_of is not None:
                return symbol, await read_series("coinglass", symbol, as_of=as_of)
            return symbol, await read_series("coinglass", symbol)

    groups = await asyncio.gather(*(series(s) for s in (*STOCKS.values(), *BENCHMARKS)))
    # read_series keeps last-known-good rows for diagnostics even on failure.
    # Only published inputs may set the calendar or participate in statistics.
    histories = {
        symbol: rows if state.status == "ready" else [] for symbol, (state, rows) in groups
    }
    day = max((rows[-1].day for rows in histories.values() if rows), default=None)
    output = []
    for symbol, (state, _) in groups:
        rows = histories[symbol]
        data = MarketFlowRow(
            symbol=symbol, kind="etf" if symbol in BENCHMARKS else "equity", source=state
        )
        if rows and rows[-1].day == day:
            latest = rows[-1]
            data.day = day
            data.net = latest.total.net
            data.large = latest.large.net
            window = rows[-20:]
            with localcontext() as ctx:
                ctx.prec = 44
                data.net_pct = 100 * latest.total.net / latest.turnover if latest.turnover else None
                data.change_pct = _change(rows[-2] if len(rows) > 1 else None, latest)
                period = summarize(window)
                # Weight by turnover, so a thin session does not count as much
                # as a full session. Preserve the provider's unclassified amount.
                total = sum(b.turnover for b in window)
                data.window_net_pct = 100 * period.net / total if total else None
            data.negative = period.negative
            data.count = period.count
            data.window_net = period.net
            data.window_start = period.start
            data.missing_sessions = period.missing_sessions
            data.large_negative = sum(b.large.net < 0 for b in window)
        output.append(data)
    # All three views share one set of publications, including replay cutoffs.
    comparisons = []
    if day and instrument_id:
        comparisons = compare_flows(day, histories[STOCKS[instrument_id]], histories)
    return MarketFlowRead(
        days=market_days(day, histories) if day else [],
        day=day,
        rows=output,
        instrument_id=instrument_id,
        as_of=as_of,
        comparisons=comparisons,
    )
