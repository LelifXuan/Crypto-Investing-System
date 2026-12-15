"""Pair the stock with each ETF on exactly the same scheduled US trading days."""

from datetime import date, timedelta
from decimal import Decimal, localcontext

from app.integrations.equity_flow import BENCHMARKS, STOCKS
from app.schemas.equity_flow import (
    MarketFlowDay,
    RelativeFlowDay,
    RelativeFlowRead,
    RelativeFlowWindow,
    StockFlowDay,
)


def _sessions(day: date) -> list[date]:
    from app.services.trading_workspace.equity_calendar import NYSE_US

    if not NYSE_US.covers(day) or not NYSE_US.is_trading_day(day):
        return []
    days = []
    while len(days) < 20 and NYSE_US.covers(day):
        if NYSE_US.is_trading_day(day):
            days.append(day)
        day -= timedelta(days=1)
    return days[::-1]


def _share(rows: list[StockFlowDay]) -> Decimal | None:
    # Turnover is strictly positive. Include the provider's unclassified turnover.
    if not rows:
        return None
    return 100 * sum(r.total.net for r in rows) / sum(r.turnover for r in rows)


def market_days(day: date, histories: dict[str, list[StockFlowDay]]) -> list[MarketFlowDay]:
    """Count observed stocks only. ETF trades overlap stock exposures."""
    sessions = _sessions(day)
    by_day = {d: {} for d in sessions}
    stocks = tuple(STOCKS.values())
    with localcontext() as ctx:
        # Match the latest percentages on the summary board.
        ctx.prec = 44
        for symbol in (*stocks, *BENCHMARKS):
            for row in histories.get(symbol, []):
                if row.day in by_day:
                    by_day[row.day][symbol] = _share([row])
        result = []
        for d, values in by_day.items():
            observations = [values[s] for s in stocks if s in values]
            result.append(
                MarketFlowDay(
                    day=d,
                    net_pct={s: values.get(s) for s in (*stocks, *BENCHMARKS)},
                    stocks_available=len(observations),
                    stocks_negative=sum(v < 0 for v in observations) if observations else None,
                )
            )
        return result


def _day(day, stock, benchmark):
    a = _share([stock]) if stock else None
    b = _share([benchmark]) if benchmark else None
    return RelativeFlowDay(
        day=day,
        stock_pct=a,
        benchmark_pct=b,
        spread_pp=a - b if a is not None and b is not None else None,
    )


def _window(days, stocks, etfs):
    # Fix the scheduled window BEFORE pairing. Do not pull in an older day
    # to compensate for a holiday, missing record or shorter listing history.
    common = [d for d in days if d in stocks and d in etfs]
    a = _share([stocks[d] for d in common])
    b = _share([etfs[d] for d in common])
    pairs = [(stocks[d], etfs[d]) for d in common]
    return RelativeFlowWindow(
        sessions=len(days),
        start=days[0],
        count=len(common),
        stock_pct=a,
        benchmark_pct=b,
        spread_pp=a - b if common else None,
        # Cross-multiplication avoids classifying equal shares by rounded display values.
        weaker_days=sum(x.total.net * y.turnover < y.total.net * x.turnover for x, y in pairs),
        stock_only_outflow=sum(x.total.net < 0 <= y.total.net for x, y in pairs),
        both_outflow=sum(x.total.net < 0 and y.total.net < 0 for x, y in pairs),
    )


def compare_flows(
    day: date, stock: list[StockFlowDay], histories: dict[str, list[StockFlowDay]]
) -> list[RelativeFlowRead]:
    days = _sessions(day)
    stocks = {x.day: x for x in stock}
    output = []
    with localcontext() as ctx:
        # Exact products of two amounts of up to 38 digits.
        ctx.prec = 80
        for symbol in BENCHMARKS:
            etfs = {x.day: x for x in histories[symbol]}
            if day not in stocks or day not in etfs:
                output.append(RelativeFlowRead(benchmark=symbol, status="not_current"))
                continue
            if len(days) < 5:
                output.append(RelativeFlowRead(benchmark=symbol, status="calendar_unavailable"))
                continue
            records = [_day(d, stocks.get(d), etfs.get(d)) for d in days]
            windows = [
                _window(days[-size:], stocks, etfs) for size in (5, 10, 20) if size <= len(days)
            ]
            complete = len(days) == 20 and windows[-1].count == 20
            output.append(
                RelativeFlowRead(
                    benchmark=symbol,
                    status="ready" if complete else "incomplete",
                    days=records,
                    windows=windows,
                )
            )
    return output
