"""Real SQLite contention test for the BTC derivative precompute worker."""

import asyncio
from contextlib import suppress

import pytest
from test_precompute import precompute_db as precompute_db

from app.core.config import settings
from app.core.db import db_manager
from app.repositories.market_repository import MarketRepository
from app.schemas.market import PrecomputeHintRequest
from app.services.btc_derivatives.live_service import btc_derivatives_live_service
from app.services.precompute import PrecomputeService
from app.workers import precompute_worker as module


@pytest.mark.asyncio
async def test_network_wait_does_not_block_writers_or_self_deadlock(precompute_db, monkeypatch):
    service = PrecomputeService()
    monkeypatch.setattr(service, "_cpu_is_idle", lambda: True)
    monkeypatch.setattr(module, "precompute_service", service)
    monkeypatch.setattr(settings, "precompute_enabled", True)
    monkeypatch.setattr(settings, "worker_profile", "desktop_light")
    monkeypatch.setattr(module.StorageMaintenanceService, "run", lambda *_: asyncio.sleep(0))
    network_started, release_network, published = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def dashboard(*, force):
        assert force is True
        network_started.set()
        await release_network.wait()
        # Mirrors the dashboard's own short publication transaction.
        async with db_manager.writer_session() as session:
            await MarketRepository(session).upsert_page_snapshot_cache(
                cache_key="btc-publication",
                page_type="btc_derivatives",
                payload_json={"ok": 1},
                status="ready",
            )
        published.set()

    monkeypatch.setattr(btc_derivatives_live_service, "dashboard", dashboard)
    request = PrecomputeHintRequest(
        current_page="btc-derivatives",
        instrument_id="btc-usdt-perp",
        timeframe="1d",
        candidates=["btc_derivatives"],
        reason="user_refresh",
        priority=2,
    )
    await service.enqueue_hint(request)
    worker = module.PrecomputeWorker()
    loop = asyncio.create_task(worker._run_loop())
    try:
        await asyncio.wait_for(network_started.wait(), timeout=5)
        repeated = await service.enqueue_hint(request)
        assert repeated.status == "deduped"

        async def independent_writer():
            async with db_manager.writer_session() as session:
                await MarketRepository(session).upsert_page_snapshot_cache(
                    cache_key="independent",
                    page_type="test",
                    payload_json={"ok": 1},
                    status="ready",
                )

        await asyncio.wait_for(independent_writer(), timeout=3)
        release_network.set()
        await asyncio.wait_for(published.wait(), timeout=5)
    finally:
        release_network.set()
        worker._stopping.set()
        loop.cancel()
        with suppress(asyncio.CancelledError):
            await loop
    async with db_manager.session() as session:
        repo = MarketRepository(session)
        assert (await repo.get_page_snapshot_cache("independent")).payload_json == {"ok": 1}
        assert (await repo.get_page_snapshot_cache("btc-publication")).payload_json == {"ok": 1}


@pytest.mark.asyncio
async def test_dashboard_can_enter_its_own_publication_writer(precompute_db, monkeypatch):
    service = PrecomputeService()
    monkeypatch.setattr(service, "_cpu_is_idle", lambda: True)
    monkeypatch.setattr(module, "precompute_service", service)
    monkeypatch.setattr(settings, "precompute_enabled", True)
    monkeypatch.setattr(settings, "worker_profile", "desktop_light")
    monkeypatch.setattr(module.StorageMaintenanceService, "run", lambda *_: asyncio.sleep(0))
    published = asyncio.Event()
    native_wait_for = asyncio.wait_for

    async def python_311_wait_for(coro, timeout):
        # Python 3.11 wraps a coroutine in a distinct Task; 3.14 can await it inline.
        if getattr(getattr(coro, "cr_code", None), "co_name", "") == "process_next":
            coro = asyncio.create_task(coro)
        return await native_wait_for(coro, timeout)

    monkeypatch.setattr(module.asyncio, "wait_for", python_311_wait_for)

    async def dashboard(*, force):
        assert force
        async with db_manager.writer_session() as session:
            await MarketRepository(session).upsert_page_snapshot_cache(
                cache_key="btc-publication",
                page_type="btc_derivatives",
                payload_json={"ok": 1},
                status="ready",
            )
        published.set()

    monkeypatch.setattr(btc_derivatives_live_service, "dashboard", dashboard)
    await service.enqueue_hint(
        PrecomputeHintRequest(
            current_page="btc-derivatives",
            instrument_id="btc-usdt-perp",
            timeframe="1d",
            candidates=["btc_derivatives"],
            reason="user_refresh",
            priority=2,
        )
    )
    worker = module.PrecomputeWorker()
    loop = asyncio.create_task(worker._run_loop())
    try:
        await asyncio.wait_for(published.wait(), timeout=5)
    finally:
        worker._stopping.set()
        loop.cancel()
        with suppress(asyncio.CancelledError):
            await loop


