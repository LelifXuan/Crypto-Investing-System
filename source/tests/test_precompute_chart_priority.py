"""An idle matrix is speculative. It cannot own both foreground and writer slots."""

import asyncio
from contextlib import suppress
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_precompute import precompute_db as precompute_db

from app.core.config import settings
from app.core.db import db_manager
from app.schemas.market import PrecomputeHintRequest
from app.services.precompute import PrecomputeService
from app.workers import precompute_worker as module


def hint(symbol="btc", timeframe="1h", *, visible=False, page="analysis", window="default"):
    return PrecomputeHintRequest(
        current_page=page,
        instrument_id=f"{symbol}-usdt-perp",
        timeframe=timeframe,
        view_window=window,
        candidates=[page],
        visible=visible,
        priority=3 if visible else 5,
        reason=f"{page}_bundle_read_refresh" if visible else "analysis_matrix_idle_warmup",
    )


@pytest.fixture
def jobs(monkeypatch):
    service = PrecomputeService()
    monkeypatch.setattr(service, "_cpu_is_idle", lambda: True)
    monkeypatch.setattr(module, "precompute_service", service)
    monkeypatch.setattr(settings, "precompute_enabled", True)
    monkeypatch.setattr(settings, "worker_profile", "desktop_light")
    monkeypatch.setattr(module.StorageMaintenanceService, "run", lambda *_: asyncio.sleep(0))
    return service


@pytest.mark.asyncio
async def test_warmup_cannot_relabel_visible_or_startup_job(jobs):
    for name, visible in (("btc", True), ("eth", False)):
        request = hint(name, visible=visible)
        if not visible:
            request.reason = "startup_critical_snapshot"
        key = (await jobs.enqueue_hint(request)).queued_keys[0]
        before = await jobs.task_status(key)
        assert (await jobs.enqueue_hint(hint(name))).status == "deduped"
        assert await jobs.task_status(key) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("page", ["analysis", "structure"])
async def test_visible_chart_runs_while_matrix_is_held_and_shutdown_joins_both(
    precompute_db, jobs, monkeypatch, page
):
    worker = module.PrecomputeWorker()
    idle_started, chart_started = asyncio.Event(), asyncio.Event()
    release = asyncio.Event()
    started = []

    async def held(task):
        started.append(task.cache_key)
        (chart_started if task.visible else idle_started).set()
        await release.wait()

    monkeypatch.setattr(worker, "_run_task", held)
    warm = (await jobs.enqueue_hint(hint())).queued_keys[0]
    loop = asyncio.create_task(worker._run_loop())
    try:
        await asyncio.wait_for(idle_started.wait(), 3)
        # The same ticker and period, even with another window, must never
        # compete to publish the same candles. Hidden tasks wait as well.
        same = (await jobs.enqueue_hint(hint(visible=True, window="long"))).queued_keys[0]
        hidden = (await jobs.enqueue_hint(hint("okb"))).queued_keys[0]
        request = hint("eth", "1d", visible=True, page=page)
        if page == "analysis":
            await jobs.enqueue_hint(hint("eth", "1d"))
        selected = (await jobs.enqueue_hint(request)).queued_keys[0]
        await asyncio.wait_for(chart_started.wait(), 3)
        assert started == [warm, selected]
        assert (await jobs.task_status(same)).status == "queued"
        assert (await jobs.task_status(hidden)).status == "queued"
        assert (await jobs.task_status(warm)).status == "running"
        assert (await jobs.task_status(selected)).status == "running"
        assert (await jobs.enqueue_hint(request)).status == "deduped"
        assert (await jobs.enqueue_hint(hint())).status == "deduped"
        assert not await jobs.process_next(None, run_task=held, visible_during_warmup=True)
        assert not await jobs.process_next(None, run_task=held)
    finally:
        worker._stopping.set()
        loop.cancel()
        with suppress(asyncio.CancelledError):
            await loop
    for key in started:
        assert (await jobs.task_status(key)).last_error == "precompute_cancelled"
    assert not jobs._running_by_key


