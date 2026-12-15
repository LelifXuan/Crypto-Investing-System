"""Published Nasdaq stock OHLCV for the independent equity flow view.

Read the historical table's close (USD), not an intraday or extended-hours
quote. Preserve the provider's prices and share counts without local rebasing.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from html.parser import HTMLParser

import httpx

from app.integrations.equity_http import request_history
from app.services.network import http_client_factory
from app.services.network.market_tls import market_tls_verify

_ISSUERS = {
    "MU": "Micron Technology",
    "WDC": "Western Digital",
    "AMD": "Advanced Micro Devices",
    "NVDA": "Nvidia",
    "ANT": "Anthropic",
}
_URL = "https://chartexchange.com/symbol/nasdaq-{}/historical/"
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_AMOUNT = re.compile(r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?")


class _HistoryTable(HTMLParser):
    """Read only the visible hist-table and verify the canonical issuer."""

    def __init__(self):
        super().__init__()
        self.canonical = ""
        self.title = ""
        self.rows: list[list[str]] = []
        self._in_title = self._table = self._cell = False
        self._row: list[str] = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "link" and attrs.get("rel") == "canonical":
            self.canonical = attrs.get("href")
        elif tag == "title":
            self._in_title = True
        elif tag == "table":
            self._table = "hist-table" in (attrs.get("class") or "").split()
        elif self._table and tag == "tr":
            self._row = []
        elif self._table and tag in ("th", "td"):
            self._row.append("")
            self._cell = True

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif self._cell:
            self._row[-1] += data

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag in ("td", "th"):
            self._cell = False
        elif self._table and tag == "tr":
            self.rows.append([s.strip() for s in self._row])
        elif tag == "table":
            self._table = False


def _parse_prices(html: str, symbol: str, as_of: datetime) -> list[dict]:
    from app.services.trading_workspace.equity_calendar import NYSECalendar

    if symbol not in _ISSUERS or as_of.utcoffset() is None:
        raise ValueError("invalid_equity_scope")
    table = _HistoryTable()
    table.feed(html)
    table.close()
    if table.canonical != _URL.format(symbol.lower()) or not table.title.startswith(
        f"{symbol} Historical Prices - {_ISSUERS[symbol]}"
    ):
        raise ValueError("equity_identity_mismatch")
    if (
        not table.rows
        or not table.rows[0]
        or not table.rows[0][0].startswith("Date")
        or table.rows[0][1:7] != ["Open", "High", "Low", "Close", "Change", "Volume"]
    ):
        raise ValueError("equity_price_layout_changed")

    # Both US exchanges share the project's verified regular-session calendar.
    # Treat dates as local session labels, not UTC instants. Never extrapolate
    # holidays into years that have not yet been registered.
    calendar = NYSECalendar()
    observed = as_of.astimezone(UTC)
    cutoff_ms = (observed - _EPOCH) // timedelta(milliseconds=1)
    start = observed.date() - timedelta(days=365)
    result = {}
    for row in table.rows[1:]:
        if len(row) < 7:
            continue
        try:
            day = date.fromisoformat(row[0])
        except ValueError:
            continue
        if day.isoformat() != row[0] or day < start or not calendar.covers(day):
            continue
        session = calendar.session_utc_window(day)
        if not session or session[1] > cutoff_ms:
            continue
        if not all(_AMOUNT.fullmatch(v) for v in (*row[1:5], row[6])) or "." in row[6]:
            continue
        opening, high, low, close = (Decimal(s.replace(",", "")) for s in row[1:5])
        volume = int(row[6].replace(",", ""))
        if volume <= 0 or not (0 < low <= min(opening, close) <= max(opening, close) <= high):
            continue
        prices = dict(day=row[0], open=opening, high=high, low=low, close=close, volume=volume)
        if result.setdefault(day, prices) != prices:
            raise ValueError("equity_conflicting_daily_prices")
    if not result:
        raise ValueError("no_closed_equity_sessions")
    return [result[key] for key in sorted(result)]


async def fetch_equity_prices(symbol: str) -> list[dict]:
    """Read at most a year of closed regular-session cash-equity daily bars."""
    if symbol not in _ISSUERS:
        raise ValueError("unsupported_equity_symbol")
    async with http_client_factory.client_for_source(
        "chartexchange", timeout=8, verify=await market_tls_verify()
    ) as client:
        # A response delayed across the closing bell may still carry a live bar.
        as_of = datetime.now(UTC)
        # Two stalled TLS handshakes can consume most of the reader's 15s.
        # Keep the full response timeout and allow a slower final connection.
        attempt = 0

        async def send():
            nonlocal attempt
            attempt += 1
            timeout = httpx.Timeout(8, connect=3 if attempt < 3 else 8)
            return await client.get(_URL.format(symbol.lower()), timeout=timeout)

        response = await request_history("chartexchange", send)
    return await asyncio.to_thread(_parse_prices, response.text, symbol, as_of)
