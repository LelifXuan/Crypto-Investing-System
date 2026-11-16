"""Live candle reads fetch outside the gate and publish with revision checks."""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select

from app.api import dependencies
from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints import market_prices
from app.core.config import settings
from app.core.db import DatabaseManager
from app.db.models.instrument import Instrument
from app.db.models.market import MarketCandle
from app.integrations.gateio import GateIOPublicClient, GateMarketCandle
from app.main import create_app

IID = "btc-usdt-perp"
OPENED = datetime(2026, 10, 30, tzinfo=UTC)
SOURCE = "gateio:futures.candlesticks"


def candle(close):
    return GateMarketCandle(
        ts_open=OPENED,
        open=Decimal("10"),
        high=Decimal("30"),
        low=Decimal("9"),
        close=Decimal(str(close)),
        volume=Decimal("5"),
        source=SOURCE,
    )


@pytest.fixture
async def owned_api(tmp_path, monkeypatch):
    monkeypatch.setattr(
        settings, "database_url", f"sqlite+aiosqlite:///{(tmp_path / 'candles.db').as_posix()}"
    )
    monkeypatch.setattr(settings, "market_data_provider", "gateio")
    manager = DatabaseManager()
    await manager.connect()
    await manager.create_schema()
    monkeypatch.setattr(dependencies, "db_manager", manager)
    monkeypatch.setattr(market_prices, "db_manager", manager)
    async with manager.writer_session() as session:
        session.add(
            Instrument(
                instrument_id=IID,
                venue="GATEIO",
                symbol="BTC_USDT",
                asset_class="PERP",
                base_ccy="BTC",
                quote_ccy="USDT",
                settle_ccy="USDT",
                tick_size=Decimal("0.1"),
                lot_size=Decimal("0.001"),
                contract_multiplier=Decimal("1"),
                margin_model="NONE",
                metadata_json={},
            )
        )
    app = create_app(enable_lifespan=False)
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="u", tenant_id="t", username="test", roles=["admin"], is_active=True
    )
    try:
        yield manager, app
    finally:
        await manager.disconnect()


async def stored(manager):
    async with manager.session() as session:
        return (await session.scalars(select(MarketCandle))).all()


