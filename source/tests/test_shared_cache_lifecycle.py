"""Shared caches retain LKG and fence invalidated or cancelled requests."""

import asyncio
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.cache.shared_query_cache import SharedQueryCache
from app.services.strategy_signal.service import StrategySignalService


@pytest.mark.asyncio
async def test_cancelled_owner_restarts_work_for_other_cache_readers():
    cache = SharedQueryCache()
    started, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def producer():
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return {"value": [1]}

    first = asyncio.create_task(cache.get_or_set("key", 30, producer))
    await started.wait()
    second = asyncio.create_task(cache.get_or_set("key", 30, producer))
    await asyncio.sleep(0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    release.set()
    result = await second
    result["value"].append(2)
    assert calls == 2
    assert await cache.get("key") == {"value": [1]}


@pytest.mark.asyncio
async def test_surviving_reader_uses_its_own_producer_after_owner_cancellation():
    cache = SharedQueryCache()
    started, stopped = asyncio.Event(), asyncio.Event()

    async def owner_producer():
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    survivor_producer = AsyncMock(return_value={"session": "survivor"})
    owner = asyncio.create_task(cache.get_or_set("key", 30, owner_producer))
    await started.wait()
    survivor = asyncio.create_task(cache.get_or_set("key", 30, survivor_producer))
    await asyncio.sleep(0)
    owner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await owner
    assert stopped.is_set()
    assert await asyncio.wait_for(survivor, timeout=1) == {"session": "survivor"}
    survivor_producer.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancelling_joiner_does_not_cancel_the_owner():
    cache = SharedQueryCache()
    started, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def producer():
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return {"value": 1}

    owner = asyncio.create_task(cache.get_or_set("key", 30, producer))
    await started.wait()
    joiner = asyncio.create_task(cache.get_or_set("key", 30, producer))
    await asyncio.sleep(0)
    joiner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await joiner
    release.set()
    assert await owner == {"value": 1}
    assert calls == 1


@pytest.mark.asyncio
async def test_cancelling_only_reader_drains_the_owned_producer():
    cache = SharedQueryCache()
    started, stopped = asyncio.Event(), asyncio.Event()

    async def producer():
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    owner = asyncio.create_task(cache.get_or_set("key", 30, producer))
    await started.wait()
    owner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await owner
    assert stopped.is_set()
    assert "key" not in cache._inflight
    assert await cache.get_or_set("key", 30, AsyncMock(return_value={"new": True})) == {"new": True}


@pytest.mark.asyncio
async def test_cancelled_old_owner_cannot_discard_a_newer_cache_value():
    cache = SharedQueryCache()
    started = asyncio.Event()

    async def producer():
        started.set()
        await asyncio.Event().wait()

    owner = asyncio.create_task(cache.get_or_set("key", 30, producer))
    await started.wait()
    await cache.set("key", {"version": "new"}, 30)
    owner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await owner
    assert await cache.get("key") == {"version": "new"}


@pytest.mark.asyncio
async def test_independently_cancelled_producer_does_not_retry_forever():
    cache = SharedQueryCache()

    async def producer():
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(cache.get_or_set("key", 30, producer), timeout=1)


@pytest.mark.parametrize("operation", ["invalidate", "clear", "set"])
@pytest.mark.asyncio
async def test_invalidated_inflight_producer_cannot_replace_new_data(operation):
    cache = SharedQueryCache()
    started, release = asyncio.Event(), asyncio.Event()

    async def old():
        started.set()
        await release.wait()
        return {"version": "old"}

    first = asyncio.create_task(cache.get_or_set("page:a", 30, old))
    await started.wait()
    if operation == "invalidate":
        await cache.invalidate_prefix("page:")
    elif operation == "clear":
        await cache.clear()
    if operation == "set":
        await cache.set("page:a", {"version": "new"}, 30)
    else:
        assert await cache.get_or_set("page:a", 30, AsyncMock(return_value={"version": "new"})) == {
            "version": "new"
        }
    release.set()
    assert await first == {"version": "old"}
    assert await cache.get("page:a") == {"version": "new"}


@pytest.mark.asyncio
async def test_strategy_refresh_failure_retains_published_snapshot(monkeypatch):
    repo = SimpleNamespace(
        get_page_snapshot_cache=AsyncMock(
            return_value=SimpleNamespace(status="ready", payload_json={"snapshot_id": "lkg"})
        ),
        upsert_page_snapshot_cache=AsyncMock(),
    )
    service = StrategySignalService(repo)
    monkeypatch.setattr(
        service, "build_bundle_uncached", AsyncMock(side_effect=ValueError("missing dependency"))
    )
    with pytest.raises(ValueError, match="missing dependency"):
        await service.refresh_bundle("btc-usdt-perp", "1d")
    repo.upsert_page_snapshot_cache.assert_not_awaited()


def test_browser_response_cache_fences_late_results_and_preserves_new_inflight():
    source = Path(__file__).resolve().parents[1] / "app/static/core/api.js"
    script = r"""
      import fs from 'node:fs'; import assert from 'node:assert/strict';
      global.window={location:{origin:'http://test'},setTimeout,clearTimeout};
      const pending=[];
      global.fetch=async()=>new Promise(resolve=>pending.push(value=>resolve(
        {ok:true,json:async()=>value})));
      const code=fs.readFileSync(process.argv[1]).toString('base64');
      const {requestJson,invalidateCache}=await import('data:text/javascript;base64,'+code);
      const old=requestJson('/card',{ttl:60});
      invalidateCache('/card');
      const fresh=requestJson('/card',{ttl:60});
      assert.equal(pending.length,2);
      pending[0]({value:'old'}); await old;
      const join=requestJson('/card',{ttl:60});
      assert.equal(pending.length,2,'old cleanup must not remove the newer in-flight slot');
      pending[1]({value:'new'}); await fresh; await join;
      assert.deepEqual(await requestJson('/card',{ttl:60}),{value:'new'});
      const slow=requestJson('/force',{ttl:60});
      const fast=requestJson('/force',{ttl:60,force:true});
      pending[3]({value:'fresh'}); await fast;
      pending[2]({value:'stale'}); await slow;
      assert.deepEqual(await requestJson('/force',{ttl:60}),{value:'fresh'});
      const controller=new AbortController();
      const cancelled=requestJson('/aborted',{ttl:60,signal:controller.signal});
      controller.abort(); pending[4]({value:'must not cache'});
      await assert.rejects(cancelled,{name:'AbortError'});
      const retry=requestJson('/aborted',{ttl:60});
      assert.equal(pending.length,6); pending[5]({value:'ok'}); await retry;
    """
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script, str(source)],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stdout + result.stderr
