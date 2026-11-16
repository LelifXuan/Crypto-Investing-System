"""Recover the retained stash's live-price/LKG intent against the current contract."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from test_market_service_fallback import DummyGateClient, DummyRepoWithInstrument

from app.cache.market_cache import market_cache
from app.core.config import settings
from app.db.models.market import MarkPrice
from app.services.market import MarketService


@pytest.mark.asyncio
async def test_stale_ws_does_not_suppress_live_rest(monkeypatch):
    monkeypatch.setattr(settings, "market_stream_prefer_ws_cache", True)
    monkeypatch.setattr(settings, "market_data_provider", "gateio")
    await market_cache.clear()
    old = datetime.now(UTC) - timedelta(days=6)
    await market_cache.set_mark(
        "btc-usdt-perp",
        {"mark_price": "77.21", "source": "ws:disconnected", "ts_event": old.isoformat()},
    )
    repo = DummyRepoWithInstrument()
    try:
        started = datetime.now(UTC)
        mark = await MarketService(repo, gate_client=DummyGateClient()).get_best_mark(
            "btc-usdt-perp", persist_live=False
        )
        finished = datetime.now(UTC)
        assert mark.mark_price == Decimal("68100")
        assert started <= mark.ts_event <= finished
        assert repo.latest is None
    finally:
        await market_cache.clear()


@pytest.mark.asyncio
async def test_failed_source_keeps_newest_persisted_lkg_and_its_original_time(monkeypatch):
    monkeypatch.setattr(settings, "market_stream_prefer_ws_cache", True)
    monkeypatch.setattr(settings, "market_data_provider", "gateio")
    await market_cache.clear()
    now = datetime.now(UTC)
    stored = MarkPrice(mark_price=Decimal("90"), ts_event=now - timedelta(days=1))
    await market_cache.set_mark(
        "btc-usdt-perp",
        {
            "mark_price": "77.21",
            "source": "ws:disconnected",
            "ts_event": (now - timedelta(days=6)).isoformat(),
        },
    )

    class Down(DummyGateClient):
        async def get_futures_contract(self, settle, symbol):
            raise RuntimeError("source unavailable")

    try:
        mark = await MarketService(
            DummyRepoWithInstrument(latest=stored), gate_client=Down()
        ).get_best_mark("btc-usdt-perp", persist_live=False)
        assert mark is stored
        assert mark.ts_event == now - timedelta(days=1)
    finally:
        await market_cache.clear()
