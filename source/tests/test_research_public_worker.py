import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from test_research_evidence import sessions as sessions
from test_research_public_archive import latest_attempt
from test_research_public_archive import public_pipeline as public_pipeline

from app.core.config import settings
from app.integrations.research_public import ResearchPublicClient
from app.services.refresh_jobs import RefreshJobService
from app.workers.research_public import PublicResearchWorker


@pytest.fixture(autouse=True)
def public_enabled(monkeypatch):
    monkeypatch.setattr(settings, "research_external_reads_enabled", True)
    monkeypatch.setattr(settings, "research_public_worker_enabled", True)


async def test_collector_and_browser_share_active_source_jobs_and_independent_cadences(
    public_pipeline, monkeypatch
):
    service, clock, _, respond = public_pipeline
    gate = asyncio.Event()

    async def held(request):
        await gate.wait()
        return respond(request)

    jobs = RefreshJobService()
    worker = PublicResearchWorker(
        service,
        jobs,
        clock=lambda: clock[0],
        collect_macro=False,
        collect_staking=False,
        collect_withdrawals=False,
    )
    targets = []
    original = service.sync_public
    async with httpx.AsyncClient(transport=httpx.MockTransport(held)) as http:
        client = ResearchPublicClient(http, clock=lambda: clock[0])

        async def sync(*, asset):
            targets.append(asset)
            return await original(client, asset=asset)

        monkeypatch.setattr(service, "sync_public", sync)
        first = await worker.run_once()
        browser = await service.view("ETH", jobs)
        repeated = await worker.run_once()
        assert len(first) == len(repeated) == 2
        assert {r.job_id for r in first} == {r.job_id for r in repeated}
        assert browser.refresh_job_id in {r.job_id for r in first}
        gate.set()
        await asyncio.gather(*(jobs.wait(r.job_id, timeout_seconds=3) for r in first))
        assert set(targets) == {"ETH", "HYPE"}
        assert await worker.run_once() == []
        clock[0] += timedelta(minutes=16)
        next_jobs = await worker.run_once()
        assert len(next_jobs) == 1
        await jobs.wait(next_jobs[0].job_id, timeout_seconds=3)
        assert targets == ["ETH", "HYPE", "HYPE"]
    await jobs.shutdown()


async def test_unattended_failures_back_off_and_disabled_collection_does_not_enqueue(
    public_pipeline, monkeypatch
):
    service, clock, state, respond = public_pipeline
    state["queue_error"] = True
    jobs = RefreshJobService()
    worker = PublicResearchWorker(
        service,
        jobs,
        clock=lambda: clock[0],
        collect_macro=False,
        collect_staking=False,
        collect_withdrawals=False,
    )
    original = service.sync_public
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = ResearchPublicClient(http, clock=lambda: clock[0])

        async def sync(*, asset):
            return await original(client, asset=asset)

        monkeypatch.setattr(service, "sync_public", sync)
        initial = await worker.run_once()
        await asyncio.gather(*(jobs.wait(r.job_id, timeout_seconds=3) for r in initial))
        assert (
            await latest_attempt(service, "validatorqueue", clock[0])
        ).status == "source_unavailable"
        assert await worker.run_once() == []
        clock[0] += timedelta(minutes=4)
        assert await worker.run_once() == []
        clock[0] += timedelta(minutes=1)
        retry = await worker.run_once()
        assert len(retry) == 1
        await jobs.wait(retry[0].job_id, timeout_seconds=3)
        monkeypatch.setattr(settings, "research_external_reads_enabled", False)
        clock[0] += timedelta(days=1)
        assert await worker.run_once() == []
        await worker.start()
        assert not worker.status["running"]
    await jobs.shutdown()


async def test_worker_start_is_idempotent_and_stop_joins_its_loop(monkeypatch):
    worker = PublicResearchWorker()
    entered = asyncio.Event()

    async def once():
        entered.set()
        return []

    monkeypatch.setattr(worker, "run_once", once)
    await worker.start()
    original = worker._task
    await worker.start()
    assert worker._task is original
    await asyncio.wait_for(entered.wait(), 1)
    assert worker.status["running"]
    await worker.stop()
    assert original.done() and not worker.status["running"]
    await worker.stop()


@pytest.mark.parametrize(
    "profile,expected", [("none", False), ("desktop_light", True), ("desktop_full", True)]
)
def test_worker_profile_and_external_off_switch(profile, expected, monkeypatch):
    from app.main import _should_start_worker

    monkeypatch.setattr(settings, "worker_profile", profile)
    assert _should_start_worker("research_public") is expected
    monkeypatch.setattr(settings, "research_external_reads_enabled", False)
    assert not _should_start_worker("research_public")


async def test_cold_legacy_warmup_does_not_delay_public_collection(monkeypatch):
    import app.main as main
    import app.services.refresh_jobs as refresh

    entered, release, legacy_started = asyncio.Event(), asyncio.Event(), asyncio.Event()
    started, stopped = [], []

    @asynccontextmanager
    async def session():
        yield None

    database = SimpleNamespace(
        connect=AsyncMock(), disconnect=AsyncMock(), session=session, writer_session=session
    )
    repository = SimpleNamespace(
        list_instruments=AsyncMock(return_value=[SimpleNamespace(instrument_id="btc-usdt-perp")]),
        list_candles=AsyncMock(return_value=[]),
    )

    class Worker:
        def __init__(self, name):
            self.name = name

        async def start(self):
            started.append(self.name)
            if self.name == "precompute":
                legacy_started.set()

        async def stop(self):
            stopped.append(self.name)

    async def warm(*args):
        entered.set()
        await release.wait()

    monkeypatch.setattr(main, "db_manager", database)
    ensure_stocks = AsyncMock()
    monkeypatch.setattr(main, "ensure_us_stock_references", ensure_stocks)
    monkeypatch.setattr(main, "MarketRepository", lambda _: repository)
    monkeypatch.setattr(main, "bootstrap_runtime_environment", lambda: None)
    monkeypatch.setattr(main, "init_network", lambda: None)
    monkeypatch.setattr(main, "_enqueue_strategy_critical_warmup", AsyncMock())
    monkeypatch.setattr(main, "warm_local_market_data", warm)
    monkeypatch.setattr(main, "_load_worker", Worker)
    monkeypatch.setattr(refresh.refresh_job_service, "shutdown", AsyncMock())
    for key, value in {
        "worker_profile": "desktop_full",
        "auto_create_schema": False,
        "precompute_enabled": False,
        "local_auto_bootstrap_enabled": True,
        "local_bootstrap_warmup_enabled": True,
        "local_bootstrap_warmup_all_instruments": False,
    }.items():
        monkeypatch.setattr(settings, key, value)
    async with main.lifespan(FastAPI()):
        ensure_stocks.assert_awaited_once_with(database)
        assert started == ["research_public"]
        await asyncio.wait_for(entered.wait(), 1)
        assert started == ["research_public"]
        release.set()
        await asyncio.wait_for(legacy_started.wait(), 1)
        assert started.count("research_public") == 1
    # Both research producers stop before consumers are drained. A second
    # independent producer need not preserve the old singleton's list index.
    assert stopped.index("research_public") < stopped.index("precompute")
    assert stopped.index("research_coinglass") < stopped.index("precompute")
    database.disconnect.assert_awaited_once()
