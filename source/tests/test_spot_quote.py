import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.api.v1.endpoints import market_prices
from app.integrations.okx_research import OKXResearchClient
from app.services import spot_quote as module


def instrument():
    return SimpleNamespace(
        instrument_id="xqqq-usdt",
        venue="OKX",
        symbol="XQQQ-USDT",
        base_ccy="XQQQ",
        quote_ccy="USDT",
        settle_ccy="USDT",
        metadata_json={"okx": {"product_type": "spot", "instId": "XQQQ-USDT"}},
    )


def payload(now, **changes):
    row = {
        "instId": "XQQQ-USDT",
        "last": "657.123456789123456789",
        "ts": str(int(now.timestamp()) * 1000),
    }
    return {"data": [{**row, **changes}]}


@pytest.fixture
async def quotes():
    service = module.SpotQuoteService()
    try:
        yield service
    finally:
        await service.shutdown()


@pytest.mark.parametrize(
    "change",
    [
        {"last": "NaN"},
        {"last": "0"},
        {"last": 0.5},
        {"instId": "BTC-USDT"},
        {"ts": "9999999999999"},
    ],
)
def test_reject_wrong_identity_nondecimal_invalid_quote(change):
    now = datetime.now(UTC)
    with pytest.raises(ValueError):
        module.parse_ticker(payload(now, **change), "xqqq-usdt", "XQQQ-USDT", now)


async def test_quote_lifecycle_preserves_decimal_source_clock_and_lkg(quotes, monkeypatch):
    now = datetime.now(UTC)
    release = asyncio.Event()
    calls = []

    async def get(self, path, params):
        calls.append((path, params))
        await release.wait()
        return payload(now)

    monkeypatch.setattr(OKXResearchClient, "_get", get)
    first = quotes.read_spot_quote(instrument())
    second = quotes.read_spot_quote(instrument())
    assert first.state == second.state == "updating"
    assert len(quotes._tasks) == 1
    task = quotes._tasks["xqqq-usdt"]
    release.set()
    await task
    quote = quotes.read_spot_quote(instrument())
    assert quote.price == Decimal("657.123456789123456789")
    assert quote.price_kind == "last" and quote.source == "okx:spot.ticker"
    assert quote.ts_event == now.replace(microsecond=0)
    assert calls == [("/api/v5/market/ticker", {"instId": "XQQQ-USDT"})]
    quotes._quotes["xqqq-usdt"] = quote.model_copy(update={"ts_event": now - timedelta(minutes=1)})

    async def fail(*args):
        raise OSError("offline")

    monkeypatch.setattr(OKXResearchClient, "_get", fail)
    await quotes._refresh("xqqq-usdt", "XQQQ-USDT")
    stale = quotes.read_spot_quote(instrument(), refresh=False)
    assert stale.state == "stale" and stale.price == quote.price
    assert stale.error_code == "spot_quote_source_unavailable"
    monkeypatch.setattr(OKXResearchClient, "_get", get)
    quotes._retry_after.clear()
    pending = quotes.read_spot_quote(instrument())
    assert pending.error_code is None
    await quotes._tasks["xqqq-usdt"]
    assert quotes.read_spot_quote(instrument()).state == "fresh"


@pytest.mark.parametrize("age", [0, 14, 15])
async def test_quote_refresh_on_expiry_preserves_throttling(quotes, monkeypatch, age):
    start = datetime(2026, 12, 14, 8, tzinfo=UTC)
    elapsed = 0
    instant = SimpleNamespace(
        now=lambda tz: start + timedelta(seconds=elapsed), fromtimestamp=datetime.fromtimestamp
    )
    monkeypatch.setattr(module, "datetime", instant)
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: 100 + elapsed))
    calls = []

    async def get(*args):
        calls.append(elapsed)
        if len(calls) == 1:
            return payload(start - timedelta(seconds=age))
        raise OSError("offline")

    monkeypatch.setattr(OKXResearchClient, "_get", get)
    assert quotes.read_spot_quote(instrument()).refresh_pending
    await quotes._tasks["xqqq-usdt"]
    due = {0: 15, 14: 5, 15: 30}[age]
    elapsed = due - 1
    assert not quotes.read_spot_quote(instrument()).refresh_pending
    elapsed = due
    assert not quotes.read_spot_quote(instrument(), refresh=False).refresh_pending
    for _ in range(2):
        result = quotes.read_spot_quote(instrument())
        assert result.state == "stale" and result.refresh_pending
    await quotes._tasks["xqqq-usdt"]
    assert calls == [0, due]
    elapsed += 29
    failure = quotes.read_spot_quote(instrument())
    assert not failure.refresh_pending and failure.error_code == "spot_quote_source_unavailable"
    elapsed += 1
    assert quotes.read_spot_quote(instrument()).refresh_pending
    await quotes._tasks["xqqq-usdt"]
    assert calls == [0, due, due + 30]


