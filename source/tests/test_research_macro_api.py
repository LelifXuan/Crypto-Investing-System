"""Real router with disposable storage and mock public upstream bytes."""

import asyncio
from datetime import timedelta

from test_research_macro_parser import NOW
from test_research_macro_publication import macro as macro
from test_research_publication import publisher as publisher
from test_research_workbench_api import api as api

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints import research_macro
from app.core.config import settings


async def test_global_jobs_are_deduplicated_and_historical_reads_are_read_only(
    api, macro, monkeypatch
):
    client, workbench, app = api
    service, _ = macro
    monkeypatch.setattr(research_macro, "ResearchMacroService", lambda *args: service)
    monkeypatch.setattr(settings, "research_external_reads_enabled", True)
    event, original = asyncio.Event(), service.sync

    async def delayed(*args, **kwargs):
        await event.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(service, "sync", delayed)
    first, second = (
        await client.get("/api/v1/research/macro-context"),
        await client.get("/api/v1/research/macro-context"),
    )
    assert first.status_code == second.status_code == 200
    ids = [source["refresh_job_id"] for source in first.json()["sources"]]
    assert ids == [source["refresh_job_id"] for source in second.json()["sources"]]
    assert all(ids) and len(workbench.jobs._jobs) == 2
    past = await client.get("/api/v1/research/macro-context", params={"as_of": NOW.isoformat()})
    assert past.status_code == 200 and all(
        s["refresh_job_id"] is None for s in past.json()["sources"]
    )
    event.set()
    for identity in ids:
        assert (await workbench.jobs.wait(identity, timeout_seconds=2)).status == "success"
    view = (await client.get("/api/v1/research/macro-context")).json()
    assert all(source["status"] == "ready" for source in view["sources"])
    for source in view["sources"]:
        result = await client.post(
            "/api/v1/research/macro-attempts/" + source["publication_attempt_id"] + "/verify"
        )
        assert result.status_code == 200 and result.json()["matched"]
    assert "/api/v1/research/macro-context" in app.openapi()["paths"]


async def test_known_time_disabled_external_source_and_viewer_permissions(api, macro, monkeypatch):
    client, _, app = api
    service, _ = macro
    monkeypatch.setattr(research_macro, "ResearchMacroService", lambda *args: service)
    monkeypatch.setattr(settings, "research_external_reads_enabled", False)
    for cutoff in [NOW.replace(tzinfo=None), NOW + timedelta(seconds=1)]:
        assert (
            await client.get("/api/v1/research/macro-context", params={"as_of": cutoff.isoformat()})
        ).status_code == 422
    assert (await client.post("/api/v1/research/macro-context/refresh")).status_code == 503
    assert (await client.post("/api/v1/research/macro-attempts/missing/verify")).status_code == 404
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="viewer", tenant_id="local", username="viewer", roles=["viewer"], is_active=True
    )
    assert (await client.get("/api/v1/research/macro-context")).status_code == 200
    assert (await client.post("/api/v1/research/macro-context/refresh")).status_code == 403
