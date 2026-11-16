from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.services.refresh_jobs import RefreshJobService


@pytest.mark.asyncio
async def test_refresh_job_is_deduped_and_reaches_success() -> None:
    service = RefreshJobService()
    calls = 0

    async def operation() -> dict[str, str]:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0)
        return {"cache_key": "btc-derivatives:dashboard"}

    first = service.enqueue(
        scope="btc_derivatives",
        dedupe_key="btc:default",
        operation=operation,
    )
    second = service.enqueue(
        scope="btc_derivatives",
        dedupe_key="btc:default",
        operation=operation,
    )

    assert second.job_id == first.job_id
    assert second.status in {"queued", "running"}
    completed = await service.wait(first.job_id, timeout_seconds=1)
    assert completed.status == "success"
    assert completed.result_cache_key == "btc-derivatives:dashboard"
    assert calls == 1


@pytest.mark.asyncio
async def test_refresh_job_records_failure_without_raising_to_status_reader() -> None:
    service = RefreshJobService()

    async def operation() -> None:
        raise RuntimeError("provider unavailable")

    receipt = service.enqueue(
        scope="btc_derivatives",
        dedupe_key="btc:failure",
        operation=operation,
    )
    completed = await service.wait(receipt.job_id, timeout_seconds=1)

    assert completed.status == "failed"
    assert completed.error == "provider unavailable"


@pytest.mark.asyncio
async def test_refresh_job_wait_timeout_returns_running_state() -> None:
    service = RefreshJobService()
    blocker = asyncio.Event()

    async def operation() -> None:
        await blocker.wait()

    receipt = service.enqueue(
        scope="btc_derivatives",
        dedupe_key="btc:slow",
        operation=operation,
    )
    state = await service.wait(receipt.job_id, timeout_seconds=0.01)

    assert state.status in {"queued", "running"}
    blocker.set()
    await service.wait(receipt.job_id, timeout_seconds=1)


@pytest.mark.asyncio
async def test_refresh_job_terminal_state_survives_service_restart(
    tmp_path: Path,
) -> None:
    state_path = tmp_path / "refresh_jobs.sqlite3"
    service = RefreshJobService(state_path=state_path)

    receipt = service.enqueue(
        scope="btc_derivatives",
        dedupe_key="btc:persisted",
        operation=lambda: {"cache_key": "btc:dashboard"},
    )
    completed = await service.wait(receipt.job_id, timeout_seconds=1)

    restored = RefreshJobService(state_path=state_path).status(receipt.job_id)

    assert completed.status == "success"
    assert restored.status == "success"
    assert restored.result_cache_key == "btc:dashboard"


@pytest.mark.asyncio
async def test_progress_is_monotone_persistent_and_terminal_snapshot_is_available(tmp_path):
    service = RefreshJobService(state_path=tmp_path / "jobs.sqlite3")
    blocker = asyncio.Event()

    async def operation():
        await blocker.wait()
        return {"cache_key": "research:btc", "snapshot_id": "research-price:known"}

    receipt = service.enqueue(scope="research_price", dedupe_key="btc:4h", operation=operation)
    await asyncio.sleep(0)
    service.report(receipt.job_id, phase="retrieving_history", progress=30)
    service.report(receipt.job_id, phase="calculating", progress=20)
    state = service.status(receipt.job_id)
    assert state.progress == 30 and state.phase == "calculating"
    with pytest.raises(ValueError):
        service.report(receipt.job_id, phase="bad", progress=101)
    blocker.set()
    completed = await service.wait(receipt.job_id, timeout_seconds=1)
    assert completed.progress == 100 and completed.phase == "completed"
    restored = RefreshJobService(state_path=tmp_path / "jobs.sqlite3").status(receipt.job_id)
    assert restored.result_snapshot_id == "research-price:known"
    service.report(receipt.job_id, phase="stale_callback", progress=50)
    assert service.status(receipt.job_id) == completed


@pytest.mark.asyncio
@pytest.mark.parametrize("started", [False, True])
async def test_shutdown_releases_queued_and_running_dedupe_keys(started):
    service = RefreshJobService()
    blocker = asyncio.Event()

    async def operation():
        await blocker.wait()

    receipt = service.enqueue(scope="research", dedupe_key="btc", operation=operation)
    if started:
        await asyncio.sleep(0)
    await service.shutdown()
    assert service.status(receipt.job_id).status == "failed"
    assert service.status(receipt.job_id).error_code == "refresh_cancelled"
    assert not service._tasks and not service._dedupe