async def test_spot_endpoint_cannot_schedule_gateio_or_write_mark(quotes, monkeypatch):
    async def catalog(*args):
        return instrument()

    def forbidden(*args, **kwargs):
        pytest.fail("spot requested a derivative mark refresh")

    monkeypatch.setattr(market_prices.MarketRepository, "get_instrument", catalog)
    monkeypatch.setattr(market_prices, "_schedule_live_mark_refresh", forbidden)
    mark = await market_prices.get_latest_mark("xqqq-usdt", True, False, None, None)
    assert mark is None
    quote = await market_prices.get_latest_quote("xqqq-usdt", False, None, None, quotes=quotes)
    assert quote.price_kind == "last" and quote.state == "unavailable"
    assert quote.price is None
    assert not quotes._tasks


def test_unsupported_mapping_never_starts_network(
    quotes,
):
    item = instrument()
    item.metadata_json = {}
    quote = quotes.read_spot_quote(item)
    assert quote.state == "unsupported" and quote.price is None
    assert not quotes._tasks


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"instId": "BTC-USDT"}, "spot_quote_identity_mismatch"),
        ({"last": 1.2}, "spot_quote_invalid_fields"),
        ({"last": "not-a-price"}, "spot_quote_invalid_value"),
        ({"last": "NaN"}, "spot_quote_invalid_value"),
        ({"ts": "not-a-time"}, "spot_quote_invalid_value"),
        ({"ts": "9999999999999"}, "spot_quote_clock_ahead"),
    ],
)
async def test_rejected_quote_preserves_lkg_and_safe_diagnostic(
    quotes, monkeypatch, caplog, change, code
):
    now = datetime.now(UTC)
    old = module.parse_ticker(payload(now), "xqqq-usdt", "XQQQ-USDT", now)
    quotes._quotes["xqqq-usdt"] = old

    async def get(*args):
        return payload(now, **change)

    monkeypatch.setattr(OKXResearchClient, "_get", get)
    await quotes._refresh("xqqq-usdt", "XQQQ-USDT")
    quote = quotes.read_spot_quote(instrument(), refresh=False)
    assert quote.error_code == code
    assert quote.price == old.price and quote.ts_event == old.ts_event
    assert code in caplog.text
    assert "not-a-price" not in caplog.text
    if code == "spot_quote_clock_ahead":
        assert "source_utc=" in caplog.text and "received_utc=" in caplog.text
        assert "offset_ms=" in caplog.text


@pytest.mark.parametrize("rows", [None, [None], "bad-shape"])
def test_malformed_source_is_diagnosed_as_validation_not_network(rows):
    with pytest.raises(module.QuoteValidationError, match="spot_quote_invalid_fields"):
        module.parse_ticker({"data": rows}, "xqqq-usdt", "XQQQ-USDT", datetime.now(UTC))


async def test_slight_clock_skew_waits_without_exposing_a_future_trade(quotes, monkeypatch):
    start = datetime.now(UTC).replace(microsecond=0)
    observed = start + timedelta(seconds=3)
    clock = start

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock

    async def wait(delay):
        nonlocal clock
        assert delay == 3
        pending = quotes.read_spot_quote(instrument())
        assert pending.state == "updating" and pending.price is None
        clock = observed

    async def get(*args):
        return payload(observed)

    monkeypatch.setattr(module, "datetime", Clock)
    monkeypatch.setattr(OKXResearchClient, "_get", get)
    monkeypatch.setattr(module.asyncio, "sleep", wait)
    assert quotes.read_spot_quote(instrument()).state == "updating"
    await quotes._tasks["xqqq-usdt"]
    result = quotes.read_spot_quote(instrument(), refresh=False)
    assert result.state == "fresh" and result.ts_event == observed
    assert result.price == Decimal("657.123456789123456789")


@pytest.mark.parametrize("ahead_ms", [1, 1000, 5000, 5001])
async def test_no_future_trade_can_replace_known_quote_before_event_time(
    quotes, monkeypatch, ahead_ms
):
    start = datetime.now(UTC).replace(microsecond=0)
    observed = start + timedelta(milliseconds=ahead_ms)
    current = start
    old = module.parse_ticker(payload(start, last="45.67"), "xqqq-usdt", "XQQQ-USDT", start)
    quotes._quotes["xqqq-usdt"] = old

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return current

    async def get(*args):
        return payload(start, ts=str(int(start.timestamp()) * 1000 + ahead_ms))

    async def wait(seconds):
        nonlocal current
        assert seconds == ahead_ms / 1000 and ahead_ms <= 5000
        pending = quotes.read_spot_quote(instrument(), refresh=False)
        assert pending.price == old.price and pending.ts_event == start
        current = observed

    monkeypatch.setattr(module, "datetime", Clock)
    monkeypatch.setattr(OKXResearchClient, "_get", get)
    monkeypatch.setattr(module.asyncio, "sleep", wait)
    await quotes._refresh("xqqq-usdt", "XQQQ-USDT")
    result = quotes.read_spot_quote(instrument(), refresh=False)
    if ahead_ms <= 5000:
        assert result.ts_event == observed and result.price != old.price
    else:
        assert result.price == old.price and result.error_code == "spot_quote_clock_ahead"


