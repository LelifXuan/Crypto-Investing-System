"""One real-time request, cumulative snapshots, and an unchanged JSON/replay contract."""

import asyncio
import json
from collections import Counter
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_equity_flow import NOW, parse, raw

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints.analysis import get_equity_flows, router
from app.schemas.equity_flow import (
    EastmoneyDay,
    EquityPriceDay,
    ShortPositionDay,
    ShortVolumeDay,
    SourceState,
)
from app.services import equity_flow as flow

PATH = "/analysis/equity-flows"


def source_result(kind):
    day = NOW.date()
    rows = {
        "coinglass": parse(raw()),
        "prices": [
            EquityPriceDay(day="2026-12-10", open=10, high=11, low=9, close=10, volume=2),
            EquityPriceDay(day=day, open=10, high=12, low=9, close=12, volume=3),
        ],
        "short_volume": [ShortVolumeDay(day=day, short="12.123456789012", total=20)],
        "short_interest": [ShortPositionDay(day=day, short=9)],
        "eastmoney": [
            EastmoneyDay(day=day, close=12, main=0, extra_large=0, large=0, medium=0, small=0)
        ],
    }[kind]
    return SourceState(
        source=kind, status="ready", through=day, count=len(rows), fetched_at=NOW
    ), rows


async def test_partial_frames_arrive_before_slow_reads_and_rejoin_prices(monkeypatch):
    gates = {k: asyncio.Event() for k in flow.READERS}
    requests = []

    async def read(kind, symbol, force):
        requests.append((kind, symbol, force))
        await gates[kind].wait()
        if kind == "eastmoney":
            return SourceState(source=kind, status="unavailable"), []
        return source_result(kind)

    monkeypatch.setattr(flow, "read_series", read)
    response = await get_equity_flows(
        archive_only=False, as_of=None, instrument_id="xmu-usdt", force=True, stream=True
    )
    lines = response.body_iterator

    async def release(*kinds):
        for kind in kinds:
            gates[kind].set()
        line = await asyncio.wait_for(anext(lines), timeout=3)
        assert line.endswith("\n") and line.count("\n") == 1
        return json.loads(line)

    first = await release("coinglass")
    assert not first["complete"] and first["snapshot"]["status"] == "partial"
    assert [s["source"] for s in first["snapshot"]["sources"]] == ["coinglass"]
    assert first["snapshot"]["flows"][0]["total"]["net"] == "-20"
    assert first["snapshot"]["flows"][0]["change_pct"] is None
    assert first["snapshot"]["windows"][0]["comparable"] == 0

    second = await release("short_volume")
    assert not second["complete"]
    assert second["snapshot"]["short_volume"][0]["short"] == "12.123456789012"
    assert second["snapshot"]["flows"] == first["snapshot"]["flows"]
    assert second["snapshot"]["prices"] == []

    priced = await release("prices")
    assert not priced["complete"]
    assert Decimal(priced["snapshot"]["flows"][0]["change_pct"]) == 20
    assert priced["snapshot"]["windows"][0]["up_out"] == 1

    last = await release("short_interest", "eastmoney")
    assert last["complete"] and last["snapshot"]["status"] == "partial"
    assert [s["source"] for s in last["snapshot"]["sources"]] == list(flow.READERS)
    assert last["snapshot"]["sources"][-1]["status"] == "unavailable"
    assert last["snapshot"]["short_interest"][0]["short"] == "9"
    assert [line async for line in lines] == []
    assert Counter(requests) == Counter((k, "MU", True) for k in flow.READERS)
    expected = await flow.equity_flows("xmu-usdt", force=True)
    assert last["snapshot"] == expected.model_dump(mode="json")


