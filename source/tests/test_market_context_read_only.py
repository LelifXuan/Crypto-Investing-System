"""A strategy writer must never await a child publishing a context dependency."""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.cache.shared_query_cache import shared_query_cache
from app.services.btc_derivatives.live_service import BtcDerivativesLiveService
from app.services.market_context import MarketContextBuilder


@pytest.mark.parametrize("state", ["fresh", "stale", "missing"])
async def test_published_context_reader_never_builds_or_enqueues(state):
    service = object.__new__(BtcDerivativesLiveService)
    dashboard = None if state == "missing" else SimpleNamespace(cache_state=None)
    service._read_published_dashboard = AsyncMock(return_value=(dashboard, state))
    service.dashboard = AsyncMock(side_effect=AssertionError("context may not rebuild"))
    service.enqueue_refresh = AsyncMock(side_effect=AssertionError("context may not enqueue"))
    result = await service.read_published_dashboard()
    assert result is dashboard
    if result:
        assert result.cache_state == state
    key = service._read_published_dashboard.call_args.args[0]
    assert "constant_maturity:60D" in key
    service.dashboard.assert_not_awaited()
    service.enqueue_refresh.assert_not_called()


@pytest.mark.parametrize("cache_state", ["fresh", "stale", "missing"])
async def test_writer_waiting_for_shared_context_does_not_enter_a_nested_writer(
    monkeypatch, cache_state
):
    await shared_query_cache.clear()
    writer_gate = asyncio.Lock()
    writes = []
    value = (
        None
        if cache_state == "missing"
        else SimpleNamespace(
            cache_state=cache_state,
            snapshot_state="live",
            data_timestamp=datetime.now(UTC),
            joint_analysis={"price_oi_state": "flat"},
            options={},
            hedge_context={},
        )
    )

    async def forbidden_dashboard(*, force=False):
        async with writer_gate:
            writes.append("dependency_publication")
        return value

    async def chip(*args):
        return {"availability_state": "ready", "components": {}}

    async def macro(*args):
        return SimpleNamespace(model_dump=lambda **kwargs: {"regime_key": "risk_on"})

    monkeypatch.setattr("app.services.market_context.ChipStructureService.analyze", chip)
    monkeypatch.setattr("app.services.market_context.MacroOverviewService.build_overview", macro)
    monkeypatch.setattr(
        "app.services.market_context.btc_derivatives_live_service.dashboard", forbidden_dashboard
    )
    reader = AsyncMock(return_value=value)
    monkeypatch.setattr(
        "app.services.market_context.btc_derivatives_live_service.read_published_dashboard", reader
    )
    try:
        async with writer_gate:
            result = await asyncio.wait_for(
                MarketContextBuilder(SimpleNamespace()).get_context("btc-usdt-perp", "4h"),
                timeout=1,
            )
        dependency = result.data_quality["dependencies"]["btc_derivatives"]
        assert dependency["cache_state"] == cache_state
        assert writes == []
        assert reader.await_count == 1
    finally:
        producers = list(shared_query_cache._inflight.values())
        for task in producers:
            task.cancel()
        await asyncio.gather(*producers, return_exceptions=True)
        await shared_query_cache.clear()