async def test_quote_waiter_cancellation_timeout_and_completion_are_independent(
    quotes, monkeypatch
):
    from unittest.mock import AsyncMock

    release = asyncio.Event()
    old_time = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=1)
    quotes._quotes["xqqq-usdt"] = module.parse_ticker(
        payload(old_time, last="10"), "xqqq-usdt", "XQQQ-USDT", old_time
    )

    async def catalog(*_):
        return instrument()

    async def provider(*args):
        await release.wait()
        return payload(datetime.now(UTC))

    get = AsyncMock(side_effect=provider)
    monkeypatch.setattr(market_prices.MarketRepository, "get_instrument", catalog)
    monkeypatch.setattr(OKXResearchClient, "_get", get)

    async def read(ms, live=False):
        return await market_prices.get_latest_quote(
            "xqqq-usdt", live, None, None, quotes=quotes, wait_ms=ms
        )

    initial = await read(0, True)
    assert initial.refresh_pending and initial.state == "stale" and initial.price == 10
    first = asyncio.create_task(read(3000))
    second = asyncio.create_task(read(3000))
    try:
        waiting = await read(1)
        assert waiting.refresh_pending and not first.done() and not second.done()
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert not quotes._tasks["xqqq-usdt"].done()
        release.set()
        result = await asyncio.wait_for(second, 1)
        assert not result.refresh_pending and result.state == "fresh" and result.price != 10
        assert not quotes._tasks
        assert (await read(3000)) == result
        get.assert_awaited_once()
    finally:
        release.set()
        await asyncio.gather(first, second, return_exceptions=True)


async def test_stale_terminal_quote_and_reversed_source_time(quotes, monkeypatch):
    now = datetime.now(UTC).replace(microsecond=0)
    last = now - timedelta(seconds=15)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    async def provider(*args):
        return payload(last - timedelta(seconds=1), last="11.2")

    monkeypatch.setattr(module, "datetime", Clock)
    monkeypatch.setattr(OKXResearchClient, "_get", provider)
    old = module.parse_ticker(payload(last), "xqqq-usdt", "XQQQ-USDT", now)
    quotes._quotes["xqqq-usdt"] = old
    pending = quotes.read_spot_quote(instrument())
    assert pending.state == "stale" and pending.refresh_pending
    await quotes.wait_for_spot_quote("xqqq-usdt", 1000)
    result = quotes.read_spot_quote(instrument())
    assert result.price == old.price and result.ts_event == last and result.state == "stale"
    assert result.error_code == "spot_quote_time_regression" and not result.refresh_pending
    assert not quotes._tasks


def test_spot_wait_parameter_is_bounded_and_documented():
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(market_prices.router)
    spec = app.openapi()
    params = spec["paths"]["/market-prices/quotes/latest"]["get"]["parameters"]
    wait = next(p["schema"] for p in params if p["name"] == "wait_ms")
    assert wait["default"] == wait["minimum"] == 0 and wait["maximum"] == 3000
    fields = spec["components"]["schemas"]["MarketQuoteRead"]["properties"]
    assert fields["refresh_pending"]["default"] is False


async def test_timeout_returns_terminal_error_and_preserves_original_quote(quotes, monkeypatch):
    old_time = datetime.now(UTC) - timedelta(minutes=1)
    old = module.parse_ticker(payload(old_time), "xqqq-usdt", "XQQQ-USDT", old_time)
    quotes._quotes["xqqq-usdt"] = old

    async def held(*args):
        await asyncio.Event().wait()

    monkeypatch.setattr(module, "_TICKER_TIMEOUT_SECONDS", 0)
    monkeypatch.setattr(OKXResearchClient, "_get", held)
    assert quotes.read_spot_quote(instrument()).refresh_pending
    await quotes.wait_for_spot_quote("xqqq-usdt", 1000)
    result = quotes.read_spot_quote(instrument())
    assert not result.refresh_pending and result.state == "stale"
    assert result.price == old.price and result.ts_event == old.ts_event
    assert result.error_code == "spot_quote_source_unavailable" and not quotes._tasks


async def test_lifespan_isolation_and_shutdown_cancel_inflight_reads(quotes, monkeypatch):
    readers = []
    entered = asyncio.Event()
    other = module.SpotQuoteService()

    async def get(self, path, params):
        readers.append(self._client)
        if len(readers) == 3:
            entered.set()
            await asyncio.Event().wait()
        return payload(datetime.now(UTC))

    monkeypatch.setattr(OKXResearchClient, "_get", get)
    try:
        await quotes._refresh("xqqq-usdt", "XQQQ-USDT")
        await quotes._refresh("xqqq-usdt", "XQQQ-USDT")
        assert readers[0] is readers[1] and not readers[0].is_closed
        assert other.read_spot_quote(instrument(), refresh=False).price is None
        assert other.read_spot_quote(instrument()).refresh_pending
        task = other._tasks["xqqq-usdt"]
        await asyncio.wait_for(entered.wait(), 2)
        assert readers[2] is not readers[0]
        await other.shutdown()
        assert task.cancelled() and readers[2].is_closed and not other._tasks
        assert not readers[0].is_closed
        await quotes.shutdown()
        assert readers[0].is_closed and not quotes._quotes
    finally:
        await other.shutdown()
