"""Unattended/browser dedupe, persisted cadences, failure isolation and lifecycle."""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select
from test_research_evidence import fact
from test_research_publication import publisher as publisher

from app.core.config import settings
from app.db.models.eventing import EventOutbox, EventStore
from app.integrations.okx_research import ResearchSourceError
from app.repositories.research_repository import ResearchRepository
from app.services.coinglass_research import METRICS, CoinGlassResearchService, source_due
from app.services.refresh_jobs import RefreshJobService
from app.workers.research_coinglass import CoinGlassResearchWorker

NOW = datetime(2026, 10, 20, 3, 58, tzinfo=timezone.utc)


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setattr(settings, "research_external_reads_enabled", True)
    monkeypatch.setattr(settings, "research_coinglass_worker_enabled", True)


@pytest.fixture
def pipeline(publisher, enabled):
    state = {"at": NOW, "calls": [], "errors": {}, "gate": None}

    class Client:
        configured = True

        async def fetch(self, asset, kind):
            assert publisher.database._writer_owner is not asyncio.current_task()
            if state["gate"]:
                await state["gate"].wait()
            state["calls"].append((asset, kind))
            if code := state["errors"].get((asset, kind)):
                raise ResearchSourceError(code)
            at = state["at"]
            end = at.replace(hour=at.hour // 4 * 4, minute=0, second=0, microsecond=0)
            return [
                fact(
                    asset=asset,
                    source="coinglass",
                    metric=METRICS[kind],
                    family="etf" if kind == "etf" else "leverage",
                    event_time=end,
                    available_at=at,
                    availability_basis="first_observed",
                    values={"close": "1"},
                    source_event_id=f"{asset}:{kind}:{end.isoformat()}",
                    metadata={
                        "scope": {
                            "oi": "provider_aggregate",
                            "funding": "OKX_USDT_SWAP",
                            "liquidation": "Binance,OKX,Bybit",
                            "etf": "provider_etf_roster",
                            "flow": "OKX_SPOT_USDT_SWAP",
                        }[kind]
                    },
                )
            ], {"scope": "synthetic"}

    service = CoinGlassResearchService(publisher.database, Client(), clock=lambda: state["at"])
    return service, state


async def join(jobs, receipts):
    # This checks queue completion/dedupe, not a four-second production SLO.
    # Four assets now publish 19 independent transactions; Windows fsync/file
    # scanning can leave valid jobs running past the old deadline. Keep a bounded
    # deadlock check and report terminal errors rather than mislabeling a timeout.
    states = await asyncio.gather(*(jobs.wait(r.job_id, timeout_seconds=30) for r in receipts))
    assert all(state.status == "success" for state in states), [
        (state.status, state.phase, state.error_code) for state in states
    ]


async def test_four_assets_and_browser_share_one_queue_and_source_cadences(pipeline):
    service, state = pipeline
    jobs, gate = RefreshJobService(), asyncio.Event()
    state["gate"] = gate
    worker = CoinGlassResearchWorker(service, jobs)
    try:
        initial = await worker.run_once()
        repeated = await worker.run_once()
        browser = await service.view("BTC", jobs)
        assert len(initial) == 4 and {r.job_id for r in initial} == {r.job_id for r in repeated}
        assert browser.refresh_job_id in {r.job_id for r in initial}
        assert service.refresh("BTC", jobs, force=True).job_id == browser.refresh_job_id
        gate.set()
        await join(jobs, initial)
        assert len(state["calls"]) == 19 and not await worker.run_once()
        state["at"] += timedelta(minutes=2)
        assert not await worker.run_once()  # 04:00 is still inside provider allowance.
        state["at"] += timedelta(seconds=90)
        await join(jobs, await worker.run_once())
        assert len(state["calls"]) == 35  # New 4H refreshes 16 derivatives, not ETF.
        assert sum(kind == "etf" for _, kind in state["calls"]) == 3
        assert not await worker.run_once()
    finally:
        gate.set()
        await jobs.shutdown()


async def test_restart_uses_persisted_attempts_and_skips_fresh_etf(pipeline, publisher):
    service, state = pipeline
    jobs = RefreshJobService()
    try:
        await join(jobs, await CoinGlassResearchWorker(service, jobs).run_once())
        replacement = CoinGlassResearchService(
            service.database, service.client, clock=lambda: state["at"]
        )
        worker = CoinGlassResearchWorker(replacement, jobs)
        assert not await worker.run_once()
        state["at"] += timedelta(minutes=16)
        await join(jobs, await worker.run_once())
        assert len(state["calls"]) == 35
        async with publisher.database.session_factory() as session:
            assert await session.scalar(select(func.count()).select_from(EventOutbox)) == 0
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(EventStore)
                    .where(EventStore.event_type == "research.source_attempt.v1")
                )
                == 35
            )
    finally:
        await jobs.shutdown()


async def test_permission_failure_does_not_repeat_or_block_other_slots(pipeline):
    service, state = pipeline
    jobs = RefreshJobService()
    state["errors"][("HYPE", "etf")] = "coinglass_endpoint_not_entitled"
    try:
        await join(jobs, await CoinGlassResearchWorker(service, jobs).run_once())
        state["at"] += timedelta(hours=7)
        await join(jobs, await CoinGlassResearchWorker(service, jobs).run_once())
        assert state["calls"].count(("HYPE", "etf")) == 1
        assert state["calls"].count(("HYPE", "oi")) == 2
        await service.sync("HYPE", force=True)
        assert state["calls"].count(("HYPE", "etf")) == 2
    finally:
        await jobs.shutdown()