async def seed(manager, close):
    remote = candle(close)
    async with manager.writer_session() as session:
        session.add(
            MarketCandle(
                instrument_id=IID,
                timeframe="1h",
                ts_open=remote.ts_open,
                open=remote.open,
                high=remote.high,
                low=remote.low,
                close=remote.close,
                volume=remote.volume,
                source=remote.source,
            )
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/v1/market-prices/candles", "/api/v1/marketdata/candles"])
async def test_fetch_runs_while_writer_is_busy_then_publishes_once(owned_api, monkeypatch, path):
    manager, app = owned_api
    fetched = asyncio.Event()

    async def provider(*args, **kwargs):
        fetched.set()
        return [candle(11)]

    monkeypatch.setattr(GateIOPublicClient, "get_futures_candles", provider)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        async with manager.writer_session():
            task = asyncio.create_task(
                client.get(
                    path, params={"instrument_id": IID, "timeframe": "1h", "prefer_live": "true"}
                )
            )
            await asyncio.wait_for(fetched.wait(), timeout=3)
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(asyncio.shield(task), timeout=0.2)
        response = await asyncio.wait_for(task, timeout=5)
    assert response.status_code == 200, response.text
    assert response.headers["x-market-data-status"] == "fresh"
    assert [row.close for row in await stored(manager)] == [Decimal("11")]


@pytest.mark.asyncio
async def test_concurrent_update_is_not_overwritten(owned_api, monkeypatch):
    manager, app = owned_api
    await seed(manager, 10)
    entered, resume = asyncio.Event(), asyncio.Event()

    async def provider(*args, **kwargs):
        entered.set()
        await resume.wait()
        return [candle(11)]

    monkeypatch.setattr(GateIOPublicClient, "get_futures_candles", provider)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        task = asyncio.create_task(
            client.get(
                "/api/v1/marketdata/candles",
                params={"instrument_id": IID, "timeframe": "1h", "prefer_live": "true"},
            )
        )
        await asyncio.wait_for(entered.wait(), timeout=3)
        async with manager.writer_session() as writer:
            row = await writer.scalar(select(MarketCandle))
            row.close = Decimal("20")
        resume.set()
        response = await asyncio.wait_for(task, timeout=5)
    assert response.status_code == 200, response.text
    assert response.headers["x-market-data-status"] == "stale"
    assert response.headers["x-market-data-reason"] == "concurrent_update"
    assert Decimal(response.json()["candles"][0]["close"]) == Decimal("20")
    assert [row.close for row in await stored(manager)] == [Decimal("20")]


@pytest.mark.asyncio
@pytest.mark.parametrize("has_previous", [True, False])
async def test_provider_failure_preserves_retained_or_reports_unavailable(
    owned_api, monkeypatch, has_previous
):
    manager, app = owned_api
    if has_previous:
        await seed(manager, 10)

    async def provider(*args, **kwargs):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(GateIOPublicClient, "get_futures_candles", provider)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(
            "/api/v1/marketdata/candles",
            params={"instrument_id": IID, "timeframe": "1h", "prefer_live": "true"},
        )
    if has_previous:
        assert response.status_code == 200
        assert response.headers["x-market-data-status"] == "stale"
        assert response.headers["x-market-data-reason"] == "provider_unavailable"
        assert Decimal(response.json()["candles"][0]["close"]) == Decimal("10")
    else:
        assert response.status_code == 503
        assert response.json()["detail"] == "live_candles_provider_unavailable"


@pytest.mark.asyncio
async def test_mapping_change_does_not_publish_old_symbol(owned_api, monkeypatch):
    manager, app = owned_api
    entered, resume = asyncio.Event(), asyncio.Event()

    async def provider(*args, **kwargs):
        entered.set()
        await resume.wait()
        return [candle(11)]

    monkeypatch.setattr(GateIOPublicClient, "get_futures_candles", provider)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        task = asyncio.create_task(
            client.get(
                "/api/v1/market-prices/candles",
                params={"instrument_id": IID, "timeframe": "1h", "prefer_live": "true"},
            )
        )
        await asyncio.wait_for(entered.wait(), timeout=3)
        async with manager.writer_session() as writer:
            instrument = await writer.get(Instrument, IID)
            instrument.symbol = "OTHER_USDT"
        resume.set()
        response = await asyncio.wait_for(task, timeout=5)
    assert response.status_code == 503
    assert response.json()["detail"] == "live_candles_instrument_mapping_changed"
    assert await stored(manager) == []


@pytest.mark.asyncio
async def test_retries_do_not_reuse_a_previously_fetched_response(owned_api, monkeypatch):
    manager, app = owned_api
    calls = []

    async def provider(*args, **kwargs):
        calls.append(True)
        return [candle(10 + len(calls))]

    monkeypatch.setattr(GateIOPublicClient, "get_futures_candles", provider)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        params = {"instrument_id": IID, "timeframe": "1h", "prefer_live": "true"}
        first = await client.get("/api/v1/marketdata/candles", params=params)
        second = await client.get("/api/v1/marketdata/candles", params=params)
    assert first.status_code == second.status_code == 200
    assert len(calls) == 2
    assert [row.close for row in await stored(manager)] == [Decimal("12")]


def test_openapi_describes_freshness_and_unavailability(owned_api):
    _, app = owned_api
    for path in ("/api/v1/market-prices/candles", "/api/v1/marketdata/candles"):
        responses = app.openapi()["paths"][path]["get"]["responses"]
        assert "X-Market-Data-Status" in responses["200"]["headers"]
        assert "503" in responses
