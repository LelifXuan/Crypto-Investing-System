"""Cold analysis reads track a real queued worker through publication and reread."""

import asyncio
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from test_precompute import precompute_db as precompute_db

from app.api.dependencies import CurrentUser, get_current_user, get_db_session
from app.api.v1.endpoints import analysis
from app.cache.shared_query_cache import shared_query_cache
from app.core.config import settings
from app.core.db import db_manager
from app.core.timeframes import bucket_limit
from app.db.models.instrument import Instrument
from app.db.models.market import MarketCandle
from app.integrations.gateio import GateIOPublicClient, GateMarketCandle
from app.main import create_app
from app.repositories.market_repository import MarketRepository
from app.schemas.market import PrecomputeHintRequest
from app.services.analysis_bundle import AnalysisBundleService, limit_for_view_window
from app.services.analysis_reference_contract import AnalysisInputUnavailable
from app.services.market import MarketService
from app.services.precompute import PrecomputeService
from app.workers import precompute_worker as module


@pytest.mark.asyncio
async def test_analysis_refresh_does_not_publish_cached_pre_revision_candles(
    precompute_db, monkeypatch
):
    await shared_query_cache.clear()
    monkeypatch.setattr(settings, "shared_query_cache_seconds", 60)
    at = datetime(2024, 1, 1, tzinfo=UTC)
    current_close = Decimal("100")
    calls = 0
    provider_failed = False

    async def provider(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        if provider_failed:
            raise httpx.ConnectError("source unavailable")
        return [
            GateMarketCandle(
                ts_open=at,
                open=Decimal("100"),
                high=Decimal("105"),
                low=Decimal("99"),
                close=current_close,
                volume=Decimal("10"),
                source="fixture:gate-candles",
            )
        ]

    monkeypatch.setattr(GateIOPublicClient, "get_futures_candles", provider)
    try:
        # A shared response exists before the local candle is independently updated.
        async with db_manager.session() as session:
            market = MarketService(MarketRepository(session))
            try:
                await market.sync_candles_from_provider(
                    "btc-usdt-perp",
                    "4h",
                    limit=bucket_limit(limit_for_view_window("4h", "default") + 1),
                    persist=False,
                )
            finally:
                await market.gate_client.aclose()
        async with db_manager.writer_session() as session:
            await MarketRepository(session).upsert_candles(
                [
                    MarketCandle(
                        instrument_id="btc-usdt-perp",
                        timeframe="4h",
                        ts_open=at,
                        open=Decimal("100"),
                        high=Decimal("105"),
                        low=Decimal("99"),
                        close=Decimal("101"),
                        volume=Decimal("10"),
                        source="fixture:gate-candles",
                    )
                ]
            )
        current_close = Decimal("102")
        async with db_manager.session() as session:
            prepared = await AnalysisBundleService(MarketRepository(session)).prepare_inputs(
                "btc-usdt-perp", "4h"
            )
        async with db_manager.writer_session() as session:
            await AnalysisBundleService(MarketRepository(session))._apply_prepared_inputs(prepared)
        async with db_manager.session() as session:
            rows = await MarketRepository(session).list_candles("btc-usdt-perp", "4h")
        assert len(rows) == 1 and rows[0].close == Decimal("102")
        assert calls == 2
        # A failed new acquisition must not reuse the older shared response
        # as a successful update or change the last committed candle.
        provider_failed = True
        with pytest.raises(AnalysisInputUnavailable, match="provider_refresh_unavailable"):
            async with db_manager.session() as session:
                await AnalysisBundleService(MarketRepository(session)).prepare_inputs(
                    "btc-usdt-perp", "4h"
                )
        async with db_manager.session() as session:
            rows = await MarketRepository(session).list_candles("btc-usdt-perp", "4h")
        assert calls == 3 and len(rows) == 1 and rows[0].close == Decimal("102")
    finally:
        await shared_query_cache.clear()


@pytest.mark.asyncio
async def test_analysis_does_not_publish_candles_when_instrument_mapping_changes(
    precompute_db, monkeypatch
):
    await shared_query_cache.clear()
    started, release = asyncio.Event(), asyncio.Event()

    async def provider(*_args, **_kwargs):
        started.set()
        await release.wait()
        return [
            GateMarketCandle(
                ts_open=datetime(2024, 1, 1, tzinfo=UTC),
                open=Decimal("100"),
                high=Decimal("105"),
                low=Decimal("99"),
                close=Decimal("102"),
                volume=Decimal("10"),
                source="fixture:gate-candles",
            )
        ]

    monkeypatch.setattr(GateIOPublicClient, "get_futures_candles", provider)

    async def prepare():
        async with db_manager.session() as session:
            return await AnalysisBundleService(MarketRepository(session)).prepare_inputs(
                "btc-usdt-perp", "4h"
            )

    pending = asyncio.create_task(prepare())
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        async with db_manager.writer_session() as session:
            instrument = await session.get(Instrument, "btc-usdt-perp")
            instrument.metadata_json = {
                "gateio": {"product_type": "futures", "contract": "ETH_USDT", "settle": "usdt"}
            }
        release.set()
        prepared = await asyncio.wait_for(pending, timeout=5)
        with pytest.raises(AnalysisInputUnavailable, match="instrument_mapping_changed"):
            async with db_manager.writer_session() as session:
                await AnalysisBundleService(MarketRepository(session))._apply_prepared_inputs(
                    prepared
                )
        async with db_manager.session() as session:
            assert not await MarketRepository(session).list_candles("btc-usdt-perp", "4h")
    finally:
        release.set()
        if not pending.done():
            pending.cancel()
            with suppress(asyncio.CancelledError):
                await pending
        await shared_query_cache.clear()


@pytest.mark.asyncio
async def test_cold_analysis_is_queued_published_and_reread(precompute_db, monkeypatch):
    await shared_query_cache.clear()
    service = PrecomputeService()
    monkeypatch.setattr(service, "_cpu_is_idle", lambda: True)
    monkeypatch.setattr(settings, "precompute_enabled", True)
    monkeypatch.setattr(module, "precompute_service", service)
    monkeypatch.setattr(analysis, "precompute_service", service)
    now = datetime.now(UTC)
    boundary = datetime.fromtimestamp(int(now.timestamp()) // 14400 * 14400, tz=UTC)
    candles = [
        GateMarketCandle(
            ts_open=boundary - timedelta(hours=4 * (150 - i)),
            open=Decimal("100") + i,
            high=Decimal("102") + i,
            low=Decimal("99") + i,
            close=Decimal("101") + i,
            volume=Decimal("10"),
            source="fixture:gate-candles",
        )
        for i in range(150)
    ]

    async def provider(*_args, **_kwargs):
        return candles

    monkeypatch.setattr(GateIOPublicClient, "get_futures_candles", provider)
    try:
        async with db_manager.session() as session:
            cold = await analysis.get_analysis_bundle(
                "btc-usdt-perp", "4h", "default", session, None
            )
        assert cold.publication_id is None and cold.refresh_task_key
        assert (await service.task_status(cold.refresh_task_key)).status == "queued"
        worker = module.PrecomputeWorker()
        assert await service.process_next(
            None, run_task=worker._run_task, save_failure=worker._save_failure
        )
        assert (await service.task_status(cold.refresh_task_key)).status == "completed"
        async with db_manager.session() as session:
            published = await analysis.get_analysis_bundle(
                "btc-usdt-perp", "4h", "default", session, None
            )
        assert published.publication_id and published.publication_id != cold.publication_id
        assert published.candles and published.core_indicator_series
    finally:
        await shared_query_cache.clear()


@pytest.mark.asyncio
async def test_analysis_provider_wait_does_not_hold_global_writer(precompute_db, monkeypatch):
    await shared_query_cache.clear()
    service = PrecomputeService()
    monkeypatch.setattr(service, "_cpu_is_idle", lambda: True)
    monkeypatch.setattr(settings, "precompute_enabled", True)
    monkeypatch.setattr(module, "precompute_service", service)
    started, release = asyncio.Event(), asyncio.Event()

    async def slow_provider(*_args, **_kwargs):
        started.set()
        await release.wait()
        return []

    monkeypatch.setattr(GateIOPublicClient, "get_futures_candles", slow_provider)
    await service.enqueue_hint(
        PrecomputeHintRequest(
            current_page="market-analysis",
            instrument_id="btc-usdt-perp",
            timeframe="4h",
            candidates=["analysis"],
            reason="test",
            priority=2,
        )
    )
    worker = module.PrecomputeWorker()
    running = asyncio.create_task(
        service.process_next(None, run_task=worker._run_task, save_failure=worker._save_failure)
    )
    try:
        await asyncio.wait_for(started.wait(), timeout=5)

        async def other_write():
            async with db_manager.writer_session() as session:
                await MarketRepository(session).upsert_page_snapshot_cache(
                    cache_key="unrelated", page_type="test", status="ready", payload_json={"ok": 1}
                )

        await asyncio.wait_for(other_write(), timeout=3)
    finally:
        release.set()
        running.cancel()
        with suppress(asyncio.CancelledError):
            await running
        await shared_query_cache.clear()


@pytest.mark.asyncio
async def test_analysis_does_not_overwrite_candle_updated_during_acquisition(
    precompute_db, monkeypatch
):
    await shared_query_cache.clear()
    service = PrecomputeService()
    monkeypatch.setattr(service, "_cpu_is_idle", lambda: True)
    monkeypatch.setattr(settings, "precompute_enabled", True)
    monkeypatch.setattr(module, "precompute_service", service)
    now = datetime.now(UTC)
    at = datetime.fromtimestamp(int(now.timestamp()) // 14400 * 14400 - 14400, tz=UTC)
    row = GateMarketCandle(
        ts_open=at,
        open=Decimal("100"),
        high=Decimal("102"),
        low=Decimal("99"),
        close=Decimal("100"),
        volume=Decimal("10"),
        source="fixture:gate-candles",
    )

    def db_candle(close):
        return MarketCandle(
            instrument_id="btc-usdt-perp",
            timeframe="4h",
            ts_open=at,
            open=Decimal("100"),
            high=Decimal("102"),
            low=Decimal("99"),
            close=close,
            volume=Decimal("10"),
            source=row.source,
        )

    async with db_manager.writer_session() as session:
        await MarketRepository(session).upsert_candles([db_candle(Decimal("100"))])
    started, release = asyncio.Event(), asyncio.Event()

    async def slow_provider(*_args, **_kwargs):
        started.set()
        await release.wait()
        return [row]

    monkeypatch.setattr(GateIOPublicClient, "get_futures_candles", slow_provider)
    receipt = await service.enqueue_hint(
        PrecomputeHintRequest(
            current_page="market-analysis",
            instrument_id="btc-usdt-perp",
            timeframe="4h",
            candidates=["analysis"],
            reason="test",
            priority=2,
        )
    )
    worker = module.PrecomputeWorker()
    running = asyncio.create_task(
        service.process_next(None, run_task=worker._run_task, save_failure=worker._save_failure)
    )
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        async with db_manager.writer_session() as session:
            await MarketRepository(session).upsert_candles([db_candle(Decimal("101"))])
        release.set()
        assert not await asyncio.wait_for(running, timeout=10)
        state = await service.task_status(receipt.queued_keys[0])
        assert state.status == "error" and "candles_changed_during_refresh" in state.last_error
        async with db_manager.session() as session:
            rows = await MarketRepository(session).list_candles("btc-usdt-perp", "4h")
            assert len(rows) == 1 and rows[0].close == Decimal("101")
    finally:
        release.set()
        if not running.done():
            running.cancel()
            with suppress(asyncio.CancelledError):
                await running
        await shared_query_cache.clear()


@pytest.mark.asyncio
async def test_manual_refresh_http_releases_writer_while_provider_waits(precompute_db, monkeypatch):
    await shared_query_cache.clear()
    monkeypatch.setattr(analysis, "db_manager", db_manager)
    started, release = asyncio.Event(), asyncio.Event()

    async def slow_provider(*_args, **_kwargs):
        started.set()
        await release.wait()
        return []

    monkeypatch.setattr(GateIOPublicClient, "get_futures_candles", slow_provider)
    app = create_app(enable_lifespan=False)

    async def session_override():
        async with db_manager.session() as session:
            yield session

    app.dependency_overrides[get_db_session] = session_override
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="u", tenant_id="t", username="analyst", roles=["analyst"], is_active=True
    )
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            request = asyncio.create_task(
                client.post(
                    "/api/v1/analysis/refresh",
                    params={"instrument_id": "btc-usdt-perp", "timeframe": "4h"},
                )
            )
            try:
                await asyncio.wait_for(started.wait(), timeout=5)

                async def other_write():
                    async with db_manager.writer_session() as session:
                        await MarketRepository(session).upsert_page_snapshot_cache(
                            cache_key="manual-refresh-parallel",
                            page_type="test",
                            status="ready",
                            payload_json={"ok": 1},
                        )

                await asyncio.wait_for(other_write(), timeout=3)
                release.set()
                response = await asyncio.wait_for(request, timeout=10)
                assert response.status_code == 503
                assert response.json()["code"] == "provider_refresh_unavailable"
            finally:
                release.set()
                if not request.done():
                    request.cancel()
                    with suppress(asyncio.CancelledError):
                        await request
    finally:
        await shared_query_cache.clear()


@pytest.mark.asyncio
async def test_manual_refresh_http_publishes_closed_data(precompute_db, monkeypatch):
    await shared_query_cache.clear()
    monkeypatch.setattr(analysis, "db_manager", db_manager)
    boundary = datetime.fromtimestamp(int(datetime.now(UTC).timestamp()) // 14400 * 14400, tz=UTC)
    candles = [
        GateMarketCandle(
            ts_open=boundary - timedelta(hours=4 * (100 - i)),
            open=Decimal("100") + i,
            high=Decimal("102") + i,
            low=Decimal("99") + i,
            close=Decimal("101") + i,
            volume=Decimal("10"),
            source="fixture:gate-candles",
        )
        for i in range(100)
    ]

    async def provider(*_args, **_kwargs):
        return candles

    monkeypatch.setattr(GateIOPublicClient, "get_futures_candles", provider)
    app = create_app(enable_lifespan=False)

    async def session_override():
        async with db_manager.session() as session:
            yield session

    app.dependency_overrides[get_db_session] = session_override
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="u", tenant_id="t", username="analyst", roles=["analyst"], is_active=True
    )
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/api/v1/analysis/refresh",
                params={"instrument_id": "btc-usdt-perp", "timeframe": "4h"},
            )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["publication_id"] and body["candles"] and body["core_indicator_series"]
        assert body["refreshed"] is True
    finally:
        await shared_query_cache.clear()
