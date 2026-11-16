"""Real REST scopes, roles, current dedupe and immutable historical reads."""

import asyncio
from datetime import timedelta

from test_coinmetrics_parser import NOW
from test_research_onchain import onchain as onchain
from test_research_publication import publisher as publisher
from test_research_workbench_api import api as api

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints import research_onchain
from app.core.config import settings


async def test_current_read_dedupes_jobs_and_point_in_time_is_strictly_read_only(
    api, onchain, monkeypatch
):
    client, workbench, app = api
    service, state = onchain
    monkeypatch.setattr(research_onchain, "ResearchOnchainService", lambda *args: service)
    monkeypatch.setattr(settings, "research_external_reads_enabled", True)
    event = asyncio.Event()
    original = service.sync

    async def sync(*args, **kwargs):
        await event.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(service, "sync", sync)
    one = await client.get("/api/v1/research/onchain/BTC")
    two = await client.get("/api/v1/research/onchain/BTC")
    assert one.status_code == two.status_code == 200
    identity = one.json()["refresh_job_id"]
    assert identity and identity == two.json()["refresh_job_id"]
    past = await client.get("/api/v1/research/onchain/BTC", params={"as_of": NOW.isoformat()})
    assert past.status_code == 200 and past.json()["refresh_job_id"] is None
    assert len(workbench.jobs._jobs) == 1
    event.set()
    assert (await workbench.jobs.wait(identity, timeout_seconds=2)).status == "success"
    current = await client.get("/api/v1/research/onchain/BTC")
    assert current.json()["status"] == "ready" and len(current.json()["records"]) == 2
    verified = await client.post(
        "/api/v1/research/onchain-attempts/" + current.json()["publication_attempt_id"] + "/verify"
    )
    assert verified.status_code == 200 and verified.json()["matched"]
    assert "/api/v1/research/onchain/{asset}" in app.openapi()["paths"]


async def test_unsupported_assets_missing_keys_clocks_and_viewer_permissions(
    api, onchain, monkeypatch
):
    client, _, app = api
    service, state = onchain
    monkeypatch.setattr(research_onchain, "ResearchOnchainService", lambda *args: service)
    monkeypatch.setattr(settings, "research_external_reads_enabled", False)
    for asset in ["HYPE", "OKB"]:
        result = await client.get("/api/v1/research/onchain/" + asset)
        assert result.status_code == 200 and result.json()["status"] == "not_applicable"
        assert not result.json()["records"]
    for stamp in [NOW.replace(tzinfo=None).isoformat(), (NOW + timedelta(seconds=1)).isoformat()]:
        assert (
            await client.get("/api/v1/research/onchain/BTC", params={"as_of": stamp})
        ).status_code == 422
    assert (await client.post("/api/v1/research/onchain/BTC/refresh")).status_code == 503
    assert (
        await client.post("/api/v1/research/onchain-attempts/missing/verify")
    ).status_code == 404
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="v", tenant_id="local", username="v", roles=["viewer"], is_active=True
    )
    assert (await client.get("/api/v1/research/onchain/BTC")).status_code == 200
    assert (await client.post("/api/v1/research/onchain/BTC/refresh")).status_code == 403
