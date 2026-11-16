"""Coalesced candle reads own their resources and respect source identity."""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.cache.shared_query_cache import shared_query_cache
from app.services.market import MarketService


def instrument(symbol="BTC_USDT"):
    return SimpleNamespace(
        instrument_id="btc-usdt-perp",
        venue="gateio",
        asset_class="perpetual",
        symbol=symbol,
        settle_ccy="USDT",
        metadata_json={},
    )


def candle(close):
    return SimpleNamespace(
        ts_open=datetime(2026, 1, 1, tzinfo=UTC),
        open=Decimal(close),
        high=Decimal(close),
        low=Decimal(close),
        close=Decimal(close),
        volume=Decimal(1),
        source="gateio:fixture",
    )


@pytest.fixture(autouse=True)
async def clear_cache():
    await shared_query_cache.clear()
    try:
        yield
    finally:
        await shared_query_cache.clear()


@pytest.mark.asyncio
async def test_cancelled_mapping_read_does_not_break_another_reader():
    started = asyncio.Event()

    async def blocked_instrument(_):
        started.set()
        await asyncio.Event().wait()

    client = SimpleNamespace(get_futures_candles=AsyncMock(return_value=[candle(100)]))
    first = MarketService(SimpleNamespace(get_instrument=blocked_instrument), gate_client=client)
    second = MarketService(
        SimpleNamespace(get_instrument=AsyncMock(return_value=instrument())), gate_client=client
    )
    owner = asyncio.create_task(
        first.sync_candles_from_provider("btc-usdt-perp", "1h", persist=False)
    )
    await started.wait()
    joined = asyncio.create_task(
        second.sync_candles_from_provider("btc-usdt-perp", "1h", persist=False)
    )
    owner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await owner
    assert (await asyncio.wait_for(joined, 2))[0].close == 100
    client.get_futures_candles.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancelled_network_owner_restarts_for_the_remaining_reader():
    entered, second_started, release, first_stopped = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )
    calls = 0

    async def get_candles(**_):
        nonlocal calls
        calls += 1
        if calls == 1:
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                first_stopped.set()
        second_started.set()
        await release.wait()
        return [candle(101)]

    client = SimpleNamespace(get_futures_candles=AsyncMock(side_effect=get_candles))
    first = MarketService(
        SimpleNamespace(get_instrument=AsyncMock(return_value=instrument())), gate_client=client
    )
    second = MarketService(
        SimpleNamespace(get_instrument=AsyncMock(return_value=instrument())), gate_client=client
    )
    owner = asyncio.create_task(
        first.sync_candles_from_provider("btc-usdt-perp", "1h", persist=False)
    )
    await entered.wait()
    joined = asyncio.create_task(
        second.sync_candles_from_provider("btc-usdt-perp", "1h", persist=False)
    )
    await asyncio.sleep(0)
    owner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await owner
    assert first_stopped.is_set()
    await asyncio.wait_for(second_started.wait(), 2)
    release.set()
    assert (await asyncio.wait_for(joined, 2))[0].close == 101
    assert calls == 2


@pytest.mark.asyncio
async def test_instrument_mapping_and_zero_time_are_part_of_the_cache_identity():
    source = {"symbol": "BTC_USDT"}
    repo = SimpleNamespace(
        get_instrument=AsyncMock(side_effect=lambda _: instrument(source["symbol"]))
    )

    async def get_candles(**kwargs):
        return [candle(100 if kwargs["contract"] == "BTC_USDT" else 200)]

    client = SimpleNamespace(get_futures_candles=AsyncMock(side_effect=get_candles))
    service = MarketService(repo, gate_client=client)
    assert (await service.sync_candles_from_provider("btc-usdt-perp", "1h", persist=False))[
        0
    ].close == 100
    source["symbol"] = "ETH_USDT"
    assert (await service.sync_candles_from_provider("btc-usdt-perp", "1h", persist=False))[
        0
    ].close == 200
    source["symbol"] = "BTC_USDT"
    assert (await service.sync_candles_from_provider("btc-usdt-perp", "1h", persist=False))[
        0
    ].close == 100
    assert client.get_futures_candles.await_count == 2
    await service.sync_candles_from_provider("btc-usdt-perp", "1h", from_ts=0, persist=False)
    assert client.get_futures_candles.await_count == 3


@pytest.mark.asyncio
async def test_provider_endpoint_is_part_of_cache_identity():
    repo = SimpleNamespace(get_instrument=AsyncMock(return_value=instrument()))
    a = SimpleNamespace(
        base_url="https://first.invalid", get_futures_candles=AsyncMock(return_value=[candle(100)])
    )
    b = SimpleNamespace(
        base_url="https://second.invalid", get_futures_candles=AsyncMock(return_value=[candle(200)])
    )
    assert (
        await MarketService(repo, gate_client=a).sync_candles_from_provider(
            "btc-usdt-perp", "1h", persist=False
        )
    )[0].close == 100
    assert (
        await MarketService(repo, gate_client=b).sync_candles_from_provider(
            "btc-usdt-perp", "1h", persist=False
        )
    )[0].close == 200
