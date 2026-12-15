"""Ephemeral spot last quotes, isolated from financial mark-price facts."""

import asyncio
import logging
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation

from app.schemas.market import MarketQuoteRead
from app.services.network.okx_connections import OKXPublicConnections
from app.services.okx_market_candles import okx_spot_reference

logger = logging.getLogger(__name__)
# Allow all normal transport retries and leave five seconds for exchange
# clock alignment before the 30-second retry floor and UI readback expire.
_TICKER_TIMEOUT_SECONDS = 24
_QUOTE_LIFETIME = timedelta(seconds=15)
_FAILURE_BACKOFF_SECONDS = 30
# A valid but nearly expired observation must not create a tight request loop.
_SUCCESS_FLOOR_SECONDS = 5


class QuoteValidationError(ValueError):
    """Safe diagnostic codes, never arbitrary upstream payloads or exception text."""

    def __init__(self, code, *, observed=None, received=None):
        super().__init__(code)
        self.code = code
        self.observed = observed
        self.received = received


def parse_ticker(payload, instrument_id, symbol, now):
    rows = payload.get("data", []) if isinstance(payload, dict) else None
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise QuoteValidationError("spot_quote_invalid_fields")
    if len(rows) != 1 or rows[0].get("instId") != symbol:
        raise QuoteValidationError("spot_quote_identity_mismatch")
    row = rows[0]
    # Preserve the exchange's decimal text and observation clock; never substitute now.
    if not isinstance(row.get("last"), str) or not isinstance(row.get("ts"), str):
        raise QuoteValidationError("spot_quote_invalid_fields")
    try:
        price = Decimal(row["last"])
        stamp = int(row["ts"])
        observed = datetime.fromtimestamp(stamp // 1000, UTC) + timedelta(milliseconds=stamp % 1000)
    except (InvalidOperation, ValueError, OverflowError, OSError) as exc:
        raise QuoteValidationError("spot_quote_invalid_value") from exc
    if not price.is_finite() or price <= 0:
        raise QuoteValidationError("spot_quote_invalid_value")
    if observed > now:
        raise QuoteValidationError("spot_quote_clock_ahead", observed=observed, received=now)
    return MarketQuoteRead(
        instrument_id=instrument_id,
        price_kind="last",
        state="fresh",
        price=price,
        source="okx:spot.ticker",
        ts_event=observed,
    )


class SpotQuoteService:
    """One independent ticker cache and transport owner per application lifespan."""

    def __init__(self) -> None:
        self._connections = OKXPublicConnections()
        self._quotes: dict[str, MarketQuoteRead] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._retry_after: dict[str, float] = {}
        self._errors: dict[str, str] = {}

    async def shutdown(self) -> None:
        tasks = tuple(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        self._quotes.clear()
        self._errors.clear()
        self._retry_after.clear()
        await self._connections.aclose()

    async def _refresh(self, instrument_id, symbol):
        started = time.monotonic()
        try:
            async with asyncio.timeout(_TICKER_TIMEOUT_SECONDS):
                async with self._connections.reader() as client:
                    payload = await client._get("/api/v5/market/ticker", {"instId": symbol})
            try:
                quote = parse_ticker(payload, instrument_id, symbol, datetime.now(UTC))
            except QuoteValidationError as exc:
                # Small exchange/local clock differences can outlast network transit.
                # Keep one in-flight task and the previous quote while waiting. Never
                # shift the source timestamp or relax validation for a future trade.
                if exc.code != "spot_quote_clock_ahead":
                    raise
                ahead = exc.observed - exc.received
                if ahead > timedelta(seconds=5):
                    raise
                await asyncio.sleep(ahead.total_seconds())
                quote = parse_ticker(payload, instrument_id, symbol, datetime.now(UTC))
            old = self._quotes.get(instrument_id)
            if old is not None and quote.ts_event < old.ts_event:
                raise QuoteValidationError("spot_quote_time_regression")
            self._quotes[instrument_id] = quote
            # A usable observation is already protected by the freshness check
            # in read_spot_quote. Keeping the failure delay here would reject the
            # page's expiry refresh and leave the price blank until its next poll.
            if timedelta(0) <= datetime.now(UTC) - quote.ts_event < _QUOTE_LIFETIME:
                self._retry_after[instrument_id] = started + _SUCCESS_FLOOR_SECONDS
            self._errors.pop(instrument_id, None)
            logger.info("spot_quote_refreshed instrument=%s source=okx", instrument_id)
        except QuoteValidationError as exc:
            self._errors[instrument_id] = exc.code
            if exc.observed is not None and exc.received is not None:
                logger.warning(
                    "spot_quote_rejected instrument=%s code=%s "
                    "source_utc=%s received_utc=%s offset_ms=%s",
                    instrument_id,
                    exc.code,
                    exc.observed.isoformat(),
                    exc.received.isoformat(),
                    (exc.observed - exc.received) // timedelta(milliseconds=1),
                )
            else:
                logger.warning("spot_quote_rejected instrument=%s code=%s", instrument_id, exc.code)
        except Exception as exc:
            self._errors[instrument_id] = "spot_quote_source_unavailable"
            logger.warning(
                "spot_quote_failed instrument=%s error=%s", instrument_id, type(exc).__name__
            )
        finally:
            self._tasks.pop(instrument_id, None)

    async def wait_for_spot_quote(self, instrument_id: str, wait_ms: int) -> None:
        """Observe an existing refresh without owning or cancelling its producer."""
        task = self._tasks.get(instrument_id)
        if task is not None and wait_ms > 0:
            # Timeout or a cancelled HTTP read leaves all other subscribers intact.
            await asyncio.wait({task}, timeout=min(wait_ms, 3000) / 1000)

    def read_spot_quote(self, instrument, *, refresh=True):
        instrument_id = instrument.instrument_id
        try:
            _, symbol, _ = okx_spot_reference(instrument)
        except ValueError:
            return MarketQuoteRead(
                instrument_id=instrument_id,
                price_kind="last",
                state="unsupported",
                error_code="spot_quote_mapping_unavailable",
            )
        quote = self._quotes.get(instrument_id)
        now = datetime.now(UTC)
        fresh = quote is not None and timedelta(0) <= now - quote.ts_event < _QUOTE_LIFETIME
        if (
            refresh
            and not fresh
            and instrument_id not in self._tasks
            and time.monotonic() >= self._retry_after.get(instrument_id, 0)
        ):
            self._retry_after[instrument_id] = time.monotonic() + _FAILURE_BACKOFF_SECONDS
            # A newly accepted attempt is pending, not the previous terminal failure.
            # Otherwise clients stop readback immediately and never observe recovery.
            self._errors.pop(instrument_id, None)
            self._tasks[instrument_id] = asyncio.create_task(self._refresh(instrument_id, symbol))
        error = self._errors.get(instrument_id)
        pending = instrument_id in self._tasks
        # A local clock correction must not make a cached observation visible
        # before its original event time.
        if quote is not None and quote.ts_event <= now:
            return quote.model_copy(
                update={
                    "state": "fresh" if fresh else "stale",
                    "error_code": error,
                    "refresh_pending": pending,
                }
            )
        return MarketQuoteRead(
            instrument_id=instrument_id,
            price_kind="last",
            state="updating" if pending else "unavailable",
            refresh_pending=pending,
            error_code=error,
        )
