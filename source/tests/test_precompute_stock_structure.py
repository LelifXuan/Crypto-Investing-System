"""Parallel stock reads must still publish in selected-then-parent order."""

import asyncio
from dataclasses import replace
from datetime import timedelta

import pytest
from test_okx_workspace_refresh import raw_rows
from test_precompute import precompute_db as precompute_db
from test_precompute_chart_priority import jobs as jobs

from app.core.db import db_manager
from app.integrations.okx_research import OKXResearchClient
from app.schemas.market import PrecomputeHintRequest
from app.services.us_stock_references import ensure_us_stock_references
from app.workers import precompute_worker as module


def stock(period="1d", reason="structure_bundle_read", iid="xwdc-usdt", visible=True):
    return PrecomputeHintRequest(
        current_page="market-structure",
        instrument_id=iid,
        timeframe=period,
        reason=reason,
        priority=4,
        candidates=["structure"],
        visible=visible,
    )


def parent(**kwargs):
    return stock("1w", "structure_larger_timeframe", **kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["cold", "expired", "reuse", "manual", "reuse_manual"])
async def test_parent_waits_outside_writer_and_reads_committed_daily_bars(
    precompute_db, jobs, monkeypatch, case
):
    await ensure_us_stock_references(db_manager)
    worker = module.PrecomputeWorker()
    release, at_barrier = asyncio.Event(), asyncio.Event()
    started = asyncio.Event()
    pages, published = [], []
    iid = "xwdc-usdt"

    async def provider(self, path, params):
        assert params["instId"] == "XWDC-USDT"
        assert db_manager._writer_owner is None
        bar = params["bar"]
        pages.append(bar)
        if bar == "1D":
            started.set()
            await release.wait()
        return {"data": [] if "after" in params else raw_rows(bar.lower(), 17)}

    monkeypatch.setattr(OKXResearchClient, "_get", provider)
    if case.startswith("reuse"):
        await jobs.enqueue_hint(
            PrecomputeHintRequest(
                current_page="analysis",
                instrument_id=iid,
                timeframe="1w",
                candidates=["analysis"],
                reason="analysis_bundle_read_refresh",
                priority=4,
            )
        )
        assert await jobs.process_next(None, run_task=worker._run_task)
        assert (iid, "1w") in worker._chart_reads
        pages.clear()

    original_prepare = module.prepare_candle_refresh
    original_execute = jobs._execute_task
    original_wait = jobs.wait_for_selected_structure

    async def prepare(repository, instrument, timeframe, limit):
        result = await original_prepare(repository, instrument, timeframe, limit)
        if case == "expired" and timeframe == "1w" and not release.is_set():
            return replace(result, fetched_after=result.fetched_after - timedelta(seconds=61))
        return result

    async def wait(task):
        if task.timeframe == "1w":
            at_barrier.set()
        return await original_wait(task)

    async def execute(repository, task, **kwargs):
        if task.timeframe == "1w":
            bars = await repository.list_candles(iid, "1d", 220, verified_only=True)
            assert len(bars) == 17
            assert published == ["1d"]
        await original_execute(repository, task, **kwargs)
        published.append(task.timeframe)

    monkeypatch.setattr(module, "prepare_candle_refresh", prepare)
    monkeypatch.setattr(jobs, "wait_for_selected_structure", wait)
    monkeypatch.setattr(jobs, "_execute_task", execute)
    selected_key = (await jobs.enqueue_hint(stock())).queued_keys[0]
    # Both jobs can already be queued before the main worker wakes.
    parent_key = (await jobs.enqueue_hint(parent())).queued_keys[0]
    async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
        wake = tasks.create_task(jobs.wait_for_visible_chart())
        child = tasks.create_task(jobs.process_next(None, run_task=worker._run_task))
        await started.wait()
        await wake
        higher = tasks.create_task(
            jobs.process_next(None, run_task=worker._run_task, visible_during_warmup=True)
        )
        await at_barrier.wait()
        assert not published and not higher.done()
        assert (await jobs.task_status(selected_key)).status == "running"
        assert (await jobs.task_status(parent_key)).status == "running"
        assert pages.count("1W") == (0 if case.startswith("reuse") else 2)
        async with db_manager.writer_session():
            pass
        if "manual" in case:
            manual = await jobs.enqueue_hint(stock("1w", "structure_manual_refresh"))
            assert manual.status == "deduped" and manual.queued_keys == [parent_key]
        await jobs.enqueue_hint(stock(iid="xmu-usdt"))
        assert not await jobs.process_next(
            None, run_task=worker._run_task, visible_during_warmup=True
        )
        release.set()
    assert child.result() and higher.result()
    assert published == ["1d", "1w"]
    assert pages.count("1D") == 2
    assert (
        pages.count("1W")
        == {"cold": 2, "manual": 4, "expired": 4, "reuse": 0, "reuse_manual": 2}[case]
    )
    assert jobs._structure_pair is None and not jobs._running_by_key


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["retry", "cancel", "failure", "parent_cancel"])
async def test_pair_release_does_not_depend_on_public_completion(jobs, outcome):
    release, reading, waiting = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def run(task):
        if task.timeframe == "1w":
            waiting.set()
            assert await jobs.wait_for_selected_structure(task)
            return
        reading.set()
        await release.wait()
        if outcome == "retry" and not task.attempt_count:
            raise RuntimeError("database is locked")
        if outcome == "failure":
            raise ValueError("provider unavailable")

    key = (await jobs.enqueue_hint(stock())).queued_keys[0]
    async with asyncio.timeout(3), asyncio.TaskGroup() as tasks:
        child = tasks.create_task(jobs.process_next(None, run_task=run))
        await reading.wait()
        await jobs.enqueue_hint(parent())
        await jobs.wait_for_visible_chart()
        higher = tasks.create_task(
            jobs.process_next(None, run_task=run, visible_during_warmup=True)
        )
        await waiting.wait()
        assert not higher.done()
        if outcome == "cancel":
            child.cancel()
        elif outcome == "parent_cancel":
            higher.cancel()
        release.set()
    assert jobs._structure_pair is None and not jobs._running_by_key
    if outcome == "parent_cancel":
        assert higher.cancelled() and child.result()
    else:
        assert higher.result()
    if outcome == "retry":
        assert (await jobs.task_status(key)).status == "queued"
        assert await jobs.process_next(None, run_task=run)
        assert (await jobs.task_status(key)).status == "completed"
    if outcome in ("failure", "cancel"):
        assert (await jobs.task_status(key)).status == "error"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "first,second",
    [
        (stock(), parent(iid="xmu-usdt")),
        (stock(), parent(visible=False)),
        (stock(visible=False), parent()),
        (stock(), stock("4h", "structure_larger_timeframe")),
        (stock(), stock("1w", "structure_manual_refresh")),
        (stock(reason="neckline_history"), parent()),
        (stock(iid="btc-usdt-perp"), parent(iid="btc-usdt-perp")),
        (stock(iid="xaut-usdt"), parent(iid="xaut-usdt")),
    ],
)
async def test_pairing_is_limited_to_adjacent_stock_views(jobs, first, second):
    async def run(_task):
        await jobs.enqueue_hint(second)
        assert not await jobs.process_next(None, run_task=run, visible_during_warmup=True)

    await jobs.enqueue_hint(first)
    assert await jobs.process_next(None, run_task=run)
    assert (await jobs.status()).queue_depth == 1
