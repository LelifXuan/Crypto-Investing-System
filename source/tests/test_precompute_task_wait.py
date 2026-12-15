"""Task status waits are isolated from worker cancellation and from other readers."""

import asyncio

import pytest
from fastapi.testclient import TestClient

from app.api.dependencies import get_db_session
from app.api.v1.endpoints import precompute as endpoint
from app.core.config import settings
from app.main import create_app
from app.schemas.market import PrecomputeHintRequest
from app.services.precompute import PrecomputeService


@pytest.fixture
def jobs(monkeypatch):
    service = PrecomputeService()
    monkeypatch.setattr(settings, "precompute_enabled", True)
    monkeypatch.setattr(service, "_cpu_is_idle", lambda: True)
    return service


async def enqueue(jobs):
    receipt = await jobs.enqueue_hint(
        PrecomputeHintRequest(
            current_page="market-structure",
            instrument_id="hype-usdt-perp",
            timeframe="1d",
            candidates=["structure"],
            reason="structure_bundle_read",
            priority=4,
        )
    )
    return receipt.queued_keys[0]


@pytest.mark.asyncio
async def test_wait_on_queued_and_running_aliases_shares_only_completion(jobs):
    key = await enqueue(jobs)
    cancelled = asyncio.create_task(jobs.task_status(key, wait_ms=1500))
    await asyncio.sleep(0)
    assert not cancelled.done()
    assert (await jobs.task_status(key)).status == "queued"
    started, release = asyncio.Event(), asyncio.Event()

    async def run(_):
        started.set()
        await release.wait()

    worker = asyncio.create_task(jobs.process_next(None, run_task=run))
    await asyncio.wait_for(started.wait(), 1)
    # Running tasks remain serializable and authentication can still read status.
    alias = (await jobs.status()).model_dump(mode="json")["running_task"]["dedupe_key"]
    second = asyncio.create_task(jobs.task_status(alias, wait_ms=1500))
    assert (await jobs.task_status(key, wait_ms=5)).status == "running"
    cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled
    assert not second.done() and not worker.done()
    release.set()
    assert await worker
    assert (await asyncio.wait_for(second, 1)).status == "completed"
    assert (await asyncio.wait_for(jobs.task_status(key, wait_ms=1500), 1)).status == "completed"
    assert (await jobs.task_status("unknown", wait_ms=1500)).status == "missing"
    assert not jobs._completion_events


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_lock_retry_keeps_reader_until_terminal_failure(jobs, cancel):
    key = await enqueue(jobs)
    read = asyncio.create_task(jobs.task_status(key, wait_ms=1500))
    await asyncio.sleep(0)

    async def locked(_):
        raise RuntimeError("database is locked")

    async def fail(_):
        if cancel:
            raise asyncio.CancelledError
        raise RuntimeError("unavailable")

    assert not await jobs.process_next(None, run_task=locked)
    assert jobs._completion_events and not read.done()
    assert (await jobs.task_status(key)).status == "queued"
    if cancel:
        with pytest.raises(asyncio.CancelledError):
            await jobs.process_next(None, run_task=fail)
    else:
        assert not await jobs.process_next(None, run_task=fail)
    result = await asyncio.wait_for(read, 1)
    assert result.status == "error"
    assert result.last_error == ("precompute_cancelled" if cancel else "unavailable")
    assert not jobs._completion_events


@pytest.mark.asyncio
async def test_status_wait_endpoint_limits_and_legacy_mode(jobs, monkeypatch):
    monkeypatch.setattr(endpoint, "precompute_service", jobs)
    monkeypatch.setattr(settings, "single_user_mode", True)
    key = await enqueue(jobs)
    url = f"/api/v1/precompute/tasks/{key}"
    app = create_app(enable_lifespan=False)
    # Single-user auth and unauthenticated rejection need no SQL. Fail if
    # the endpoint attempts to query through this dependency while waiting.
    app.dependency_overrides[get_db_session] = lambda: object()
    with TestClient(app) as client:
        assert client.get(url).json()["status"] == "queued"
        assert not jobs._completion_events
        for invalid in (-1, 1501):
            assert client.get(url, params={"wait_ms": invalid}).status_code == 422
        assert client.get(url, params={"wait_ms": 5}).json()["status"] == "queued"
        assert len(jobs._completion_events) == 1
        workspace = "/api/v1/trading-workspace/opportunities/refresh/invalid"
        assert client.get(workspace, params={"wait_ms": 1501}).status_code == 422
        monkeypatch.setattr(settings, "single_user_mode", False)
        assert client.get(url, params={"wait_ms": 5}).status_code == 401
        other = PrecomputeService()
        await enqueue(other)
        monkeypatch.setattr(endpoint, "precompute_service", other)
        assert (await endpoint.get_precompute_task_status(key, wait_ms=100)).status == "queued"
        assert not other._completion_events
