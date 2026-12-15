"""Read OKX USDT-settled perpetual observations for the order-flow research view.

Never put swap prices under the selected spot or Gate archive identity. Input
times are UTC bar opens, not delivery times. All prices and volumes stay exact.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from itertools import groupby, pairwise

import httpx

from app.integrations.okx_research import (
    OKXResearchClient,
    OKXResearchRateLimit,
    ResearchSourceError,
)
from app.schemas.market import CandleRead
from app.schemas.research import BAR_INTERVAL_DURATION_MS, ResearchCandle, exact_research_decimal
from app.services.closed_candles import valid_candle
from app.services.network import http_client_factory
from app.services.network.market_tls import market_tls_verify
from app.services.structure.neckline import NECKLINE_LOWER

logger = logging.getLogger("uvicorn.error")

# OKX /public/instruments?instType=SWAP, verified 2026-12-14. listTime is in
# milliseconds. The first reported candle may open before the contract exists.
# XAU is a separate gold reference contract, not a swap on the XAUT token.
_CONTRACTS = {
    "xmu-usdt": ("MU-USDT-SWAP", 1772608500000),
    "xwdc-usdt": ("WDC-USDT-SWAP", 1778582700000),
    "xamd-usdt": ("AMD-USDT-SWAP", 1773223200000),
    "xnvda-usdt": ("NVDA-USDT-SWAP", 1772607600000),
    "xant-usdt": ("ANTHROPIC-USDT-SWAP", 1778146200000),
    "btc-usdt-perp": ("BTC-USDT-SWAP", 1573557408000),
    "eth-usdt-perp": ("ETH-USDT-SWAP", 1573557408000),
    "hype-usdt-perp": ("HYPE-USDT-SWAP", 1740121200506),
    "okb-usdt-perp": ("OKB-USDT-SWAP", 1756951200395),
    "xqqq-usdt": ("QQQ-USDT-SWAP", 1772613900000),
    "xaut-usdt": ("XAU-USDT-SWAP", 1744192800563),
}
SYMBOLS = {key: entry[0] for key, entry in _CONTRACTS.items()}
LOWER = {"1w": "1h", "1d": "1h", "4h": "15m", "1h": "5m"}
_BAR = {"1w": "1Wutc", "1d": "1Dutc", "4h": "4H", "1h": "1H", "15m": "15m", "5m": "5m"}
_MS = {**BAR_INTERVAL_DURATION_MS, "1h": 3600000, "15m": 900000, "5m": 300000}
_TAKERS = "/api/v5/rubik/stat/taker-volume-contract"
_SUPPLEMENT_SECONDS = 12
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


# Raw OKX prices use different units across each rebase. June uses the end
# of the announced adjustment window. See docs/api/order-flow.md for sources.
_REBASE_AT = {
    "ANTHROPIC-USDT-SWAP": (
        datetime(2026, 6, 30, 8, tzinfo=UTC),
        datetime(2026, 11, 12, 9, 30, tzinfo=UTC),
    )
}


def latest_rebase(symbol: str, as_of: datetime) -> datetime | None:
    return max((t for t in _REBASE_AT.get(symbol, ()) if t <= as_of), default=None)


class FlowSourceError(Exception):
    """Stable availability code, without transport details or raw payloads."""


@dataclass(slots=True)
class FlowInput:
    symbol: str
    candles: list[CandleRead]
    quote_volumes: dict[int, Decimal]
    takers: dict[int, tuple[Decimal, Decimal]]
    intrabars: list[CandleRead]
    intrabar_quotes: dict[int, Decimal]
    daily: list[CandleRead] = field(default_factory=list)
    warnings: tuple[str, ...] = ()
    preview: FlowInput | None = None

    def band_candles(self, timeframe: str) -> list[CandleRead]:
        """Reconstruct the next structural timeframe without new exchange reads."""
        target = NECKLINE_LOWER.get(timeframe)
        if target is None:
            return []
        if timeframe == "1w":
            return self.daily

        # 1d uses 4h swings built from closed 1h bars. 4h uses 1h swings built
        # from 15m bars. Delta estimates continue using the original intrabars.
        lower = LOWER[timeframe]
        period = timedelta(milliseconds=_MS[timeframe])
        step = timedelta(milliseconds=_MS[lower])
        width = _MS[target] // _MS[lower]
        parents = {row.ts_open: row for row in self.candles}
        if any(b.ts_open.utcoffset() is None for b in self.intrabars) or any(
            a.ts_open >= b.ts_open for a, b in pairwise(self.intrabars)
        ):
            return []

        def parent_open(row):
            return _EPOCH + ((row.ts_open - _EPOCH) // period) * period

        result = []
        with localcontext() as ctx:
            ctx.prec = 384
            for opened, group in groupby(self.intrabars, parent_open):
                parent = parents.get(opened)
                rows = list(group)
                if (
                    not parent
                    or parent.instrument_id != self.symbol
                    or parent.timeframe != timeframe
                    or len(rows) != period // step
                    or any(
                        row.ts_open != opened + i * step
                        or row.instrument_id != self.symbol
                        or row.timeframe != lower
                        or row.source != parent.source
                        or not valid_candle(row)
                        for i, row in enumerate(rows)
                    )
                ):
                    continue
                # A missing parent stays a gap. Refinement requires complete
                # coverage between both anchors and cannot cross that gap.
                if not self._reconciled(parent, rows):
                    continue
                for i in range(0, len(rows), width):
                    chunk = rows[i : i + width]
                    result.append(
                        chunk[0].model_copy(
                            update={
                                "candle_id": 0,
                                "timeframe": target,
                                "high": max(b.high for b in chunk),
                                "low": min(b.low for b in chunk),
                                "close": chunk[-1].close,
                                "volume": sum(b.volume for b in chunk),
                            }
                        )
                    )
        return result

    def _reconciled(self, parent: CandleRead, rows: list[CandleRead]) -> bool:
        def ms(row):
            return (row.ts_open - _EPOCH) // timedelta(milliseconds=1)

        amount = self.quote_volumes.get(ms(parent))
        quotes = [self.intrabar_quotes.get(ms(row)) for row in rows]
        return (
            amount is not None
            and amount.is_finite()
            and amount > 0
            and all(q is not None and q.is_finite() and q >= 0 for q in quotes)
            and abs(sum(quotes) - amount) <= Decimal(".001")
            and rows[0].open == parent.open
            and rows[-1].close == parent.close
            and max(row.high for row in rows) == parent.high
            and min(row.low for row in rows) == parent.low
        )


@dataclass(slots=True)
class _Budget:
    limiter: OKXResearchRateLimit = field(default_factory=OKXResearchRateLimit)
    slots: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(3))
    readers: int = 0


_budgets: dict[asyncio.AbstractEventLoop, _Budget] = {}


@contextmanager
def _shared_budget():
    # Simultaneous selections share the four-requests/s research limit,
    # including the OKX adapter's retries. Never bind locks across loops.
    loop = asyncio.get_running_loop()
    budget = _budgets.setdefault(loop, _Budget())
    budget.readers += 1
    try:
        yield budget
    finally:
        budget.readers -= 1
        if not budget.readers:
            del _budgets[loop]


def _aligned(stamp: int, timeframe: str) -> bool:
    # The Unix epoch is Thursday. OKX 1Wutc starts on Monday at midnight.
    phase = 4 * _MS["1d"] if timeframe == "1w" else 0
    return stamp >= 0 and (stamp - phase) % _MS[timeframe] == 0


def _volume(value: object) -> Decimal:
    amount = exact_research_decimal(value)
    if amount < 0:
        raise ValueError("negative volume")
    return amount


def _parse_takers(
    data: list, timeframe: str, opens: set[int]
) -> dict[int, tuple[Decimal, Decimal]]:
    # unit=2 is quote turnover. OKX transmits SELL before BUY.
    result = {}
    try:
        for row in data:
            if not isinstance(row, list) or len(row) != 3 or not str(row[0]).isascii():
                raise ValueError("invalid row")
            if not str(row[0]).isdigit():
                raise ValueError("invalid time")
            stamp = int(row[0])
            if not _aligned(stamp, timeframe):
                raise ValueError("invalid phase")
            if stamp not in opens:
                continue
            pair = _volume(row[2]), _volume(row[1])
            if result.setdefault(stamp, pair) != pair:
                raise ValueError("conflicting volume")
    except (TypeError, ValueError) as exc:
        raise FlowSourceError("invalid_taker_volume") from exc
    if not result:
        raise FlowSourceError("no_closed_takers")
    return result


def _window(
    data: list[ResearchCandle], timeframe: str, start: int, end: int
) -> dict[int, ResearchCandle]:
    rows = {}
    for candle in data:
        stamp = candle.ts_open
        if not _aligned(stamp, timeframe):
            raise FlowSourceError("invalid_candle")
        if not candle.closed or stamp < start or stamp + _MS[timeframe] > end:
            continue
        if rows.setdefault(stamp, candle) != candle:
            raise FlowSourceError("invalid_candle")
    return rows


def _project(
    symbol: str, timeframe: str, rows: dict[int, ResearchCandle]
) -> tuple[list[CandleRead], dict[int, Decimal]]:
    candles = []
    quotes = {}
    for stamp in sorted(rows):
        row = rows[stamp]
        candles.append(
            CandleRead(
                # Read-only source observation. No synthetic database row.
                candle_id=0,
                instrument_id=symbol,
                timeframe=timeframe,
                ts_open=_EPOCH + timedelta(milliseconds=stamp),
                open=row.open,
                high=row.high,
                low=row.low,
                close=row.close,
                volume=row.volume,
                source="okx:history-candles",
            )
        )
        quotes[stamp] = row.quote_volume
    return candles, quotes


class _Reader:
    def __init__(self, http: httpx.AsyncClient, symbol: str, budget: _Budget) -> None:
        self.http = http
        self.symbol = symbol
        self.budget = budget

    def client(self) -> OKXResearchClient:
        return OKXResearchClient(client=self.http, rate_limit=self.budget.limiter)

    async def page(self, timeframe: str, after: int | None = None) -> list[ResearchCandle]:
        # history_pages validates exact OHLC, quote turnover at column 7, and
        # exchange confirmation at column 8. Each slice needs at most one page.
        async with self.budget.slots:
            pages = self.client().history_pages(self.symbol, _BAR[timeframe], after=after)
            try:
                return await anext(pages, [])
            except (TypeError, OverflowError) as exc:
                # Invalid JSON field shapes, e.g. a list for the confirmation
                # flag, can fail before the adapter builds a ResearchCandle.
                raise FlowSourceError("invalid_candle") from exc
            finally:
                await pages.aclose()

    async def takers(self, timeframe: str, now: int) -> list:
        params = {"instId": self.symbol, "period": _BAR[timeframe], "unit": "2", "limit": "100"}
        # Exclude the forming bucket. For 1Wutc an explicit 'end' causes OKX
        # to return Thursday zeroes instead of the native Monday observations.
        if timeframe != "1w":
            params["end"] = str(now - now % _MS[timeframe])
        async with self.budget.slots:
            payload = await self.client()._get(_TAKERS, params)
            return payload["data"]


async def _week_preview(reader: _Reader, monday: int, now: int) -> FlowInput | None:
    """A separate series of *closed hours*, never an observation in the weekly study."""
    step = _MS["1h"]
    stop = now - now % step
    if stop <= monday:
        return None
    try:
        hours = _window(await reader.page("1h", stop), "1h", monday, stop)
        if len(hours) != (stop - monday) // step:
            raise FlowSourceError("missing_preview_hours")
        raw = []
        for cut in range(stop, monday, -100 * step):
            raw.extend(await reader.takers("1h", cut))
        takers = _parse_takers(raw, "1h", set(hours))
        if len(takers) != len(hours):
            raise FlowSourceError("missing_preview_takers")
        candles, quotes = _project(reader.symbol, "1h", hours)
        return FlowInput(reader.symbol, candles, quotes, takers, [], {})
    except (ResearchSourceError, FlowSourceError) as exc:
        logger.warning("order_flow_preview_unavailable symbol=%s reason=%s", reader.symbol, exc)
        return None


async def _supplements(
    reader: _Reader, timeframe: str, stamps: list[int], now: int, warnings: list[str]
) -> tuple[list[CandleRead], dict[int, Decimal], list[CandleRead], FlowInput | None]:
    """Read independent 300-bar ranges, newest first, within one time budget."""
    lower = LOWER[timeframe]
    end = stamps[-1] + _MS[timeframe]
    # 40 weeks need 6,720 hourly observations. Other periods fit in 8 pages.
    starts = {lower: stamps[-40] if timeframe == "1w" and len(stamps) > 40 else stamps[0]}
    if timeframe == "1w":
        starts["1d"] = stamps[0]
    # 'after' is exclusive in the OKX history API. Pin each slice to its
    # parent close, even if a new lower candle arrives during pagination.
    slices = []
    for tf in reversed(starts):
        span = 300 * _MS[tf]
        for stop in range(end, starts[tf], -span):
            slices.append((tf, max(starts[tf], stop - span), stop))
    windows = {tf: {} for tf in starts}
    remaining = iter(slices)
    interrupted = set()

    async def consume():
        # Limit pending work as well as open sockets. A new selection can
        # take a free slot without waiting behind an entire 40-week request.
        for tf, start, stop in remaining:
            if tf in interrupted:
                continue
            try:
                page = await reader.page(tf, stop)
                rows = _window(page, tf, start, stop)
                windows[tf].update(rows)
                # Once a gap is known, older pages cannot contribute to the
                # contiguous suffix. Keep requests for other periods running.
                if len(rows) * _MS[tf] != stop - start:
                    interrupted.add(tf)
            except (ResearchSourceError, FlowSourceError) as exc:
                interrupted.add(tf)
                logger.warning(
                    "order_flow_supplement_failed symbol=%s tf=%s reason=%s", reader.symbol, tf, exc
                )

    preview = None
    try:
        async with asyncio.timeout(_SUPPLEMENT_SECONDS), asyncio.TaskGroup() as group:
            if timeframe == "1w":
                preview = group.create_task(_week_preview(reader, end, now))
            for _ in range(min(3, len(slices))):
                group.create_task(consume())
    except TimeoutError:
        logger.warning("order_flow_supplement_timeout symbol=%s", reader.symbol)

    for tf, rows in windows.items():
        # Only a contiguous suffix ending at the primary close is eligible.
        # Discard any incomplete parent bucket instead of filling its gaps.
        cursor = end
        while cursor - _MS[tf] in rows:
            cursor -= _MS[tf]
        if tf == lower:
            cursor = end - (end - cursor) // _MS[timeframe] * _MS[timeframe]
        if cursor != starts[tf]:
            part = "daily" if tf == "1d" else "intrabars"
            warnings.append(f"{part}_unavailable" if cursor == end else f"{part}_partial")
            windows[tf] = {t: row for t, row in rows.items() if t >= cursor}
    bars, quotes = _project(reader.symbol, lower, windows[lower])
    daily, _ = _project(reader.symbol, "1d", windows.get("1d", {}))
    return bars, quotes, daily, preview.result() if preview and not preview.cancelled() else None


async def _load(
    reader: _Reader,
    timeframe: str,
    listed: int,
    now: int,
    on_primary: Callable[[FlowInput], None] | None = None,
) -> FlowInput:
    async with asyncio.timeout(15):
        result = await asyncio.gather(
            reader.page(timeframe), reader.takers(timeframe, now), return_exceptions=True
        )
    for item in result:
        if isinstance(item, BaseException):
            raise item
    # Skip crossing candles before requesting lower-timeframe supplements.
    boundary = latest_rebase(reader.symbol, _EPOCH + timedelta(milliseconds=now))
    if boundary:
        listed = max(listed, (boundary - _EPOCH) // timedelta(milliseconds=1))
    main = _window(result[0], timeframe, listed, now)
    stamps = sorted(main)[-100:]
    if not stamps:
        raise FlowSourceError("no_closed_candles")
    if any(b - a != _MS[timeframe] for a, b in pairwise(stamps)):
        raise FlowSourceError("invalid_candle")
    if now - stamps[-1] >= 2 * _MS[timeframe]:
        raise FlowSourceError("stale_candles")
    takers = _parse_takers(result[1], timeframe, set(stamps))
    warnings = ["gold_proxy_contract"] if reader.symbol == "XAU-USDT-SWAP" else []
    if len(takers) != len(stamps):
        warnings.append("takers_partial")
    candles, quotes = _project(reader.symbol, timeframe, {t: main[t] for t in stamps})
    if on_primary is not None:
        # These inputs are read-only from here on. Never mix another download
        # of the same timeframe into the final report.
        on_primary(FlowInput(reader.symbol, candles, quotes, takers, [], {}))
    lower, lower_quotes, daily, preview = await _supplements(
        reader, timeframe, stamps, now, warnings
    )
    return FlowInput(
        reader.symbol, candles, quotes, takers, lower, lower_quotes, daily, tuple(warnings), preview
    )


@asynccontextmanager
async def _reader(symbol: str, timeframe: str):
    try:
        async with http_client_factory.client_for_source(
            "okx",
            timeout=8,
            verify=await market_tls_verify(),
            limits=httpx.Limits(max_connections=3),
        ) as transport:
            with _shared_budget() as budget:
                yield _Reader(transport, symbol, budget)
    except (TimeoutError, ResearchSourceError, httpx.HTTPError, OSError) as exc:
        logger.warning(
            "order_flow_failed symbol=%s tf=%s reason=%s", symbol, timeframe, type(exc).__name__
        )
        raise FlowSourceError("okx_unavailable") from exc


async def load_week_preview(instrument_id: str, start: datetime, now: datetime) -> FlowInput | None:
    """Fetch only completed hours since the current Monday, on the same OKX budget."""
    symbol = SYMBOLS[instrument_id]
    monday = (start - _EPOCH) // timedelta(milliseconds=1)
    end = (now - _EPOCH) // timedelta(milliseconds=1)
    if not _aligned(monday, "1w") or not monday <= end < monday + _MS["1w"]:
        raise FlowSourceError("invalid_preview_window")
    if end < monday + _MS["1h"]:
        return None
    async with _reader(symbol, "preview") as reader, asyncio.timeout(_SUPPLEMENT_SECONDS):
        return await _week_preview(reader, monday, end)


async def load_order_flow(
    instrument_id: str, timeframe: str, on_primary: Callable[[FlowInput], None] | None = None
) -> FlowInput:
    if instrument_id not in _CONTRACTS:
        raise FlowSourceError("unsupported_instrument")
    if timeframe not in LOWER:
        raise FlowSourceError("unsupported_timeframe")
    symbol, listed = _CONTRACTS[instrument_id]
    now = (datetime.now(UTC) - _EPOCH) // timedelta(milliseconds=1)
    async with _reader(symbol, timeframe) as reader:
        data = await _load(reader, timeframe, listed, now, on_primary)
    logger.info(
        "order_flow_read symbol=%s tf=%s candles=%d takers=%d lower=%d daily=%d warnings=%s",
        symbol,
        timeframe,
        len(data.candles),
        len(data.takers),
        len(data.intrabars),
        len(data.daily),
        data.warnings,
    )
    return data
