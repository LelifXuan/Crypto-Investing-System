"""A failed database session must not be treated as a failed data source."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.exc import OperationalError

from app.services.chip_structure import ChipStructureService
from app.services.final_decision import FinalDecisionService
from app.services.macro.market_quotes import MacroMarketQuotes
from app.services.market_context import MarketContextBuilder
from app.services.market_data_bundle import MarketDataBundleService
from app.services.strategy_unified.data_loader import UnifiedDataLoader
from app.services.strategy_unified.opportunity_scanner import OpportunityScanner
from app.services.structure.snapshot_service import StructureSnapshotService


def sql_error():
    return OperationalError("test", {}, RuntimeError("isolated database failure"))


@pytest.mark.asyncio
async def test_scan_does_not_reuse_a_failed_database_session():
    read = AsyncMock(side_effect=sql_error())
    with pytest.raises(OperationalError):
        await OpportunityScanner(SimpleNamespace(get_page_snapshot_cache=read)).scan_published(
            ["btc-usdt-perp", "eth-usdt-perp"], {}
        )
    assert read.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("first", [True, False])
async def test_macro_quotes_propagates_database_errors_without_reusing_session(first):
    repo = SimpleNamespace(
        latest_observation=AsyncMock(return_value=None), list_candles=AsyncMock(return_value=[])
    )
    (repo.latest_observation if first else repo.list_candles).side_effect = sql_error()
    with pytest.raises(OperationalError):
        await MacroMarketQuotes(repo).read()
    if first:
        repo.list_candles.assert_not_awaited()


@pytest.mark.asyncio
async def test_market_bundle_propagates_database_error_without_publishing_empty_cache():
    repo = SimpleNamespace(
        get_computed_dataset_cache=AsyncMock(return_value=None),
        list_candles=AsyncMock(return_value=[]),
        upsert_computed_dataset_cache=AsyncMock(),
    )
    service = MarketDataBundleService(repo)
    service.market_service.sync_candles_from_provider = AsyncMock(side_effect=sql_error())
    with pytest.raises(OperationalError):
        await service.get_bundle("btc-usdt-perp", "1h", 50, refresh=True)
    repo.list_candles.assert_not_awaited()
    repo.upsert_computed_dataset_cache.assert_not_awaited()


@pytest.mark.asyncio
async def test_final_decision_does_not_mask_poisoned_context_session(monkeypatch):
    monkeypatch.setattr(
        "app.services.final_decision.MarketContextBuilder.get_context",
        AsyncMock(side_effect=sql_error()),
    )
    with pytest.raises(OperationalError):
        await FinalDecisionService(object())._market_context("btc-usdt-perp", "1d")


@pytest.mark.asyncio
async def test_unified_loader_does_not_convert_database_error_into_missing_bundle():
    loader = UnifiedDataLoader(object())
    loader.strategy_service = SimpleNamespace(get_bundle=AsyncMock(side_effect=sql_error()))
    with pytest.raises(OperationalError):
        await loader._load_bundle("btc-usdt-perp", "1d", {}, force=False)


@pytest.mark.asyncio
async def test_unified_loader_stops_other_horizons_after_a_database_error():
    loader = UnifiedDataLoader(object())
    context = AsyncMock(side_effect=sql_error())
    bundle = AsyncMock()
    loader.context_builder = SimpleNamespace(get_context=context)
    loader.strategy_service = SimpleNamespace(get_bundle=bundle)
    with pytest.raises(OperationalError):
        await loader.load("btc-usdt-perp")
    assert context.await_count == 1
    bundle.assert_not_awaited()


@pytest.mark.asyncio
async def test_market_context_does_not_reuse_failed_analysis_session(monkeypatch):
    from app.services import market_context

    async def uncached(_key, _ttl, producer):
        return await producer()

    monkeypatch.setattr(market_context.shared_query_cache, "get_or_set", uncached)
    chip = AsyncMock()
    monkeypatch.setattr(market_context.ChipStructureService, "analyze", chip)
    repo = SimpleNamespace(get_page_snapshot_cache=AsyncMock(side_effect=sql_error()))
    with pytest.raises(OperationalError):
        await MarketContextBuilder(repo).get_context("btc-usdt-perp", "1d")
    chip.assert_not_awaited()


@pytest.mark.asyncio
async def test_chip_structure_does_not_fallback_to_candles_after_database_error(monkeypatch):
    from app.services.chip_structure import StructureSnapshotService

    monkeypatch.setattr(StructureSnapshotService, "get_bundle", AsyncMock(side_effect=sql_error()))
    service = ChipStructureService(object())
    fallback = AsyncMock()
    service._load_candles = fallback
    with pytest.raises(OperationalError):
        await service.analyze("btc-usdt-perp", "1d")
    fallback.assert_not_awaited()


@pytest.mark.asyncio
async def test_chip_candle_read_does_not_swallow_database_errors():
    service = ChipStructureService(object())
    service.market_data.get_bundle = AsyncMock(side_effect=sql_error())
    with pytest.raises(OperationalError):
        await service._load_candles("btc-usdt-perp", "1d")


@pytest.mark.asyncio
async def test_structure_refresh_does_not_reuse_failed_session_for_fallback():
    repo = SimpleNamespace(list_candles=AsyncMock())
    service = StructureSnapshotService(repo)
    service.market_data.get_bundle = AsyncMock(side_effect=sql_error())
    with pytest.raises(OperationalError):
        await service._load_candles("btc-usdt-perp", "1d", 50, force_refresh=True)
    repo.list_candles.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["list_events", "list_alerts"])
async def test_structure_lists_propagate_database_errors(method):
    service = StructureSnapshotService(object())
    service.get_bundle = AsyncMock(side_effect=sql_error())
    with pytest.raises(OperationalError):
        await getattr(service, method)("btc-usdt-perp", "1d")


@pytest.mark.asyncio
async def test_cancelled_unified_loader_drains_waiting_horizons():
    loader = UnifiedDataLoader(object())
    entered, cancelled, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def context(*args, **kwargs):
        entered.set()
        try:
            await release.wait()
        finally:
            cancelled.set()

    loader.context_builder = SimpleNamespace(get_context=AsyncMock(side_effect=context))
    loader.strategy_service = SimpleNamespace(get_bundle=AsyncMock())
    task = asyncio.create_task(loader.load("btc-usdt-perp"))
    await asyncio.wait_for(entered.wait(), timeout=3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled.is_set()
    assert loader.context_builder.get_context.await_count == 1
    loader.strategy_service.get_bundle.assert_not_awaited()
