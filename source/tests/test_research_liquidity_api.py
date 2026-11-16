"""Public liquidity REST scopes, roles and targeted cold-read jobs."""

import asyncio
from datetime import timedelta

from test_research_liquidity import BASE
from test_research_liquidity import liquidity as liquidity
from test_research_publication import publisher as publisher
from test_research_workbench_api import api as api

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints import research_liquidity
from app.core.config import settings
from app.schemas.research_liquidity import LiquidityMarket


async def test_current_read_tracks_targeted_deduped_job_and_asof_is_readonly(
    api, liquidity, monkeypatch
):
    client, workbench, app = api
    service, upstream = liquidity
    monkeypatch.setattr(research_liquidity, "ResearchLiquidityService", lambda *args: service)
    monkeypatch.setattr(settings, "research_external_reads_enabled", True)
    blocked = asyncio.Event()
    original = service.sync

    async def sync(market, **kwargs):
        await blocked.wait()
        return await original(market, **kwargs)

    monkeypatch.setattr(service, "sync", sync)
    first = await client.get("/api/v1/research/liquidity/ETH?product=SWAP")
    second = await client.get("/api/v1/research/liquidity/ETH?product=SWAP")
    assert first.status_code == second.status_code == 200
    identity = first.json()["refresh_job_id"]
    assert identity and identity == second.json()["refresh_job_id"]
    assert all(source["status"] == "building" for source in first.json()["sources"])
    historical = await client.get(
        "/api/v1/research/liquidity/ETH", params={"product": "SWAP", "as_of": BASE.isoformat()}
    )
    assert historical.status_code == 200 and historical.json()["refresh_job_id"] is None
    assert len(workbench.jobs._jobs) == 1
    blocked.set()
    assert (await workbench.jobs.wait(identity, timeout_seconds=2)).status == "success"
    ready = await client.get("/api/v1/research/liquidity/ETH?product=SWAP")
    assert all(source["status"] == "ready" for source in ready.json()["sources"])
    spec = app.openapi()
    assert "/api/v1/research/liquidity/{asset}" in spec["paths"]


async def test_point_in_time_product_clock_archive_and_permissions(api, liquidity, monkeypatch):
    client, _, app = api
    service, upstream = liquidity
    monkeypatch.setattr(research_liquidity, "ResearchLiquidityService", lambda *args: service)
    monkeypatch.setattr(settings, "research_external_reads_enabled", False)
    await service.sync(LiquidityMarket(asset="BTC", product="SPOT"))
    ready = await client.get("/api/v1/research/liquidity/BTC")
    attempt = ready.json()["sources"][0]["attempt_id"]
    verified = await client.post(f"/api/v1/research/liquidity-attempts/{attempt}/verify")
    assert verified.status_code == 200 and verified.json()["matched"]
    other = await client.get("/api/v1/research/liquidity/BTC?product=SWAP")
    assert all(source["record"] is None for source in other.json()["sources"])
    for cutoff in [(BASE + timedelta(seconds=1)).isoformat(), "2026-10-01T00:00:00"]:
        response = await client.get("/api/v1/research/liquidity/BTC", params={"as_of": cutoff})
        assert response.status_code == 422
    assert (await client.post("/api/v1/research/liquidity/BTC/refresh")).status_code == 503
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="viewer", tenant_id="local", username="viewer", roles=["viewer"], is_active=True
    )
    assert (await client.get("/api/v1/research/liquidity/BTC")).status_code == 200
    assert (await client.post("/api/v1/research/liquidity/BTC/refresh")).status_code == 403
