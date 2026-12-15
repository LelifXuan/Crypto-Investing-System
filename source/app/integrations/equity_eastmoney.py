"""Eastmoney's signed daily cash-equity flow breakdown, in provider units.

f52 is already the sum of f55 and f56. Never add it to the four size
buckets or substitute this classification for a consolidated tape.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, localcontext

import httpx

from app.services.network import http_client_factory
from app.services.network.market_tls import market_tls_verify

_URL = "https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get"
_ISSUERS = {
    "MU": "美光科技",
    "AMD": "超威半导体",
    "WDC": "西部数据",
    "NVDA": "英伟达",
    "ANT": "Anthropic",
}
_NUMBER = re.compile(r"-?[0-9]{1,18}(?:\.[0-9]{1,10})?")
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _parse(payload: dict, symbol: str, as_of: datetime) -> list[dict]:
    from app.services.trading_workspace.equity_calendar import NYSECalendar

    if symbol not in _ISSUERS or as_of.utcoffset() is None:
        raise ValueError("eastmoney_invalid_scope")
    if not isinstance(payload, dict) or type(payload.get("rc")) is not int or payload["rc"]:
        raise ValueError("eastmoney_source_error")
    data = payload.get("data")
    if (
        not isinstance(data, dict)
        or data.get("code") != symbol
        or data.get("market") != 105
        or data.get("name") != _ISSUERS[symbol]
    ):
        raise ValueError("eastmoney_identity_mismatch")
    history = data.get("klines")
    if not isinstance(history, list) or not 1 <= len(history) <= 120:
        raise ValueError("eastmoney_invalid_history")

    calendar = NYSECalendar()
    cutoff = as_of.astimezone(UTC)
    cutoff_ms = (cutoff - _EPOCH) // timedelta(milliseconds=1)
    result = {}
    for row in history:
        fields = row.split(",") if isinstance(row, str) else []
        if len(fields) != 13:
            raise ValueError("eastmoney_layout_changed")
        day = date.fromisoformat(fields[0])
        if day.isoformat() != fields[0] or day > cutoff.date():
            raise ValueError("eastmoney_invalid_date")
        if not calendar.covers(day):
            continue
        session = calendar.session_utc_window(day)
        if not session:
            raise ValueError("eastmoney_nontrading_day")
        # A partial current day can contain live numbers or placeholders.
        if session[1] > cutoff_ms:
            continue
        if not all(_NUMBER.fullmatch(value) for value in fields[1:]):
            raise ValueError("eastmoney_invalid_amount")
        main, small, medium, large, extra = amounts = [Decimal(v) for v in fields[1:6]]
        ratios = [Decimal(v) for v in fields[6:11]]
        close = Decimal(fields[11])
        with localcontext() as ctx:
            ctx.prec = 60
            # The size buckets carry their own signs. Net percentages may
            # round to zero. A reversed sign suggests a column mismatch.
            if (
                close <= 0
                or abs(main - large - extra) > Decimal("0.01")
                or any(
                    abs(ratio) > 100 or ratio * amount < 0
                    for amount, ratio in zip(amounts, ratios, strict=True)
                )
            ):
                raise ValueError("eastmoney_inconsistent_breakdown")
        if day in result:
            raise ValueError("eastmoney_duplicate_session")
        result[day] = dict(
            day=fields[0],
            main=main,
            extra_large=extra,
            large=large,
            medium=medium,
            small=small,
            close=close,
        )
    if not result or not any(
        r["large"] or r["extra_large"] or r["medium"] or r["small"] for r in result.values()
    ):
        raise ValueError("eastmoney_no_closed_flow")
    return [result[day] for day in sorted(result)]


async def fetch_eastmoney(symbol: str) -> list[dict]:
    """Fetch a single bounded daily history, with a proxy fallback on transport failure."""
    if symbol not in _ISSUERS:
        raise ValueError("unsupported_equity_symbol")
    url = (
        f"{_URL}?secid=105.{symbol}&fields1=f1,f2,f3,f7"
        "&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63&klt=101&lmt=120"
    )
    # Share the reader's five seconds. With a second route available, a
    # stalled direct connection must leave enough time for the fallback.
    fallback = http_client_factory.get_proxy_state().proxy_detected
    as_of = datetime.now(UTC)
    for route in ("eastmoney_direct", "eastmoney"):
        try:
            async with http_client_factory.client_for_source(
                route, timeout=5, verify=await market_tls_verify()
            ) as client:
                budget = 2 if fallback and route == "eastmoney_direct" else None
                async with asyncio.timeout(budget):
                    response = await client.get(url)
                response.raise_for_status()
                return _parse(response.json(parse_float=Decimal), symbol, as_of)
        except (httpx.TransportError, TimeoutError):
            if route != "eastmoney_direct" or not fallback:
                raise
    raise ValueError("eastmoney_unavailable")
