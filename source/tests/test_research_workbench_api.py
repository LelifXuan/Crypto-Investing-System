from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import httpx
import pytest
from fastapi import FastAPI
from test_research_price import candle
from test_research_publication import Client  # noqa: F401
from test_research_publication import publisher as publisher

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints import research
from app.schemas.research import ResearchHistory, ResearchSeries
from app.services.refresh_jobs import RefreshJobService
from app.services.research_workbench import ResearchWorkbenchService


def current_history(series):
    now = datetime.now(timezone.utc)
    # This synthetic provider has already published the latest closed bar.
    # Subtracting two minutes disagreed with the service's 90-second grace and
    # made the ready assertion fail 90–120 seconds after each 4H boundary.
    last_close = (int(now.timestamp() * 1000) // series.duration_ms) * series.duration_ms
    bars = tuple(
        candle(i).model_copy(update={"ts_open": last_close - (200 - i) * series.duration_ms})
        for i in range(200)
    )
    return ResearchHistory(
        series=series,
        candles=bars,
        received_at=now,
        source_url="https://www.okx.com/api/v5/market/history-candles",
    )


@pytest.fixture
async def api(publisher):
    jobs = RefreshJobService()
    service = ResearchWorkbenchService(publisher, jobs)
    app = FastAPI()
    app.include_router(research.router, prefix="/api/v1")
    app.dependency_overrides[research.get_research_workbench] = lambda: service
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="researcher", tenant_id="local", username="local", roles=["analyst"], is_active=True
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client, service, app
    for task in jobs._tasks.values():
        if not task.done():
            task.cancel()
    await asyncio.gather(*jobs._tasks.values(), return_exceptions=True)


async def test_cold_read_tracks_eight_deduped_jobs_without_synchronous_history_build(
    api, monkeypatch
):
    client, service, _ = api
    blocked = asyncio.Event()
    calls = []

    async def refresh(series, **kwargs):
        calls.append(series.key)
        await blocked.wait()
        return {"cache_key": series.key}

    monkeypatch.setattr(service.publications, "refresh", refresh)
    a = await client.get("/api/v1/research/workbench")
    b = await client.get("/api/v1/research/workbench")
    assert a.status_code == b.status_code == 200
    first, second = a.json(), b.json()
    assert len(first["prices"]) == 8
    assert {row["status"] for row in first["prices"]} == {"building"}
    assert all(row["snapshot"] is None for row in first["prices"])
    assert [row["refresh"]["job_id"] for row in first["prices"]] == [
        row["refresh"]["job_id"] for row in second["prices"]
    ]
    response = await client.post("/api/v1/research/refresh", json={"asset": "BTC"})
    assert response.status_code == 202
    assert len(response.json()["jobs"]) == 2
    assert response.json()["jobs"][0]["job_id"] == first["prices"][0]["refresh"]["job_id"]
    blocked.set()
    for row in first["prices"]:
        assert (
            await service.jobs.wait(row["refresh"]["job_id"], timeout_seconds=1)
        ).status == "success"
    assert len(calls) == 8


async def test_published_snapshot_and_display_window_are_read_only_and_lossless(api):
    client, service, app = api
    series = ResearchSeries(asset="BTC", timeframe="4h")
    await service.publications.refresh(
        series, client=Client(service.publications, current_history(series))
    )
    view = await service.price(series)
    assert view.status == "ready" and view.refresh is None
    assert not view.trend_systems.confirmed
    assert view.trend_systems.vegas_maturity == "immature"
    snapshot_id = view.snapshot.snapshot_id
    a = await client.get(f"/api/v1/research/snapshots/{snapshot_id}")
    small = await client.get(f"/api/v1/research/snapshots/{snapshot_id}/candles?limit=20")
    large = await client.get(f"/api/v1/research/snapshots/{snapshot_id}/candles?limit=120")
    b = await client.get(f"/api/v1/research/snapshots/{snapshot_id}")
    assert a.status_code == small.status_code == large.status_code == 200
    assert a.json() == b.json()
    assert len(small.json()) == 20 and len(large.json()) == 120
    small_chart = await client.get(f"/api/v1/research/snapshots/{snapshot_id}/chart?limit=20")
    large_chart = await client.get(f"/api/v1/research/snapshots/{snapshot_id}/chart?limit=120")
    assert small_chart.status_code == large_chart.status_code == 200
    chart = large_chart.json()
    assert chart["points"][-20:] == small_chart.json()["points"]
    assert chart["input_hash"] == a.json()["analysis"]["input_hash"]
    assert chart["points"][-1]["ema"]["676"] is None
    assert chart["points"][-1]["ema"]["90"] == a.json()["analysis"]["ema"]["90"]["value"]
    assert not service.jobs._tasks, "immutable chart reads created a refresh job"
    assert all(isinstance(row["close"], str) and row["closed"] for row in large.json())
    assert (await client.get("/api/v1/research/snapshots/absent")).status_code == 404
    assert (
        await client.get(f"/api/v1/research/snapshots/{snapshot_id}/candles?limit=1")
    ).status_code == 422
    schema = app.openapi()
    assert "/api/v1/research/workbench" in schema["paths"]
    assert "ResearchPriceSnapshot" in schema["components"]["schemas"]


async def test_observation_route_fixed_snapshot_cutoff_and_openapi_are_read_only(api):
    client, service, app = api
    series = ResearchSeries(asset="BTC", timeframe="4h")
    await service.publications.refresh(
        series, client=Client(service.publications, current_history(series))
    )
    snapshot, _ = await service.publications.read(series)
    params = {
        "product": "SPOT",
        "snapshot_id": snapshot.snapshot_id,
        "as_of": datetime.now(timezone.utc).isoformat(),
    }
    response = await client.get("/api/v1/research/observations/BTC", params=params)
    assert response.status_code == 200
    payload = response.json()
    assert payload["price"]["status"] == "paired"
    assert payload["price"]["after_close"] == str(snapshot.analysis.close)
    assert all(m["status"] == "publication_unavailable" for m in payload["metrics"])
    assert not service.jobs._tasks
    assert (await client.get("/api/v1/research/observations/ETH", params=params)).status_code == 422
    assert "/api/v1/research/observations/{asset}" in app.openapi()["paths"]


async def test_failed_refresh_has_a_cooldown_and_preserves_stale_lkg(api):
    _, service, _ = api
    series = ResearchSeries(asset="BTC", timeframe="4h")
    source = Client(service.publications, current_history(series))
    await service.publications.refresh(series, client=source)
    first = (await service.price(series)).snapshot
    source.failure = True
    from app.integrations.okx_research import ResearchSourceError

    with pytest.raises(ResearchSourceError):
        await service.publications.refresh(series, client=source)
    stale = await service.price(series)
    assert stale.status == "stale" and stale.snapshot == first
    assert stale.refresh is None and stale.source_error_code == "okx_timeout"


async def test_research_routes_validate_asset_market_identity_and_read_roles(api):
    client, _, app = api
    assert (await client.get("/api/v1/research/workbench?product=FUTURE")).status_code == 422
    assert (
        await client.post("/api/v1/research/refresh", json={"asset": "DOGE"})
    ).status_code == 422
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="viewer", tenant_id="local", username="local", roles=["viewer"], is_active=True
    )
    assert (await client.post("/api/v1/research/refresh", json={})).status_code == 403
    assert (await client.post("/api/v1/research/evidence/ETH/refresh")).status_code == 403
    assert (await client.post("/api/v1/research/coinglass/BTC/refresh")).status_code == 403


