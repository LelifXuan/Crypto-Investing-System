"""HTTP writes wait for the SQLite writer transaction, and reads remain live."""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import func, select

from app.api import dependencies
from app.api.dependencies import CurrentUser, get_current_user, get_db_writer_session
from app.core.config import settings
from app.core.db import DatabaseManager
from app.db.models.instrument import Instrument
from app.db.models.market import IndicatorRefreshPolicy, MarketCandle, MarketEvent, MarkPrice
from app.main import create_app


@pytest.fixture
async def owned_api(tmp_path, monkeypatch):
    monkeypatch.setattr(
        settings, "database_url", f"sqlite+aiosqlite:///{(tmp_path / 'test.db').as_posix()}"
    )
    manager = DatabaseManager()
    await manager.connect()
    await manager.create_schema()
    monkeypatch.setattr(dependencies, "db_manager", manager)
    app = create_app(enable_lifespan=False)
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="u", tenant_id="t", username="test", roles=["admin"], is_active=True
    )
    try:
        yield manager, app
    finally:
        await manager.disconnect()


def event_data(event_id):
    return {
        "event_id": event_id,
        "category": "news",
        "title": event_id,
        "source": "test",
        "reliability": "high",
        "ts_event": "2026-10-31T00:00:00Z",
    }


@pytest.mark.asyncio
async def test_event_write_waits_for_gate_while_published_read_continues(owned_api):
    manager, app = owned_api
    async with manager.writer_session() as session:
        session.add(
            MarketEvent(
                event_id="old",
                category="news",
                title="old",
                source="test",
                reliability="high",
                ts_event=datetime.now(UTC),
                payload_json={},
            )
        )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        async with manager.writer_session():
            read = await asyncio.wait_for(client.get("/api/v1/marketevents"), timeout=3)
            assert read.status_code == 200 and read.json()["items"][0]["event_id"] == "old"
            task = asyncio.create_task(client.post("/api/v1/market-events", json=event_data("new")))
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(asyncio.shield(task), timeout=0.5)
        result = await asyncio.wait_for(task, timeout=5)
        assert result.status_code == 200
    async with manager.session() as session:
        assert (await session.get(MarketEvent, "new")).title == "new"


@pytest.mark.asyncio
async def test_failed_event_write_rolls_back_and_releases_gate(owned_api):
    manager, app = owned_api
    payload = {**event_data("bad"), "instrument_ids": ["not-a-registered-instrument"]}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as client:
        result = await client.post("/api/v1/market-events", json=payload)
        assert result.status_code == 500
    async with manager.writer_session() as session:
        assert await session.get(MarketEvent, "bad") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["policy", "candle", "mark"])
async def test_other_direct_writes_wait_and_commit_once(owned_api, kind):
    manager, app = owned_api
    async with manager.writer_session() as session:
        session.add(
            Instrument(
                instrument_id="btc-usdt-perp",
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
    requests = {
        "policy": (
            "/api/v1/indicators/policies",
            {"instrument_id": "btc-usdt-perp", "timeframe": "1h"},
            IndicatorRefreshPolicy,
        ),
        "candle": (
            "/api/v1/market-prices/candles",
            {
                "instrument_id": "btc-usdt-perp",
                "timeframe": "1h",
                "ts_open": "2026-10-31T00:00:00Z",
                "open": "10",
                "high": "12",
                "low": "9",
                "close": "11",
                "volume": "1",
                "source": "test",
            },
            MarketCandle,
        ),
        "mark": (
            "/api/v1/market-prices/marks",
            {
                "instrument_id": "btc-usdt-perp",
                "mark_price": "11",
                "source": "test",
                "ts_event": "2026-10-31T00:00:00Z",
            },
            MarkPrice,
        ),
    }
    path, payload, model = requests[kind]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        async with manager.writer_session():
            task = asyncio.create_task(client.post(path, json=payload))
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(asyncio.shield(task), timeout=0.5)
        response = await asyncio.wait_for(task, timeout=5)
    assert response.status_code == 200, response.text
    async with manager.session() as session:
        assert await session.scalar(select(func.count()).select_from(model)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("auto", [False, True])
async def test_indicator_compatibility_calculation_uses_writer_only_when_requested(
    owned_api, monkeypatch, auto
):
    from app.api.v1.endpoints import indicators
    from app.services.indicators import IndicatorService

    manager, app = owned_api
    monkeypatch.setattr(indicators, "db_manager", manager)
    observed = []

    async def ensure(self, **kwargs):
        observed.append(
            (
                manager._write_lock.locked(),
                self.repository.session is manager._ambient_writer_session,
            )
        )
        assert kwargs["auto_calculate"] is auto
        return [], False

    monkeypatch.setattr(IndicatorService, "ensure_indicator_data", ensure)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(
            "/api/v1/indicators",
            params={
                "instrument_id": "btc-usdt-perp",
                "timeframe": "1h",
                "auto_calculate": str(auto).lower(),
            },
        )
    assert response.status_code == 200
    assert observed == [(auto, auto)]


def test_simple_mutations_declare_writer_boundary(owned_api):
    _, app = owned_api
    expected = {
        ("POST", "/api/v1/indicators/policies"),
        ("DELETE", "/api/v1/indicators/policies/{policy_id}"),
        ("POST", "/api/v1/market-events"),
        ("POST", "/api/v1/marketevents"),
        ("POST", "/api/v1/market-events/{event_id}/freeze"),
        ("POST", "/api/v1/market-events/{event_id}/unfreeze"),
        ("POST", "/api/v1/market-prices/marks"),
        ("POST", "/api/v1/market-prices/candles"),
        ("PATCH", "/api/v1/alerts/events/{alert_event_id}/status"),
        ("POST", "/api/v1/strategy/signals"),
        ("POST", "/api/v1/strategy/decision/snapshot"),
    }
    actual = set()
    for route in app.routes:
        for method in getattr(route, "methods", ()):
            key = (method, route.path)
            if key not in expected:
                continue
            assert any(
                item.call is get_db_writer_session for item in route.dependant.dependencies
            ), key
            actual.add(key)
    assert actual == expected