@pytest.mark.asyncio
async def test_finished_warmup_cannot_admit_third_job_while_foreground_is_running(jobs):
    first, second = asyncio.Event(), asyncio.Event()
    idle_started, visible_started = asyncio.Event(), asyncio.Event()

    async def hold(task):
        (visible_started if task.visible else idle_started).set()
        await (second if task.visible else first).wait()

    warm = (await jobs.enqueue_hint(hint())).queued_keys[0]
    async with asyncio.TaskGroup() as group:
        group.create_task(jobs.process_next(None, run_task=hold))
        await asyncio.wait_for(idle_started.wait(), 1)
        visible = (await jobs.enqueue_hint(hint("eth", visible=True))).queued_keys[0]
        group.create_task(jobs.process_next(None, run_task=hold, visible_during_warmup=True))
        await asyncio.wait_for(visible_started.wait(), 1)
        first.set()
        assert (await jobs.task_status(warm, wait_ms=500)).status == "completed"
        assert (await jobs.task_status(visible)).status == "running"
        await jobs.enqueue_hint(hint("okb", visible=True))
        assert not await jobs.process_next(None, run_task=hold, visible_during_warmup=True)
        assert not await jobs.process_next(None, run_task=hold)
        second.set()
    assert (await jobs.task_status(visible)).status == "completed"


@pytest.mark.asyncio
@pytest.mark.parametrize("fresh_at", ["start", "commit", "neither"])
async def test_matrix_freshness_rechecked_before_fetch_and_publication(
    precompute_db, jobs, monkeypatch, fresh_at
):
    worker = module.PrecomputeWorker()
    reads = 0

    async def get(*_):
        nonlocal reads
        reads += 1
        fresh = fresh_at == "start" or (fresh_at == "commit" and reads == 2)
        return SimpleNamespace(cache_state="fresh", freshness_state="fresh" if fresh else "due")

    async def prepare(*_):
        # The public fetch is outside the writer. Another writer can commit.
        async with db_manager.writer_session():
            pass
        return object()

    fetch = AsyncMock(side_effect=prepare)
    publish = AsyncMock()
    monkeypatch.setattr(module.AnalysisBundleService, "get_bundle", get)
    monkeypatch.setattr(module.AnalysisBundleService, "prepare_inputs", fetch)
    monkeypatch.setattr(module.AnalysisBundleService, "refresh_bundle", publish)
    key = (await jobs.enqueue_hint(hint())).queued_keys[0]
    assert await jobs.process_next(None, run_task=worker._run_task)
    assert (await jobs.task_status(key)).status == "completed"
    assert fetch.await_count == int(fresh_at != "start")
    assert publish.await_count == int(fresh_at == "neither")
    manual = hint(visible=True)
    manual.reason = "analysis_manual_reload"
    assert (await jobs.enqueue_hint(manual)).status == (
        "deduped" if fresh_at == "neither" else "accepted"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("join_at", ["read", "cleanup"])
async def test_same_chart_visible_reload_cannot_be_lost_on_idle_cache_hit(
    precompute_db, jobs, monkeypatch, join_at
):
    worker = module.PrecomputeWorker()
    key = (await jobs.enqueue_hint(hint())).queued_keys[0]

    async def join():
        manual = hint(visible=True)
        manual.reason = "analysis_manual_reload"
        receipt = await jobs.enqueue_hint(manual)
        assert receipt.status == "deduped" and receipt.queued_keys == [key]
        assert (await jobs.task_status(key)).visible

    async def get(*_):
        if join_at == "read":
            await join()
        return SimpleNamespace(cache_state="fresh", freshness_state="fresh")

    async def run(task):
        was_idle = task.idle_analysis
        await worker._run_task(task)
        if was_idle and join_at == "cleanup":
            await join()

    publish = AsyncMock()
    monkeypatch.setattr(module.AnalysisBundleService, "get_bundle", get)
    monkeypatch.setattr(module.AnalysisBundleService, "prepare_inputs", AsyncMock())
    monkeypatch.setattr(module.AnalysisBundleService, "refresh_bundle", publish)
    assert await jobs.process_next(None, run_task=run)
    publish.assert_awaited_once()
    assert (await jobs.task_status(key)).status == "completed"