async def test_missing_key_and_disabled_reads_produce_no_jobs(pipeline, monkeypatch):
    service, state = pipeline
    jobs = RefreshJobService()
    worker = CoinGlassResearchWorker(service, jobs)
    service.client.configured = False
    assert not await worker.run_once()
    await worker.start()
    assert not worker.status["running"]
    service.client.configured = True
    monkeypatch.setattr(settings, "research_external_reads_enabled", False)
    assert not await worker.run_once() and not state["calls"]
    await jobs.shutdown()


async def test_start_is_nonblocking_delayed_idempotent_and_stop_joins(pipeline, monkeypatch):
    from unittest.mock import AsyncMock

    service, _ = pipeline
    worker = CoinGlassResearchWorker(service, initial_delay=3600)
    run = AsyncMock()
    monkeypatch.setattr(worker, "run_once", run)
    await worker.start()
    original = worker._task
    await worker.start()
    await asyncio.sleep(0)
    assert worker._task is original and worker.status["running"]
    run.assert_not_awaited()
    await worker.stop()
    assert original.done() and not worker.status["running"]


@pytest.mark.parametrize(
    "code,minutes",
    [
        ("coinglass_rate_limited", 30),
        ("coinglass_authentication_failed", 60),
        ("coinglass_unavailable:ConnectError", 5),
    ],
)
def test_failure_backoff_does_not_pollute_freshness(code, minutes):
    prior = {"status": "source_unavailable", "checked_at": NOW.isoformat(), "error_code": code}
    assert not source_due("oi", prior, NOW + timedelta(minutes=minutes) - timedelta(microseconds=1))
    assert source_due("oi", prior, NOW + timedelta(minutes=minutes))


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        True,
        {"status": "ready", "checked_at": "bad"},
        {"status": "ready", "checked_at": "2026-10-20T03:58:00"},
        {"status": "ready", "checked_at": (NOW + timedelta(seconds=1)).isoformat()},
    ],
)
def test_invalid_receipt_cannot_suppress_collection(bad):
    assert source_due("oi", bad, NOW)


def test_api_and_worker_use_identical_client_and_profiles_are_gated(monkeypatch):
    from app.api.v1.endpoints.research import get_coinglass_research
    from app.main import _should_start_worker

    assert CoinGlassResearchWorker()._service() is get_coinglass_research()
    monkeypatch.setattr(settings, "coinglass_api_key", SecretStr("synthetic-test"))
    monkeypatch.setattr(settings, "research_external_reads_enabled", True)
    monkeypatch.setattr(settings, "research_coinglass_worker_enabled", True)
    for profile in ["desktop_light", "desktop_full"]:
        monkeypatch.setattr(settings, "worker_profile", profile)
        assert _should_start_worker("research_coinglass")
    for profile in ["none", "off", "disabled"]:
        monkeypatch.setattr(settings, "worker_profile", profile)
        assert not _should_start_worker("research_coinglass")
    monkeypatch.setattr(settings, "worker_profile", "desktop_light")
    monkeypatch.setattr(settings, "coinglass_api_key", SecretStr(""))
    assert not _should_start_worker("research_coinglass")


async def test_bad_fresh_publication_is_retried_then_backed_off(pipeline):
    service, state = pipeline
    await service.sync("BTC")
    state["at"] += timedelta(seconds=1)
    async with service.database.writer_session() as session:
        await ResearchRepository(session).append_source_attempt(
            "coinglass:BTC:oi",
            {
                "status": "ready",
                "checked_at": state["at"].isoformat(),
                "fact_count": 1,
                "fact_ids": ["missing-fact"],
                "error_code": None,
            },
            at=state["at"],
        )
    state["errors"][("BTC", "oi")] = "coinglass_unavailable:ConnectError"
    state["at"] += timedelta(seconds=1)
    jobs = RefreshJobService()
    try:
        view = await service.view("BTC", jobs)
        assert view.refresh_job_id
        await jobs.wait(view.refresh_job_id, timeout_seconds=4)
        failed = await service.view("BTC", jobs)
        assert failed.refresh_job_id is None
        oi = next(source for source in failed.sources if source.metric == "oi")
        assert oi.record is not None and oi.status == "stale"
    finally:
        await jobs.shutdown()


async def test_shared_pair_catalog_is_not_refetched_by_concurrent_asset_jobs(tmp_path):
    import json

    from app.integrations.coinglass_research import CoinGlassResearchClient
    from app.repositories.research_documents import ResearchDocumentStore

    documents = ResearchDocumentStore(tmp_path / "catalog")
    data = {
        "OKX": [
            {
                "instrument_id": f"{asset}-USDT-SWAP",
                "base_asset": asset,
                "quote_asset": "USDT",
                "settlement_currency": "USDT",
            }
            for asset in ["BTC", "ETH", "HYPE", "OKB"]
        ]
    }
    digest = documents.put(json.dumps({"code": "0", "data": data}).encode())
    calls = []
    client = CoinGlassResearchClient(
        documents=documents, credential=SecretStr("synthetic"), clock=lambda: NOW
    )

    async def get(path, params):
        calls.append((path, params))
        await asyncio.sleep(0)
        return data, digest, NOW

    client._get = get
    pairs = await asyncio.gather(*(client._pair(asset) for asset in ["BTC", "ETH", "HYPE", "OKB"]))
    assert len(calls) == 1 and pairs == [
        f"{asset}-USDT-SWAP" for asset in ["BTC", "ETH", "HYPE", "OKB"]
    ]
