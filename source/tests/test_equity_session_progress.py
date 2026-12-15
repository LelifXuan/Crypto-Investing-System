"""Sessions can show a verified token trace before the independent US stock close."""

import asyncio
import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_equity_sessions import FRIDAY, HOUR, IID, bundle, stocks

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints import analysis
from app.schemas.equity_flow import EquityPriceDay, SourceState
from app.services import equity_flow_reader as reader
from app.services import equity_sessions as gaps

NOW = FRIDAY + 75 * HOUR
PATH = "/analysis/equity-flows/sessions"


@pytest.fixture
def clock(monkeypatch):
    time = [NOW]

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return time[0]

    monkeypatch.setattr(gaps, "datetime", Clock)
    monkeypatch.setattr(reader, "datetime", Clock)
    return time


def prices():
    return SourceState(
        source="prices", status="ready", count=2, through=NOW.date(), fetched_at=NOW
    ), stocks()


def test_stream_schema_terminal_and_json_share_scope_and_data(clock, monkeypatch):
    app = FastAPI()
    app.include_router(analysis.router)
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        "test", "tenant", "test", ["viewer"], True
    )
    session = AsyncMock()
    app.dependency_overrides[analysis.get_db_session] = lambda: session
    read = AsyncMock(return_value=bundle())
    monkeypatch.setattr(analysis, "_read_analysis", read)
    source = AsyncMock(return_value=prices())
    monkeypatch.setattr(gaps, "read_series", source)
    params = dict(instrument_id=IID, stream=True)
    with TestClient(app) as client:
        for invalid in (dict(as_of=NOW.isoformat()), dict(instrument_id="xqqq-usdt")):
            assert client.get(PATH, params=params | invalid).status_code == 422
        read.assert_not_called()
        data = client.get(PATH, params={"instrument_id": IID}).json()
        streamed = client.get(PATH, params=params)
        assert streamed.headers["content-type"] == "application/x-ndjson"
        assert (
            streamed.headers["cache-control"] == "no-store"
            and streamed.headers["x-accel-buffering"] == "no"
        )
        assert [json.loads(line) for line in streamed.iter_lines()] == [
            {"complete": True, "snapshot": data}
        ]
        assert data["rows"][0]["stock_gap_pct"] == "-2"
        read.return_value = bundle("missing")
        frame = client.get(PATH, params=params).json()
        assert frame["complete"] and frame["snapshot"]["status"] == "warming"
        assert source.await_count == 2 and session.rollback.await_count == 3
        content = app.openapi()["paths"][PATH]["get"]["responses"]["200"]["content"]
        assert (
            content["application/x-ndjson"]["schema"]["properties"]["snapshot"]
            == content["application/json"]["schema"]
        )


@pytest.mark.parametrize("outcome", ["ready", "stale", "rollover", "cancel"])
async def test_progress_fills_stock_only_if_available_and_cancels_own_waiter(
    clock, monkeypatch, outcome
):
    started = asyncio.Event()
    finished = asyncio.Event()
    release = asyncio.Event()

    async def read(kind, symbol):
        assert (kind, symbol) == ("prices", "MU")
        started.set()
        try:
            await release.wait()
            meta, rows = prices()
            if outcome == "stale":
                meta.status = "stale"
            return meta, rows
        finally:
            finished.set()

    monkeypatch.setattr(gaps, "_PREVIEW_SECONDS", 0)
    monkeypatch.setattr(gaps, "read_series", read)
    frames = gaps.stream_session_gaps(IID, bundle())
    first = await anext(frames)
    await asyncio.wait_for(started.wait(), timeout=2)
    assert not first.complete and first.snapshot.status == "ready"
    assert first.snapshot.prices_through is None
    assert first.snapshot.rows[0].token_pct == 68
    assert all(
        r.stock_gap_pct is r.stock_close is r.stock_open is None for r in first.snapshot.rows
    )
    if outcome == "cancel":
        await frames.aclose()
        assert finished.is_set()
        return
    if outcome == "rollover":
        clock[0] += HOUR
    release.set()
    last = await anext(frames)
    assert last.complete and finished.is_set()
    assert [f async for f in frames] == []
    if outcome == "rollover":
        assert last.snapshot.status == "unavailable" and not last.snapshot.rows
    else:
        assert last.snapshot.rows[0].hourly_pct == first.snapshot.rows[0].hourly_pct
        if outcome == "ready":
            assert last.snapshot.rows[0].stock_gap_pct == -2
        else:
            assert last.snapshot == first.snapshot


async def test_reader_shares_price_fetch_across_cash_and_cancelled_session(
    clock, monkeypatch, tmp_path
):
    monkeypatch.setattr(
        reader, "app_paths", SimpleNamespace(cache_dir=tmp_path, data_dir=tmp_path / "data")
    )
    monkeypatch.setattr(reader, "settings", SimpleNamespace(research_external_reads_enabled=True))
    monkeypatch.setattr(gaps, "_PREVIEW_SECONDS", 0)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def fetch(symbol):
        entered.set()
        await release.wait()
        return stocks()

    price_read = AsyncMock(side_effect=fetch)
    monkeypatch.setitem(reader.READERS, "prices", (price_read, EquityPriceDay))
    frames = gaps.stream_session_gaps(IID, bundle())
    assert not (await anext(frames)).complete
    await asyncio.wait_for(entered.wait(), timeout=3)
    await frames.aclose()
    parent = asyncio.create_task(reader.read_series("prices", "MU"))
    release.set()
    state, rows = await parent
    assert rows == stocks() and state.status == "ready"
    price_read.assert_awaited_once_with("MU")
