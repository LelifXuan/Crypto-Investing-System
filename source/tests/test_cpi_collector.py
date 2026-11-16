"""Default unattended CPI jobs publish snapshots with no source reads in GET."""

import asyncio
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

from test_cpi_yearly_observations import NOW, history
from test_cpi_yearly_observations import cpi_db as cpi_db

from app.core.config import settings
from app.core.db import db_manager
from app.repositories.market_repository import MarketRepository
from app.services.cache_registry import macro_overview_cache_key
from app.services.macro.cpi_collector import CpiOverviewCollector
from app.services.refresh_jobs import RefreshJobService
from app.workers import research_public


def registry(state, gate=None):
    async def read(symbol, **_kwargs):
        assert db_manager._write_lock_holder is None
        state.setdefault("symbols", []).append(symbol)
        if gate is not None:
            await gate.wait()
        if (
            state.get("fail_all")
            or state.get("fail_headline")
            and symbol in {"CPIAUCNS", "CUUR0000SA0"}
        ):
            raise OSError("fixture source offline")
        return history(current="102" if symbol in {"CPILFENS", "CUUR0000SA0L1E"} else "103")

    return SimpleNamespace(resolve=lambda **_kwargs: SimpleNamespace(fetch_history=read))


async def test_unattended_job_dedupe_cadence_lkg_and_no_network_under_writer(cpi_db):
    state = {"now": NOW}
    gate = asyncio.Event()
    jobs = RefreshJobService()
    collector = CpiOverviewCollector(
        db_manager, clock=lambda: state["now"], registry=registry(state, gate)
    )
    try:
        first = await collector.refresh_if_due(jobs)
        second = await collector.refresh_if_due(jobs)
        assert first.job_id == second.job_id
        gate.set()
        completed = await jobs.wait(first.job_id, timeout_seconds=3)
        assert completed.status == "success", completed.error
        assert set(state["symbols"]) == {"CPIAUCNS", "CPILFENS"}
        async with db_manager.session() as session:
            repo = MarketRepository(session)
            cache = await repo.get_page_snapshot_cache(macro_overview_cache_key())
            original = cache.snapshot_at
            identities = {
                row.observation_id
                for row in await repo.list_indicator_observations(category="macro")
            }
            assert len(identities) == 2
            assert await repo.list_macro_events() == []
        assert await collector.refresh_if_due(jobs) is None
        state["now"] += timedelta(hours=6, seconds=1)
        state["fail_all"] = True
        failure = await collector.refresh_if_due(jobs)
        assert (await jobs.wait(failure.job_id, timeout_seconds=3)).status == "failed"
        async with db_manager.session() as session:
            repo = MarketRepository(session)
            assert (
                await repo.get_page_snapshot_cache(macro_overview_cache_key())
            ).snapshot_at == original
            assert identities == {
                row.observation_id
                for row in await repo.list_indicator_observations(category="macro")
            }
        assert await collector.refresh_if_due(jobs) is None
        state["now"] += timedelta(minutes=5, seconds=1)
        state["fail_all"] = False
        recovered = await collector.refresh_if_due(jobs)
        assert (await jobs.wait(recovered.job_id, timeout_seconds=3)).status == "success"
        async with db_manager.session() as session:
            repo = MarketRepository(session)
            assert identities == {
                row.observation_id
                for row in await repo.list_indicator_observations(category="macro")
            }
    finally:
        await jobs.shutdown()


async def test_partial_source_failure_publishes_valid_other_metric_without_zero(cpi_db):
    jobs = RefreshJobService()
    collector = CpiOverviewCollector(
        db_manager, clock=lambda: NOW, registry=registry({"fail_headline": True})
    )
    try:
        receipt = await collector.refresh_if_due(jobs)
        assert (await jobs.wait(receipt.job_id, timeout_seconds=3)).status == "failed"
        async with db_manager.session() as session:
            repo = MarketRepository(session)
            assert await repo.latest_observation("us_cpi_yoy") is None
            assert (await repo.latest_observation("us_core_cpi_yoy")).value_num == Decimal("2")
            cache = await repo.get_page_snapshot_cache(macro_overview_cache_key())
            values = {
                item["indicator_key"]: item["value_num"]
                for layer in cache.payload_json["overview"]["layers"]
                for item in layer["indicators"]
            }
            assert values["cpi_yoy"] is None and Decimal(values["core_cpi_yoy"]) == 2
    finally:
        await jobs.shutdown()


async def test_default_public_worker_schedules_cpi_but_external_read_switch_still_applies(
    monkeypatch,
):
    assert research_public.research_public_worker.collect_cpi is True
    monkeypatch.setattr(settings, "research_external_reads_enabled", True)
    monkeypatch.setattr(settings, "research_public_worker_enabled", True)
    monkeypatch.setattr(research_public, "PUBLIC_SOURCES", {})
    receipt = SimpleNamespace(job_id="fixture-cpi", status="queued")
    cpi = SimpleNamespace(refresh_if_due=AsyncMock(return_value=receipt))
    worker = research_public.PublicResearchWorker(
        SimpleNamespace(database=None, documents=None),
        macro_service=SimpleNamespace(view=AsyncMock(return_value=SimpleNamespace(sources=[]))),
        collect_staking=False,
        collect_withdrawals=False,
        cpi_service=cpi,
        collect_cpi=True,
    )
    assert await worker.run_once() == [receipt]
    monkeypatch.setattr(settings, "research_external_reads_enabled", False)
    assert await worker.run_once() == []
    assert cpi.refresh_if_due.await_count == 1
