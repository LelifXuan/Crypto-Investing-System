"""Weekly preview delivery, refresh upgrades and closed-history isolation."""

import asyncio
import json
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_order_flow_analysis import BASE, HOUR, IID, candle, sample, ts

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints import analysis
from app.services import order_flow_reader as reader
from app.services.order_flow import calculate_order_flow

MONDAY = BASE + 168 * HOUR


def hours(n):
    rows = sample([101] * n, start=MONDAY)
    for i in range(n):
        rows.candles[i] = candle(MONDAY + i * HOUR, 101, opening=100)
        rows.candles[i].source = "okx:history-candles"
    return rows


@pytest.fixture
def stored(tmp_path, monkeypatch):
    now = [MONDAY + 2 * HOUR]

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return now[0]

    data = sample([101])
    data.candles[0] = candle(BASE, 101, tf="1w", opening=100)
    data.candles[0].source = "okx:history-candles"
    data.intrabars = [candle(BASE + i * HOUR, 101, opening=100) for i in range(168)]
    for b in data.intrabars:
        b.source = "okx:history-candles"
    data.intrabar_quotes = {ts(b.ts_open): Decimal("1") for b in data.intrabars}
    data.quote_volumes[ts(BASE)] = Decimal("168")
    data.takers[ts(BASE)] = (Decimal(91), Decimal(77))
    data.preview = hours(1)
    old = calculate_order_flow(data, IID, "1w", MONDAY + HOUR)
    assert old.preview and old.bars[0].estimated
    path = tmp_path / "order-flow-v2" / f"{IID}-1w.json"
    reader._save(path, old)
    data.preview = hours(2)
    monkeypatch.setattr(reader, "datetime", Clock)
    monkeypatch.setattr(reader, "app_paths", SimpleNamespace(cache_dir=tmp_path))
    monkeypatch.setattr(reader, "settings", SimpleNamespace(research_external_reads_enabled=True))
    monkeypatch.setattr(reader, "load_order_flow", AsyncMock(return_value=data))
    monkeypatch.setattr(reader, "load_week_preview", AsyncMock(return_value=data.preview))
    return old, now, path


def test_preview_json_and_ndjson_preserve_closed_data_and_time(stored):
    old, now, _ = stored
    app = FastAPI()
    app.include_router(analysis.router)
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        "test", "tenant", "test", ["viewer"], True
    )
    url = "/analysis/order-flow"
    params = {"instrument_id": IID}
    content = app.openapi()["paths"][url]["get"]["responses"]["200"]["content"]
    assert set(content) == {"application/json", "application/x-ndjson"}
    with TestClient(app) as client:
        r = client.get(url, params={**params, "stream": True})
        assert (
            r.headers["content-type"] == "application/x-ndjson"
            and r.headers["cache-control"] == "no-store"
        )
        a, b = [json.loads(line) for line in r.iter_lines()]
        assert a == {"complete": False, "snapshot": old.model_dump(mode="json") | {"preview": None}}
        assert b["complete"] and b["snapshot"]["preview"]["reported"] == "40"
        assert b["snapshot"]["preview_checked_at"] == b["snapshot"]["preview"]["close_at"]
        assert a["snapshot"] == b["snapshot"] | {"preview": None, "preview_checked_at": None}
        assert client.get(url, params=params).json() == b["snapshot"]
        assert client.get(url, params=params | {"stream": True}).json() == b
    reader.load_week_preview.assert_awaited_once_with(IID, MONDAY, now[0])
    reader.load_order_flow.assert_not_awaited()


@pytest.mark.parametrize("fault", ["missing", "timeout", "mismatch", "disabled"])
async def test_closed_chart_survives_missing_preview_and_limits_retries(stored, fault):
    old, now, _ = stored
    fetch = reader.load_week_preview
    if fault == "missing":
        fetch.return_value = None
    elif fault == "timeout":
        fetch.side_effect = TimeoutError
    elif fault == "mismatch":
        fetch.return_value.quote_volumes[ts(MONDAY)] += Decimal(1)
    else:
        reader.settings.research_external_reads_enabled = False
    for delay in [0, 14, 1]:
        now[0] += timedelta(minutes=delay)
        report = await reader.read_order_flow(IID, "1w")
        assert report.status == "ready" and report.bars == old.bars
        assert report.preview is None and report.generated_at == old.generated_at
    assert fetch.await_count == (0 if fault == "disabled" else 2)
    reader.load_order_flow.assert_not_awaited()


