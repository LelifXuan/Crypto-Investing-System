"""Native OKX spot candles for the registered market catalog, not research series.

The existing archive uses OKX's UTC+8 day/week boundaries (16:00 UTC).
Native bars remain the default. The UTC-day workspace explicitly requests 1Dutc.
"""

from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import UTC, datetime

from app.db.models.market import MarketCandle
from app.integrations.okx_research import (
    OKXResearchClient,
    ResearchSourceError,
)
from app.services.closed_candles import candle_close_at
from app.services.network import http_client_factory
from app.services.network.market_tls import market_tls_verify
from app.services.network.okx_connections import OKXPublicConnections
from app.services.us_stock_references import stock_listing_bar_ms

NATIVE_BARS = {
    "1m": "1m",
    "5m": "5m",
    "15m": "15m",
    "1h": "1H",
    "4h": "4H",
    "1d": "1D",
    "1w": "1W",
    "30d": "1Mutc",
}
DAY_MS = 86_400_000


_connections: ContextVar[OKXPublicConnections | None] = ContextVar(
    "okx_chart_connections", default=None
)


@asynccontextmanager
async def chart_history_connections(*, max_idle: int = 1):
    """Bind only the worker and its child tasks. No client crosses event loops."""
    scope = OKXPublicConnections(max_idle=max_idle)
    token = _connections.set(scope)
    try:
        yield
    finally:
        _connections.reset(token)
        await scope.aclose()


@asynccontextmanager
async def _history_reader():
    scope = _connections.get()
    if scope is None or scope.closed:
        async with http_client_factory.client_for_source(
            "okx", timeout=20, verify=await market_tls_verify()
        ) as transport:
            yield OKXResearchClient(client=transport)
        return
    async with scope.reader(chart_history=True) as client:
        yield client


def okx_spot_reference(instrument) -> tuple[str, str, str]:
    metadata = instrument.metadata_json or {}
    mapping = metadata.get("okx", {})
    symbol = mapping.get("instId")
    if (
        instrument.venue.lower() != "okx"
        or str(mapping.get("product_type", "")).lower() != "spot"
        or symbol != instrument.symbol
        or symbol != f"{instrument.base_ccy}-{instrument.quote_ccy}"
    ):
        raise ValueError("okx_spot_mapping_unavailable")
    return "okx:spot", symbol, instrument.settle_ccy


async def fetch_okx_spot_candles(
    instrument,
    timeframe: str,
    limit: int,
    *,
    utc_daily: bool = False,
    from_ts: int | None = None,
    to_ts: int | None = None,
) -> list[MarketCandle]:
    """Return up to limit confirmed bars, filtered by inclusive epoch-second open times."""
    _, symbol, _ = okx_spot_reference(instrument)
    if timeframe not in NATIVE_BARS:
        raise ValueError("okx_timeframe_unsupported")
    if limit <= 0 or (from_ts is not None and to_ts is not None and from_ts > to_ts):
        raise ValueError("okx_invalid_candle_range")
    bar = "1Dutc" if utc_daily and timeframe == "1d" else NATIVE_BARS[timeframe]
    daily_phase = {"1D": 16 * 3_600_000, "1Dutc": 0}.get(bar)
    # Only the chart worker can stop at a verified listing. Bounded archive
    # reads, other instruments and the UTC daily calendar retain cursor walking.
    scope = _connections.get()
    listing = (
        stock_listing_bar_ms(instrument.instrument_id, symbol, bar)
        if scope is not None and not scope.closed and from_ts is None and to_ts is None
        else None
    )
    rows = {}
    lower_ms = from_ts * 1000 if from_ts is not None else None
    # OKX 'after' is exclusive and measured in milliseconds.
    upper_ms = to_ts * 1000 if to_ts is not None else None
    after = upper_ms + 1 if upper_ms is not None else None
    now = datetime.now(UTC)
    async with _history_reader() as client:
        async for page in client.history_pages(symbol, bar, after=after):
            for candle in page:
                if daily_phase is not None and candle.ts_open % DAY_MS != daily_phase:
                    raise ResearchSourceError("okx_unexpected_daily_phase")
                if lower_ms is not None and candle.ts_open < lower_ms:
                    continue
                if upper_ms is not None and candle.ts_open > upper_ms:
                    continue
                # Do not archive mutable or future bars as closed observations.
                closed_at = candle_close_at(
                    datetime.fromtimestamp(candle.ts_open / 1000, UTC), timeframe
                )
                if closed_at is None:
                    raise ResearchSourceError("okx_unexpected_candle_phase")
                if not candle.closed or closed_at > now:
                    continue
                old = rows.get(candle.ts_open)
                if old is not None and old != candle:
                    raise ResearchSourceError("okx_conflicting_closed_candle")
                rows[candle.ts_open] = candle
            # A short page alone proves nothing. Require the actual confirmed
            # listing bar after checking the whole page, including duplicates.
            if listing is not None and listing in rows and min(rows) == listing:
                break
            if len(rows) >= limit or (
                lower_ms is not None and min(candle.ts_open for candle in page) <= lower_ms
            ):
                break
    return [
        MarketCandle(
            instrument_id=instrument.instrument_id,
            timeframe=timeframe,
            ts_open=datetime.fromtimestamp(row.ts_open / 1000, UTC),
            open=row.open,
            high=row.high,
            low=row.low,
            close=row.close,
            volume=row.volume,
            source="okx:history-candles",
        )
        for row in (rows[key] for key in sorted(rows)[-limit:])
    ]