async def test_chart_archive_failure_is_explicit_and_retains_publication(api, monkeypatch):
    client, service, _ = api
    series = ResearchSeries(asset="BTC", timeframe="4h")
    await service.publications.refresh(
        series, client=Client(service.publications, current_history(series))
    )
    original = (await service.price(series)).snapshot

    def missing(_):
        raise OSError("archive lost")

    monkeypatch.setattr(service.publications.documents, "get", missing)
    response = await client.get(f"/api/v1/research/snapshots/{original.snapshot_id}/chart")
    assert response.status_code == 503
    assert response.json()["detail"] == "research_chart_input_unavailable"
    assert (await service.price(series)).snapshot == original


async def test_fibonacci_manual_selection_is_read_only_and_rejects_unconfirmed_anchors(api):
    from test_research_technical import swing_bars

    client, service, app = api
    series = ResearchSeries(asset="BTC", timeframe="4h")
    source = current_history(series)
    waves = swing_bars()
    bars = [candle(i, price="110") for i in range(187)] + [
        bar.model_copy(update={"ts_open": candle(i + 187).ts_open}) for i, bar in enumerate(waves)
    ]
    # Historical closed bars are permissible as long as their first-known clock is current.
    source = source.model_copy(update={"candles": tuple(bars)})
    await service.publications.refresh(series, client=Client(service.publications, source))
    original = (await service.publications.read(series))[0]
    url = f"/api/v1/research/snapshots/{original.snapshot_id}/chart"
    auto = (await client.get(url)).json()["technical"]["fibonacci"]
    keys = [p["key"] for p in auto["anchors"]]
    assert len(keys) == 3
    params = {"fib_a": keys[0], "fib_b": keys[1], "fib_c": keys[2]}
    response = await client.get(url, params=params)
    assert response.status_code == 200
    manual = response.json()["technical"]["fibonacci"]
    assert manual["selection"] == "manual" and manual["levels"] == auto["levels"]
    assert (await client.get(url, params={"fib_a": keys[0]})).status_code == 422
    assert (await client.get(url, params={**params, "fib_b": keys[0]})).status_code == 422
    assert (await client.get(url, params={**params, "fib_c": "support:1"})).status_code == 422
    assert (await service.publications.read(series))[0] == original
    paths = app.openapi()["paths"]["/api/v1/research/snapshots/{snapshot_id}/chart"]
    assert {"fib_a", "fib_b", "fib_c"} <= {p["name"] for p in paths["get"]["parameters"]}