async def test_preview_shared_waiter_cancel_and_manual_full_upgrade(stored):
    old, now, _ = stored
    started, release = asyncio.Event(), asyncio.Event()

    async def hold(*args):
        started.set()
        await release.wait()
        return hours(2)

    reader.load_week_preview.side_effect = hold
    first = reader.stream_order_flow(IID, "1w")
    assert not (await anext(first)).complete
    await started.wait()
    second = reader.stream_order_flow(IID, "1w")
    assert not (await anext(second)).complete
    await first.aclose()
    force = asyncio.create_task(reader.read_order_flow(IID, "1w", force=True))
    await asyncio.sleep(0.03)
    reader.load_order_flow.assert_not_awaited()
    release.set()
    last = await anext(second)
    assert last.complete and last.snapshot.generated_at == old.generated_at
    await second.aclose()
    upgraded = await force
    assert upgraded.generated_at == now[0] and upgraded.preview
    reader.load_week_preview.assert_awaited_once()
    reader.load_order_flow.assert_awaited_once()


@pytest.mark.parametrize("offset", [3, 168])
async def test_new_boundary_during_preview_drops_earlier_hour(stored, offset):
    _, now, path = stored
    before = path.read_bytes()

    async def rollover(*args):
        now[0] = MONDAY + offset * HOUR
        return hours(2)

    reader.load_week_preview.side_effect = rollover
    result = await reader.read_order_flow(IID, "1w")
    assert result.status == ("ready" if offset == 3 else "stale")
    assert result.preview is None and path.read_bytes() == before


async def test_first_hour_and_incomplete_weekly_history(stored):
    old, now, path = stored
    now[0] = MONDAY + timedelta(minutes=31)
    old.generated_at = MONDAY
    old.preview = None
    reader._save(path, old)
    assert (await reader.read_order_flow(IID, "1w")).status == "ready"
    reader.load_week_preview.assert_not_awaited()
    reader.load_order_flow.assert_not_awaited()
    old.bars[-1].estimated = None
    assert reader._refresh_mode(old, now[0], False) == "full"


async def test_cold_stream_shares_primary_without_publishing_partial_history(stored):
    _, _, path = stored
    path.unlink()
    source = reader.load_order_flow
    release = asyncio.Event()

    async def hold(iid, tf, on_primary):
        on_primary(source.return_value)
        await release.wait()
        return source.return_value

    source.side_effect = hold
    a = reader.stream_order_flow(IID, "1w")
    b = reader.stream_order_flow(IID, "1w")
    first = await asyncio.wait_for(anext(a), 3)
    assert first == await asyncio.wait_for(anext(b), 3)
    assert first.primary_only and not first.complete and not path.exists()
    early = first.snapshot
    assert not early.preview and not early.review and not early.patterns
    assert {s.basis for s in early.stats} == {"reported", "cvd"}
    assert early.bars[-1].estimated is None and early.bars[-1].cvd == "14"
    await a.aclose()
    simple = asyncio.create_task(reader.read_order_flow(IID, "1w"))
    await asyncio.sleep(0.03)
    assert not simple.done() and not path.exists()
    release.set()
    last = await anext(b)
    await b.aclose()
    assert last.complete and not last.primary_only
    assert last.snapshot == await simple
    assert last.snapshot.preview and last.snapshot.review and last.snapshot.bars[-1].estimated
    assert json.loads(path.read_bytes()) == last.snapshot.model_dump(mode="json")
    source.assert_awaited_once()


@pytest.mark.parametrize("mode", ["manual", "rollover", "unreliable"])
async def test_no_partial_frame_on_force_expiry_or_unreliable_history(stored, mode):
    _, now, path = stored
    path.unlink()
    source = reader.load_order_flow

    async def hold(iid, tf, on_primary):
        data = source.return_value
        if mode == "rollover":
            now[0] += 168 * HOUR
        if mode == "unreliable":
            data.takers.clear()
        on_primary(data)
        await asyncio.sleep(0.03)
        return data

    source.side_effect = hold
    frames = [f async for f in reader.stream_order_flow(IID, "1w", force=mode == "manual")]
    assert len(frames) == 1 and frames[0].complete and not frames[0].primary_only
    assert (frames[0].snapshot.status == "ready") == (mode == "manual")
