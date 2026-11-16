"""The promoted bounded client retains failed bytes and closes on cancel/timeout."""

import asyncio
import json

import httpx
import pytest
from test_research_eth_staking import NOW, fixture

from app.integrations.eth_staking_public import ETHStakingClient, StakingRate, StakingSourceError


def client(fault=None, **kwargs):
    state = {"calls": 0, "clients": [], "packets": []}

    async def handle(request):
        state["calls"] += 1
        assert request.method == "GET" and request.url.host == "ethereum-beacon-api.publicnode.com"
        assert not request.headers.get("Authorization")
        if fault == "slow":
            await asyncio.sleep(0.1)
        if fault == "denied":
            return httpx.Response(403, content=b"unavailable")
        if fault == "retry" or fault == "transient" and state["calls"] == 1:
            return httpx.Response(503, headers={"Retry-After": "0"}, content=b"try later")
        if fault == "oversized":
            return httpx.Response(200, content=b"x" * (4 * 1024 * 1024 + 1))
        if fault == "duplicate":
            return httpx.Response(200, content=b'{"data":{},"data":{}}')
        path = request.url.path
        key = (
            "genesis"
            if path.endswith("/genesis")
            else "header"
            if path.endswith("/finalized")
            else "validators"
            if path.endswith("/validators")
            else "pending"
        )
        if key == "validators":
            assert dict(request.url.params) == {"status": "withdrawal_possible"}
        return httpx.Response(200, json=fixture()[key])

    def factory():
        c = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        state["clients"].append(c)
        return c

    def observer(*packet):
        state["packets"].append(packet)

    return ETHStakingClient(
        clock=lambda: NOW, observer=observer, factory=factory, rate=StakingRate(0), **kwargs
    ), state


async def test_native_scope_and_compact_normalization_preserve_full_originals():
    c, s = client()
    facts = await c.fetch()
    assert len(facts) == 2 and len(s["packets"]) == 4
    assert all(p[3] == 200 and not p[5] and json.loads(p[2]) for p in s["packets"])
    assert all(len(raw) < 3000 for _, raw in facts)
    assert all(c.is_closed for c in s["clients"])


@pytest.mark.parametrize(
    "fault,error",
    [
        ("denied", "http_403"),
        ("retry", "http_503"),
        ("oversized", "size_exceeded"),
        ("duplicate", "duplicate_field"),
    ],
)
async def test_invalid_or_failed_responses_never_yield_empty_success(fault, error):
    c, s = client(fault)
    with pytest.raises(ValueError, match=error):
        await c.fetch()
    assert all(c.is_closed for c in s["clients"])
    assert len(s["packets"]) == (3 if fault == "retry" else 1)
    if fault == "oversized":
        assert len(s["packets"][0][2]) == 4 * 1024 * 1024 and s["packets"][0][5]


async def test_retry_keeps_failed_original_then_publishes_both_metrics():
    c, s = client("transient")
    rows = await c.fetch()
    assert len(rows) == 2 and [p[3] for p in s["packets"]] == [503, 200, 200, 200, 200]


async def test_total_deadline_releases_transport_without_gc():
    c, s = client("slow", deadline=0.01)
    with pytest.raises(StakingSourceError, match="deadline"):
        await c.fetch()
    assert all(c.is_closed for c in s["clients"])


async def test_cancel_releases_transport_without_gc():
    c, s = client("slow")
    task = asyncio.create_task(c.fetch())
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert all(c.is_closed for c in s["clients"])