@pytest.mark.asyncio
@pytest.mark.parametrize("has_lkg", [True, False])
async def test_failed_refresh_preserves_lkg_or_publishes_error(precompute_db, monkeypatch, has_lkg):
    service = PrecomputeService()
    monkeypatch.setattr(service, "_cpu_is_idle", lambda: True)
    monkeypatch.setattr(module, "precompute_service", service)
    monkeypatch.setattr(settings, "precompute_enabled", True)

    async def unavailable(*, force):
        raise RuntimeError("provider unavailable")

    monkeypatch.setattr(btc_derivatives_live_service, "dashboard", unavailable)
    receipt = await service.enqueue_hint(
        PrecomputeHintRequest(
            current_page="btc-derivatives",
            instrument_id="btc-usdt-perp",
            timeframe="1d",
            candidates=["btc_derivatives"],
            reason="user_refresh",
            priority=2,
        )
    )
    cache_key = receipt.queued_keys[0]
    if has_lkg:
        async with db_manager.writer_session() as session:
            await MarketRepository(session).upsert_page_snapshot_cache(
                cache_key=cache_key,
                page_type="btc_derivatives",
                status="ready",
                payload_json={"snapshot": "old"},
            )
    worker = module.PrecomputeWorker()
    assert not await service.process_next(
        None, run_task=worker._run_task, save_failure=worker._save_failure
    )
    assert (await service.task_status(cache_key)).status == "error"
    async with db_manager.session() as session:
        row = await MarketRepository(session).get_page_snapshot_cache(cache_key)
        if has_lkg:
            assert row.status == "ready" and row.payload_json == {"snapshot": "old"}
        else:
            assert row.status == "error" and row.last_error == "provider unavailable"


@pytest.mark.asyncio
async def test_cancelled_work_is_observable_and_can_be_requeued(precompute_db, monkeypatch):
    service = PrecomputeService()
    monkeypatch.setattr(service, "_cpu_is_idle", lambda: True)
    monkeypatch.setattr(module, "precompute_service", service)
    monkeypatch.setattr(settings, "precompute_enabled", True)
    started = asyncio.Event()

    async def blocked(*, force):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(btc_derivatives_live_service, "dashboard", blocked)
    request = PrecomputeHintRequest(
        current_page="btc-derivatives",
        instrument_id="btc-usdt-perp",
        timeframe="1d",
        candidates=["btc_derivatives"],
        reason="user_refresh",
        priority=2,
    )
    receipt = await service.enqueue_hint(request)
    key = receipt.queued_keys[0]
    worker = module.PrecomputeWorker()
    running = asyncio.create_task(
        service.process_next(None, run_task=worker._run_task, save_failure=worker._save_failure)
    )
    await asyncio.wait_for(started.wait(), timeout=5)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    state = await service.task_status(key)
    assert state.status == "error" and state.last_error == "precompute_cancelled"
    assert (await service.enqueue_hint(request)).status == "accepted"
    async with db_manager.writer_session() as session:
        await MarketRepository(session).upsert_page_snapshot_cache(
            cache_key="after-cancel", page_type="test", status="ready", payload_json={"ok": 1}
        )


@pytest.mark.asyncio
async def test_failed_write_rolls_back_before_error_publication(precompute_db, monkeypatch):
    service = PrecomputeService()
    monkeypatch.setattr(service, "_cpu_is_idle", lambda: True)
    monkeypatch.setattr(module, "precompute_service", service)
    monkeypatch.setattr(settings, "precompute_enabled", True)
    receipt = await service.enqueue_hint(
        PrecomputeHintRequest(
            current_page="market-structure",
            instrument_id="btc-usdt-perp",
            timeframe="1d",
            candidates=["structure"],
            reason="user_refresh",
            priority=2,
        )
    )
    key = receipt.queued_keys[0]

    prepared = object()

    async def fake_prepare(*_args):
        return prepared

    async def fail_after_write(repository, task, *, structure_inputs):
        assert structure_inputs is prepared
        await repository.upsert_page_snapshot_cache(
            cache_key=task.cache_key,
            page_type=task.page_type,
            status="ready",
            payload_json={"should_rollback": True},
        )
        raise RuntimeError("failed after write")

    monkeypatch.setattr(module, "prepare_candle_refresh", fake_prepare)
    monkeypatch.setattr(service, "_execute_task", fail_after_write)
    worker = module.PrecomputeWorker()
    assert not await service.process_next(
        None, run_task=worker._run_task, save_failure=worker._save_failure
    )
    async with db_manager.session() as session:
        row = await MarketRepository(session).get_page_snapshot_cache(key)
        assert row.status == "error" and row.payload_json == {}
        assert row.last_error == "failed after write"


@pytest.mark.asyncio
async def test_task_status_distinguishes_completion_unknown_and_prior_failure(monkeypatch):
    service = PrecomputeService()
    monkeypatch.setattr(service, "_cpu_is_idle", lambda: True)
    monkeypatch.setattr(settings, "precompute_enabled", True)
    monkeypatch.setattr(settings, "precompute_min_seconds_between_same_key", 0)
    request = PrecomputeHintRequest(
        current_page="btc-derivatives",
        instrument_id="btc-usdt-perp",
        timeframe="1d",
        candidates=["btc_derivatives"],
        reason="user_refresh",
        priority=2,
    )
    key = (await service.enqueue_hint(request)).queued_keys[0]
    assert (await service.task_status(key)).status == "queued"

    async def fail(_task):
        raise RuntimeError("source unavailable")

    async def ignore_failure(_task, _error):
        pass

    assert not await service.process_next(None, run_task=fail, save_failure=ignore_failure)
    assert (await service.task_status(key)).status == "error"
    assert (await service.enqueue_hint(request)).status == "accepted"
    started, release = asyncio.Event(), asyncio.Event()

    async def succeed(_task):
        started.set()
        await release.wait()

    running = asyncio.create_task(service.process_next(None, run_task=succeed))
    await asyncio.wait_for(started.wait(), timeout=5)
    assert (await service.task_status(key)).status == "running"
    release.set()
    assert await running
    assert (await service.task_status(key)).status == "completed"
    assert (await service.task_status("unknown-key")).status == "missing"
