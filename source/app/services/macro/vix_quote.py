"""Current XQQQ risk reference; source timestamps never enter historical signals."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx

from app.cache.shared_query_cache import shared_query_cache
from app.core.config import settings
from app.schemas.market import VixQuoteRead
from app.services.network.http_client_factory import client_for_source

MAX_AGE = timedelta(hours=12)
QUOTE_URL = "https://query1.finance.yahoo.com/v8/finance/chart/%5EVIX"


def parse_quote(meta: dict, now: datetime) -> VixQuoteRead:
    if meta.get("symbol") != "^VIX" or meta.get("instrumentType") != "INDEX":
        raise ValueError("unexpected index")
    stamp = meta.get("regularMarketTime")
    price = meta.get("regularMarketPrice")
    if type(stamp) is not int or not isinstance(price, (Decimal, int)) or isinstance(price, bool):
        raise ValueError("missing source observation")
    observed = datetime.fromtimestamp(stamp, UTC)
    value = Decimal(price)
    if not value.is_finite() or value <= 0 or observed > now:
        raise ValueError("invalid source observation")
    return VixQuoteRead(
        state="fresh" if now <= observed + MAX_AGE else "expired",
        value=value,
        observed_at=observed,
        valid_until=observed + MAX_AGE,
    )


async def _fetch() -> VixQuoteRead:
    try:
        async with client_for_source(
            "yahoo", timeout=6, headers={"User-Agent": "Mozilla/5.0"}
        ) as c:
            response = await c.get(QUOTE_URL, params={"interval": "5m", "range": "1d"})
            response.raise_for_status()
            meta = response.json(parse_float=Decimal)["chart"]["result"][0]["meta"]
            return parse_quote(meta, datetime.now(UTC))
    except (
        httpx.HTTPError,
        LookupError,
        ValueError,
        TypeError,
        OverflowError,
        OSError,
        AttributeError,
    ):
        return VixQuoteRead(state="unavailable")


async def read_vix_quote() -> VixQuoteRead:
    if not settings.research_external_reads_enabled:
        return VixQuoteRead(state="unavailable")
    quote = await shared_query_cache.get_or_set("market:vix:yahoo-index", 120, _fetch)
    # A cached quote may cross its deadline before the network cache expires.
    if quote.valid_until and datetime.now(UTC) > quote.valid_until:
        return quote.model_copy(update={"state": "expired"})
    return quote