@pytest.mark.parametrize("cancel_wait", [True, False])
async def test_disconnected_consumer_releases_waiters_but_not_shared_read(monkeypatch, cancel_wait):
    shared = asyncio.get_running_loop().create_future()
    waiting = set()

    async def read(kind, symbol, force):
        if kind == "short_interest":
            return source_result(kind)
        waiting.add(kind)
        try:
            return await asyncio.shield(shared)
        finally:
            waiting.remove(kind)

    monkeypatch.setattr(flow, "read_series", read)
    response = await get_equity_flows(
        archive_only=False, as_of=None, instrument_id="xwdc-usdt", stream=True, force=False
    )
    lines = response.body_iterator
    first = json.loads(await asyncio.wait_for(anext(lines), timeout=3))
    assert not first["complete"] and first["snapshot"]["short_interest"]
    assert waiting == set(flow.READERS) - {"short_interest"}
    if cancel_wait:
        next_line = asyncio.create_task(anext(lines))
        await asyncio.sleep(0)
        next_line.cancel()
        with pytest.raises(asyncio.CancelledError):
            await next_line
    else:
        await lines.aclose()
    assert not waiting
    assert not shared.done()
    shared.cancel()


def test_route_json_stream_openapi_and_restricted_reads(monkeypatch):
    calls = []

    async def read(kind, symbol, force):
        calls.append((kind, symbol, force))
        return source_result(kind)

    monkeypatch.setattr(flow, "read_series", read)
    app = FastAPI()
    app.include_router(router)
    user = CurrentUser("test", "tenant", "test", ["viewer"], True)
    app.dependency_overrides[get_current_user] = lambda: user
    params = {"instrument_id": "xamd-usdt", "stream": True}
    with TestClient(app) as client:
        for invalid in [{"archive_only": True}, {"as_of": NOW.isoformat()}]:
            assert client.get(PATH, params=params | invalid).status_code == 422
        unsupported = client.get(PATH, params=params | {"instrument_id": "btc-usdt-perp"})
        assert len(unsupported.text.splitlines()) == 1
        assert unsupported.json()["complete"]
        assert unsupported.json()["snapshot"]["status"] == "unsupported"
        user.roles.clear()
        assert client.get(PATH, params=params).status_code == 403
        user.roles.append("viewer")
        assert not calls

        stream = client.get(PATH, params=params)
        assert stream.headers["content-type"] == "application/x-ndjson"
        assert stream.headers["cache-control"] == "no-store"
        assert len(stream.text.splitlines()) == 1
        assert Counter(calls) == Counter((k, "AMD", False) for k in flow.READERS)
        ordinary = client.get(PATH, params={"instrument_id": "xamd-usdt"})
        assert ordinary.headers["content-type"] == "application/json"
        assert ordinary.json()["status"] == "ready"
        assert stream.json() == {"complete": True, "snapshot": ordinary.json()}

        schema = client.get("/openapi.json").json()
        spec = schema["paths"][PATH]["get"]
        assert any(p["name"] == "stream" and not p["required"] for p in spec["parameters"])
        content = spec["responses"]["200"]["content"]
        frame = content["application/x-ndjson"]["schema"]
        assert set(frame["required"]) == {"snapshot", "complete"}
        assert frame["properties"]["snapshot"] == content["application/json"]["schema"]
        assert "EquityFlowRead" in schema["components"]["schemas"]


@pytest.mark.parametrize("only_prices", [True, False])
async def test_intermediate_failure_never_repeats_or_empties_a_chart(monkeypatch, only_prices):
    async def read(kind, symbol, force):
        first = "prices" if only_prices else "coinglass"
        if kind == first:
            return source_result(kind)
        # Failure metadata cannot trigger an otherwise empty update.
        if kind != "short_interest":
            await failure.wait()
            return SourceState(source=kind, status="unavailable"), []
        await final.wait()
        return source_result(kind)

    failure, final = asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(flow, "read_series", read)
    frames = flow.stream_equity_flows("xmu-usdt")
    if not only_prices:
        first = await asyncio.wait_for(anext(frames), timeout=3)
        assert not first.complete and first.snapshot.flows
    failure.set()
    # Wait for every provider except the final one to return before releasing it.
    next_frame = asyncio.create_task(anext(frames))
    await asyncio.wait({next_frame}, timeout=0.05)
    assert not next_frame.done()
    final.set()
    last = await asyncio.wait_for(next_frame, timeout=3)
    assert last.complete and last.snapshot.status == "partial"
    assert len(last.snapshot.sources) == len(flow.READERS)
    assert [f async for f in frames] == []
