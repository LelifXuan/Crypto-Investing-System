"""CoinGlass public US stock funds view. Unrelated to the V4 crypto endpoints."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.integrations.equity_http import request_history
from app.schemas.equity_flow import DirectionalAmount, StockFlowDay
from app.services.network.http_client_factory import client_for_source
from app.services.network.market_tls import market_tls_verify

STOCKS = {
    "xmu-usdt": "MU",
    "xwdc-usdt": "WDC",
    "xamd-usdt": "AMD",
    "xnvda-usdt": "NVDA",
    "xant-usdt": "ANT",
}
BENCHMARKS = ("SPY", "QQQ", "SOXX")
PUBLIC_HISTORY = "https://fapi.coinglass.com/stocks/api/v2/orderclass/history/"


def _amount(row, name):
    value = row[name]
    if isinstance(value, bool) or not isinstance(value, (Decimal, int)):
        raise ValueError("inexact money flow")
    value = Decimal(value)
    if not value.is_finite() or value < 0 or value > Decimal("1e20"):
        raise ValueError("bad amount")
    return value


def _side(row, size):
    buy = _amount(row, size + "BuyAmount")
    sell = _amount(row, size + "SellAmount")
    return DirectionalAmount(buy=buy, sell=sell, net=buy - sell)


def flow_through(now: datetime):
    if now.utcoffset() is None:
        raise ValueError("timezone required")
    # Apply the same fixed UTC cutoff to raw feeds, imported caches and replay.
    return (now.astimezone(UTC) - timedelta(hours=21, minutes=30)).date()


def parse_flow(body: bytes, symbol: str, now: datetime) -> list[StockFlowDay]:
    from app.services.trading_workspace.equity_calendar import NYSE_US

    through = flow_through(now)
    obj = json.loads(body, parse_float=Decimal)
    if not isinstance(obj, dict) or str(obj.get("code")) != "0":
        raise ValueError("flow source unavailable")
    rows = obj.get("data")
    if not isinstance(rows, list) or not 0 < len(rows) <= 500:
        raise ValueError("no flow data")
    by_day = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("symbol") != symbol:
            raise ValueError("mismatched flow symbol")
        day = datetime.strptime(row["tradeDate"], "%Y-%m-%d").date()
        if day > through:
            continue
        if not NYSE_US.covers(day) or not NYSE_US.is_trading_day(day):
            raise ValueError("unverified US trading date")
        item = StockFlowDay(
            day=day,
            close=_amount(row, "closePrice"),
            turnover=_amount(row, "totalAmount"),
            unclassified=_amount(row, "unclassifiedAmount"),
            **{key: _side(row, key) for key in ("total", "large", "medium", "small")},
        )
        if by_day.setdefault(day, item) != item:
            raise ValueError("conflicting flow day")
    if not by_day:
        raise ValueError("no closed US session")
    return [by_day[k] for k in sorted(by_day)]


async def fetch_stock_flow(symbol: str) -> list[StockFlowDay]:
    if symbol not in STOCKS.values() and symbol not in BENCHMARKS:
        raise ValueError("unsupported equity")
    async with client_for_source(
        "coinglass", timeout=9, verify=await market_tls_verify()
    ) as client:
        response = await request_history(
            "coinglass", lambda: client.get(PUBLIC_HISTORY + symbol, params={"symbol": symbol})
        )
        return parse_flow(response.content, symbol, datetime.now(UTC))
