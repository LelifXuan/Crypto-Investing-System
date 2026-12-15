"""Default research gets publication time without unrelated legacy network work."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import select
from test_research_price import candle, history
from test_research_publication import Client
from test_research_publication import publisher as publisher

from app.core.config import settings
from app.db.models.market import PageSnapshotCache
from app.repositories.market_repository import MarketRepository
from app.schemas.research import ResearchSeries


async def test_expiry_maintenance_preserves_head_provenance_and_incremental_refresh(publisher):
    series = ResearchSeries(asset="BTC", timeframe="4h")
    client = Client(publisher, history([candle(i) for i in range(200)]))
    await publisher.refresh(series, client=client)
    previous, meta = await publisher.read(series)
    expired = datetime.now(timezone.utc) - timedelta(seconds=1)
    async with publisher.database.writer_session() as session:
        head = await session.scalar(select(PageSnapshotCache))
        head.expires_at = expired
        session.add(
            PageSnapshotCache(cache_key="old-reference", page_type="analysis", expires_at=expired)
        )
    async with publisher.database.writer_session() as session:
        assert await MarketRepository(session).delete_expired_page_snapshot_cache() == 1
    retained, metadata = await publisher.read(series)
    assert retained == previous and metadata["last_full_refresh_at"] == meta["last_full_refresh_at"]
    assert datetime.fromisoformat(metadata["expires_at"]) <= datetime.now(timezone.utc)
    await publisher.refresh(series, client=client)
    assert client.limits == [5000, 300]


@pytest.mark.parametrize("profile,legacy", [("desktop_light", False), ("desktop_full", True)])
def test_default_keeps_reference_jobs_but_full_owns_legacy_scheduler(monkeypatch, profile, legacy):
    from app.main import _should_start_worker

    monkeypatch.setattr(settings, "worker_profile", profile)
    assert _should_start_worker("indicator_monitor") is legacy
    assert _should_start_worker("precompute")
    if not legacy:
        assert not _should_start_worker("event_bus") and not _should_start_worker("market_stream")


async def test_light_cold_start_research_jobs_share_visible_dedupe_without_legacy_warmup(
    monkeypatch,
):
    import app.api.v1.endpoints.research as endpoint
    import app.main as main
    import app.services.refresh_jobs as refresh

    @asynccontextmanager
    async def session():
        yield None

    database = SimpleNamespace(connect=AsyncMock(), disconnect=AsyncMock(), writer_session=session)
    repository = SimpleNamespace(
        list_instruments=AsyncMock(return_value=[SimpleNamespace(instrument_id="btc-usdt-perp")]),
        list_candles=AsyncMock(return_value=[]),
    )
    started = []

    class Worker:
        def __init__(self, name):
            self.name = name

        async def start(self):
            started.append(self.name)

        async def stop(self):
            pass

    # The production getter is shared with REST, rather than constructing an
    # independent publication queue that could duplicate browser refresh jobs.
    workbench = SimpleNamespace(refresh=Mock())
    monkeypatch.setattr(endpoint, "get_research_workbench", lambda: workbench)
    monkeypatch.setattr(main, "db_manager", database)
    ensure_stocks = AsyncMock()
    monkeypatch.setattr(main, "ensure_us_stock_references", ensure_stocks)
    monkeypatch.setattr(main, "MarketRepository", lambda _: repository)
    monkeypatch.setattr(main, "bootstrap_runtime_environment", lambda: None)
    monkeypatch.setattr(main, "init_network", lambda: None)
    legacy = AsyncMock(side_effect=AssertionError("legacy work stole startup"))
    monkeypatch.setattr(main, "_enqueue_strategy_critical_warmup", legacy)
    monkeypatch.setattr(main, "warm_local_market_data", legacy)
    monkeypatch.setattr(main, "_load_worker", Worker)
    monkeypatch.setattr(refresh.refresh_job_service, "shutdown", AsyncMock())
    for key, value in {
        "worker_profile": "desktop_light",
        "auto_create_schema": False,
        "precompute_enabled": False,
        "local_auto_bootstrap_enabled": True,
        "local_bootstrap_warmup_enabled": True,
        "local_bootstrap_warmup_all_instruments": False,
        "research_external_reads_enabled": True,
        "coinglass_api_key": SecretStr("unit-test-credential"),
        "research_coinglass_worker_enabled": True,
    }.items():
        monkeypatch.setattr(settings, key, value)
    async with main.lifespan(FastAPI()):
        await asyncio.sleep(0)
        assert set(started) == {
            "research_public",
            "research_coinglass",
            "precompute",
            "market_events_feed",
            "market_event_translation",
            # J1 (C67)：判断后台追踪必须在默认 desktop_light 下运行，
            # 否则"关掉页面就不再追踪"的合同要求无法满足。
            "trading_judgment_tracker",
        }
        series = [call.args[0] for call in workbench.refresh.call_args_list]
        assert len(series) == len({s.key for s in series}) == 8
        assert {s.asset for s in series} == {"BTC", "ETH", "HYPE", "OKB"}
        assert {s.product for s in series} == {"SPOT"}
        assert {s.timeframe for s in series} == {"1d", "4h"}
    legacy.assert_not_awaited()
    ensure_stocks.assert_awaited_once_with(database)
    database.disconnect.assert_awaited_once()


@pytest.mark.parametrize("profile", ["desktop_light", "desktop_full"])
async def test_legacy_periodic_producer_is_full_only_and_explicit_queue_still_runs(
    monkeypatch, profile
):
    import app.workers.precompute_worker as module

    @asynccontextmanager
    async def session():
        yield None

    worker = module.PrecomputeWorker()
    calls = []

    async def explicit(_, **_callbacks):
        calls.append("explicit")
        worker._stopping.set()
        return True

    monkeypatch.setattr(settings, "worker_profile", profile)
    monkeypatch.setattr(module, "db_manager", SimpleNamespace(writer_session=session))
    monkeypatch.setattr(module, "MarketRepository", lambda _: None)
    monkeypatch.setattr(module.precompute_service, "process_next", explicit)
    monkeypatch.setattr(module.StorageMaintenanceService, "run", AsyncMock())
    monkeypatch.setattr(worker, "_enqueue_periodic_refresh", AsyncMock())
    # Advance monotonically through all three timer thresholds in this one tick.
    counter = iter([0, 0, 0, 100, 100, 100, 100, 100, 100, 100, 100])
    monkeypatch.setattr(module.time, "monotonic", lambda: next(counter, 100))
    await worker._run_loop()
    assert calls == ["explicit"]
    assert worker._enqueue_periodic_refresh.await_count == (3 if profile == "desktop_full" else 0)


async def test_retired_catalog_identity_is_not_a_periodic_refresh_target(monkeypatch):
    from app.workers import precompute_worker as module
    from app.workers.indicator_monitor import IndicatorMonitorWorker

    repository = SimpleNamespace(
        list_instruments=AsyncMock(
            return_value=[
                SimpleNamespace(instrument_id="bnb-usdt-perp"),
                SimpleNamespace(instrument_id="btc-usdt-perp"),
            ]
        ),
        list_indicator_observations=AsyncMock(return_value=[]),
    )
    enqueue = AsyncMock()
    monkeypatch.setattr(module.precompute_service, "enqueue_hint", enqueue)
    await module.PrecomputeWorker()._enqueue_periodic_refresh(
        repository, (("analysis", ["analysis"], ("1d",)),)
    )
    ids = [call.args[0].instrument_id for call in enqueue.await_args_list]
    assert "btc-usdt-perp" in ids and "bnb-usdt-perp" not in ids
    stale = await IndicatorMonitorWorker._stale_instruments(repository, datetime.now(timezone.utc))
    assert stale == ["btc-usdt-perp"]
    repository.list_indicator_observations.assert_awaited_once()


async def test_desktop_startup_targets_every_reference_scope(monkeypatch):
    from app import main
    from app.api.v1.endpoints import trading_workspace
    from app.services.btc_derivatives.live_service import btc_derivatives_live_service

    monkeypatch.setattr(settings, "worker_profile", "desktop_light")
    monkeypatch.setattr(settings, "btc_derivatives_live_enabled", True)
    enqueue = AsyncMock()
    monkeypatch.setattr(main.precompute_service, "enqueue_hint", enqueue)
    monkeypatch.setattr(trading_workspace, "warm_workspace_views", AsyncMock())
    monkeypatch.setattr(
        btc_derivatives_live_service, "read_published_dashboard", AsyncMock(return_value=None)
    )
    derivatives = Mock()
    monkeypatch.setattr(btc_derivatives_live_service, "enqueue_refresh", derivatives)
    await main._warm_desktop_pages(Mock())
    targets = [call.args[0] for call in enqueue.await_args_list]
    assert {(t.current_page, t.instrument_id, t.timeframe) for t in targets} == {
        (page, asset + "-usdt-perp", timeframe)
        for page in ("analysis", "structure")
        for asset in ("btc", "eth", "okb", "hype")
        for timeframe in ("1d", "4h", "1h", "1w", "30d")
    } | {
        (page, instrument, timeframe)
        for page in ("analysis", "structure")
        for instrument in ("sol-usdt-perp", "xqqq-usdt", "xaut-usdt")
        for timeframe in (("1d", "4h", "1w") if instrument == "sol-usdt-perp" else ("1d", "1w"))
    }
    assert all(not t.visible and t.candidates == [t.current_page] for t in targets)
    derivatives.assert_called_once()


async def test_workspace_startup_awaits_publication_with_three_slots(monkeypatch):
    from app.api.v1.endpoints import trading_workspace as workspace

    @asynccontextmanager
    async def session():
        yield None

    active = peak = 0
    requested = set()

    async def schedule(refresh, session, instrument_id, market, horizon, interval, limit, profile):
        nonlocal active, peak
        requested.add((instrument_id, horizon))
        active += 1
        peak = max(active, peak)
        return None, [], "", SimpleNamespace(joined=False, is_terminal=False, job_id=instrument_id)

    async def finish(job_id):
        nonlocal active
        await asyncio.sleep(0)
        active -= 1
        return SimpleNamespace(is_terminal=True, status="success", error_code=None)

    monkeypatch.setattr(workspace, "_workspace_refresh_if_due", schedule)
    await workspace.warm_workspace_views(
        SimpleNamespace(await_job=finish), SimpleNamespace(session=session)
    )
    assert peak == 3 and active == 0
    assert requested == {
        (asset + "-usdt-perp", horizon)
        for asset in ("btc", "eth", "hype", "okb", "sol")
        for horizon in ("daily", "weekly", "h4")
    } | {
        (asset + "-usdt", horizon) for asset in ("xaut", "xqqq") for horizon in ("daily", "weekly")
    }
