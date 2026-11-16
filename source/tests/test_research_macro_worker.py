"""Record forecast observations while no browser is open; share REST dedupe."""

import asyncio
from datetime import timedelta
from types import SimpleNamespace

from test_research_macro_publication import macro as macro
from test_research_publication import publisher as publisher

from app.core.config import settings
from app.services.refresh_jobs import RefreshJobService
from app.workers import research_public
from app.workers.research_public import PublicResearchWorker


async def test_unattended_macro_capture_and_browser_share_jobs_and_six_hour_cadence(
    macro, publisher, monkeypatch
):
    service, state = macro
    monkeypatch.setattr(settings, "research_external_reads_enabled", True)
    monkeypatch.setattr(settings, "research_public_worker_enabled", True)
    # ETH/HYPE have independent source-specific regression cases. This case
    # only opens the new global collection family, with no real HTTP requests.
    monkeypatch.setattr(research_public, "PUBLIC_SOURCES", {})
    gate, original = asyncio.Event(), service.sync

    async def held(*args, **kwargs):
        await gate.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(service, "sync", held)
    jobs = RefreshJobService()
    worker = PublicResearchWorker(
        SimpleNamespace(database=publisher.database, documents=publisher.documents),
        jobs,
        macro_service=service,
        collect_staking=False,
        collect_withdrawals=False,
        clock=lambda: state["at"],
    )
    first = await worker.run_once()
    assert len(first) == 2 and worker.status["scope"] == "public_eth_hype_and_macro"
    browser = await service.view(jobs)
    repeated = await worker.run_once()
    assert {r.job_id for r in first} == {r.job_id for r in repeated}
    assert {s.refresh_job_id for s in browser.sources} == {r.job_id for r in first}
    gate.set()
    for receipt in first:
        assert (await jobs.wait(receipt.job_id, timeout_seconds=2)).status == "success"
    assert await worker.run_once() == []
    state["at"] += timedelta(hours=5)
    assert await worker.run_once() == []
    state["at"] += timedelta(hours=1, seconds=1)
    next_jobs = await worker.run_once()
    assert len(next_jobs) == 2
    for receipt in next_jobs:
        assert (await jobs.wait(receipt.job_id, timeout_seconds=2)).status == "success"
    monkeypatch.setattr(settings, "research_external_reads_enabled", False)
    state["at"] += timedelta(days=1)
    assert await worker.run_once() == []
    await jobs.shutdown()
