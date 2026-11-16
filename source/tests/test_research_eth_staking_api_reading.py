"""Public ETH router, source cadence and immutable reader8 context."""

import asyncio
from datetime import timedelta
from types import SimpleNamespace

import pytest
from test_research_eth_staking import NOW
from test_research_eth_staking import staking as staking
from test_research_publication import publisher as publisher
from test_research_readings import capture_request, reading_output
from test_research_workbench_api import api as api

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints import research_eth_staking
from app.core.config import settings
from app.services.refresh_jobs import RefreshJobService
from app.services.research_reading_inputs import ReadingError
from app.services.research_readings import ReadingService
from app.workers import research_public
from app.workers.research_public import PublicResearchWorker


async def test_real_router_jobs_history_verify_scopes_and_roles(api, staking, monkeypatch):
    client, workbench, app = api
    service, state = staking
    monkeypatch.setattr(research_eth_staking, "ETHStakingService", lambda *args: service)
    monkeypatch.setattr(settings, "research_external_reads_enabled", True)
    gate = asyncio.Event()
    original = service.sync

    async def held(**kw):
        await gate.wait()
        return await original(**kw)

    monkeypatch.setattr(service, "sync", held)
    first = (await client.get("/api/v1/research/eth-staking/ETH")).json()
    second = (await client.get("/api/v1/research/eth-staking/ETH")).json()
    assert first["refresh_job_id"] == second["refresh_job_id"] and first["status"] == "building"
    past = await client.get("/api/v1/research/eth-staking/ETH", params={"as_of": NOW.isoformat()})
    assert past.status_code == 200 and past.json()["refresh_job_id"] is None
    assert (await client.get("/api/v1/research/eth-staking/BTC")).json()[
        "status"
    ] == "not_applicable"
    gate.set()
    assert (
        await workbench.jobs.wait(first["refresh_job_id"], timeout_seconds=2)
    ).status == "success"
    view = (await client.get("/api/v1/research/eth-staking/ETH")).json()
    assert len(view["records"]) == 2 and view["actual_withdrawals"] == "not_integrated"
    audit = await client.post(
        "/api/v1/research/eth-staking-attempts/" + view["publication_attempt_id"] + "/verify"
    )
    assert audit.status_code == 200 and audit.json()["matched"] and not audit.json()["network_used"]
    for at in [NOW.replace(tzinfo=None).isoformat(), (NOW + timedelta(hours=1)).isoformat()]:
        assert (
            await client.get("/api/v1/research/eth-staking/ETH", params={"as_of": at})
        ).status_code == 422
    assert (await client.get("/api/v1/research/eth-staking/DOGE")).status_code == 422
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="viewer", tenant_id="local", username="viewer", roles=["viewer"], is_active=True
    )
    assert (await client.post("/api/v1/research/eth-staking/ETH/refresh")).status_code == 403
    monkeypatch.setattr(settings, "research_external_reads_enabled", False)
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="analyst", tenant_id="local", username="analyst", roles=["analyst"], is_active=True
    )
    assert (await client.post("/api/v1/research/eth-staking/ETH/refresh")).status_code == 503
    assert (
        await client.post("/api/v1/research/eth-staking-attempts/missing/verify")
    ).status_code == 404


async def test_unattended_state_and_api_share_one_job_with_one_hour_cadence(
    staking, publisher, monkeypatch
):
    service, state = staking
    jobs = RefreshJobService()
    monkeypatch.setattr(settings, "research_external_reads_enabled", True)
    monkeypatch.setattr(settings, "research_public_worker_enabled", True)
    monkeypatch.setattr(research_public, "PUBLIC_SOURCES", {})
    worker = PublicResearchWorker(
        SimpleNamespace(database=publisher.database, documents=publisher.documents),
        jobs,
        clock=lambda: state["at"],
        collect_macro=False,
        staking_service=service,
        collect_withdrawals=False,
    )
    first = await worker.run_once()
    repeated = await service.view("ETH", jobs)
    assert len(first) == 1 and first[0].job_id == repeated.refresh_job_id
    assert (await jobs.wait(first[0].job_id, timeout_seconds=2)).status == "success"
    assert not await worker.run_once()
    state["at"] += timedelta(minutes=59)
    assert not await worker.run_once()
    state["at"] += timedelta(minutes=1, seconds=1)
    again = await worker.run_once()
    assert len(again) == 1
    assert (await jobs.wait(again[0].job_id, timeout_seconds=2)).status == "success"
    await jobs.shutdown()


async def with_context(publisher, staking):
    service, state = staking
    await service.sync()
    state["at"] += timedelta(seconds=2)
    request = await capture_request(publisher, observed=False, asset="ETH")
    request.inputs["data"]["generated_at"] = state["at"].isoformat()
    for v in request.inputs["data"]["prices"]:
        v["status"] = "stale"
    before = reading_output(request.inputs)
    request.inputs["ethStaking"] = (
        await service.view("ETH", RefreshJobService(), as_of=state["at"], allow_refresh=False)
    ).model_dump(mode="json")
    return request.model_copy(update={"output": reading_output(request.inputs)}), before


async def test_state_context_frozen_and_replayed_without_altering_price_conditions(
    publisher, staking
):
    request, before = await with_context(publisher, staking)
    service, state = staking
    assert request.output["version"] == "research-reading-v27"
    assert "不能据此给当前空头条件加确认" in request.output["ethStakingTakeaway"]
    for key in ["regime", "tone", "title", "next", "scenarios", "availability"]:
        assert before[key] == request.output[key]
    reader = ReadingService(publisher, clock=lambda: state["at"] + timedelta(seconds=1))
    receipt = await reader.capture(request, tenant_id="local", actor_id="analyst")
    assert len(receipt.fact_ids) == 2
    captured = await reader.get(receipt.reading_id, "local")
    assert reading_output(captured.artifact.request.inputs) == request.output


@pytest.mark.parametrize("defect", ["asset", "scope", "clock", "amount", "record_clock"])
async def test_cannot_capture_forged_state_stock_projection(publisher, staking, defect):
    request, _ = await with_context(publisher, staking)
    _, state = staking
    view = request.inputs["ethStaking"]
    if defect == "asset":
        view["asset"] = "BTC"
    elif defect == "scope":
        view["scope"] = "4h_flow"
    elif defect == "clock":
        view["as_of"] = (state["at"] + timedelta(seconds=1)).isoformat()
    elif defect == "amount":
        view["records"][0]["fact"]["values"]["requested"] = "999"
    else:
        view["records"][0]["recorded_at"] = (state["at"] + timedelta(days=1)).isoformat()
    request = request.model_copy(update={"output": reading_output(request.inputs)})
    with pytest.raises((ValueError, ReadingError)):
        await ReadingService(publisher, clock=lambda: state["at"] + timedelta(seconds=1)).capture(
            request, tenant_id="local", actor_id="analyst"
        )
