"""Public FINRA Equity data. Each query retrieves one complete symbol window.

Daily Reg SHO covers publicly disseminated, regular-hours off-exchange sales
reported to the TRFs / ADF. Short interest is a separate, twice-monthly
position report, indexed by settlement date, not when it became public.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation, localcontext

import httpx

from app.integrations.equity_http import request_history
from app.services.network import http_client_factory
from app.services.network.market_tls import market_tls_verify

_BASE = "https://api.finra.org/data/group/otcMarket/name/"
_VOLUME = "regShoDaily"
_INTEREST = "consolidatedShortInterest"
_SYMBOL = "securitiesInformationProcessorSymbolIdentifier"
_ISSUERS = {
    "MU": "MICRON TECHNOLOGY",
    "WDC": "WESTERN DIGITAL",
    "AMD": "ADVANCED MICRO DEVICES",
    "NVDA": "NVIDIA",
    "ANT": "ANTHROPIC",
}
_FACILITIES = {"B", "Q", "N", "D"}
_LIMIT = 500


def _day(row: dict, key: str, start: date, end: date) -> str:
    day = row.get(key)
    if not isinstance(day, str) or not start.isoformat() <= day <= end.isoformat():
        raise ValueError("finra_date_scope")
    parsed = date.fromisoformat(day)
    if day != parsed.isoformat() or parsed.weekday() >= 5:
        raise ValueError("finra_invalid_date")
    return day


def _quantity(value: object) -> Decimal:
    if type(value) not in (str, int, Decimal):
        raise ValueError("finra_invalid_quantity")
    try:
        amount = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("finra_invalid_quantity") from exc
    if (
        not amount.is_finite()
        or amount < 0
        or amount.adjusted() > 18
        or amount.as_tuple().exponent < -12
    ):
        raise ValueError("finra_invalid_quantity")
    return amount


def _whole(value: object) -> int:
    number = _quantity(value)
    if number != number.to_integral_value():
        raise ValueError("finra_nonintegral_position")
    return int(number)


def _volumes(rows, symbol, start, end):
    totals = {}
    seen = set()
    with localcontext() as ctx:
        ctx.prec = 40
        for row in rows:
            day = _day(row, "tradeReportDate", start, end)
            market = row.get("marketCode")
            if (
                row.get(_SYMBOL) != symbol
                or not isinstance(market, str)
                or market not in _FACILITIES
            ):
                raise ValueError("finra_market_scope")
            if (day, market) in seen:
                raise ValueError("finra_duplicate_facility")
            seen.add((day, market))
            short = _quantity(row.get("shortParQuantity"))
            total = _quantity(row.get("totalParQuantity"))
            exempt = _quantity(row.get("shortExemptParQuantity"))
            if not exempt <= short <= total:
                raise ValueError("finra_inconsistent_volume")
            # FINRA shortParQuantity already includes exempt sales. Fractional
            # shares are reported and must survive addition across facilities.
            item = totals.setdefault(
                day, {"day": day, "short": Decimal(0), "total": Decimal(0), "exempt": Decimal(0)}
            )
            item["short"] += short
            item["total"] += total
            item["exempt"] += exempt
    return [totals[d] for d in sorted(totals)[-40:]]


def _positions(rows, symbol, start, end):
    positions = {}
    for row in rows:
        day = _day(row, "settlementDate", start, end)
        issue = row.get("issueName")
        if (
            row.get("symbolCode") != symbol
            or not isinstance(issue, str)
            or not issue.upper().startswith(_ISSUERS[symbol])
        ):
            raise ValueError("finra_issuer_scope")
        if day in positions:
            raise ValueError("finra_duplicate_settlement")
        daily = row.get("averageDailyVolumeQuantity")
        cover = row.get("daysToCoverQuantity")
        # The API uses zero as the default for missing average volume / cover.
        daily = _whole(daily) if daily is not None else None
        cover = _quantity(cover) if cover is not None else None
        positions[day] = {
            "day": day,
            "short": _whole(row.get("currentShortPositionQuantity")),
            "average_daily": daily or None,
            "days_to_cover": format(cover, "f") if cover else None,
        }
    return [positions[d] for d in sorted(positions)[-24:]]


async def _read(symbol: str, dataset: str) -> list[dict]:
    if symbol not in _ISSUERS:
        raise ValueError("finra_symbol_unsupported")
    daily = dataset == _VOLUME
    # FINRA's daily files are due 18:00 Eastern. 23:00 UTC is conservative
    # during daylight saving time and avoids partially published trade dates.
    end = (datetime.now(UTC) - timedelta(hours=23 if daily else 0)).date()
    start = end - timedelta(days=65 if daily else 400)
    query = {
        "limit": _LIMIT,
        "compareFilters": [
            {
                "fieldName": _SYMBOL if daily else "symbolCode",
                "compareType": "EQUAL",
                "fieldValue": symbol,
            }
        ],
        "dateRangeFilters": [
            {
                "fieldName": "tradeReportDate" if daily else "settlementDate",
                "startDate": start.isoformat(),
                "endDate": end.isoformat(),
            }
        ],
    }
    try:
        async with http_client_factory.client_for_source(
            "finra",
            timeout=8,
            headers={"Accept": "application/json"},
            verify=await market_tls_verify(),
        ) as client:
            response = await request_history(
                "finra", lambda: client.post(_BASE + dataset, json=query)
            )
    except httpx.HTTPError as exc:
        raise ValueError("finra_request_failed") from exc
    rows = json.loads(response.content, parse_float=Decimal)
    # At most four facilities each day or two settlements each month. The
    # request limit must exceed the entire window; never publish a partial page.
    if (
        not isinstance(rows, list)
        or len(rows) >= _LIMIT
        or not all(isinstance(row, dict) for row in rows)
    ):
        raise ValueError("finra_invalid_response")
    if not rows:
        raise ValueError("finra_no_observations")
    return (_volumes if daily else _positions)(rows, symbol, start, end)


async def fetch_short_volume(symbol: str) -> list[dict]:
    """Return up to 40 trading dates in ascending order, volumes in shares."""
    return await _read(symbol, _VOLUME)


async def fetch_short_interest(symbol: str) -> list[dict]:
    """Return up to 24 reported settlements, without forward filling missing dates."""
    return await _read(symbol, _INTEREST)
