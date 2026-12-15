"""REST source jobs, read-only roles and the v9 immutable interpretation."""

import asyncio
from datetime import timedelta
from types import SimpleNamespace

import pytest
from test_research_eth_withdrawal_client import NOW
from test_research_eth_withdrawals import withdrawals as withdrawals
from test_research_publication import publisher as publisher
from test_research_readings import capture_request, reading_output
from test_research_workbench_api import api as api

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints import research_eth_withdrawals
from app.core.config import settings
from app.services.refresh_jobs import RefreshJobService
from app.services.research_reading_inputs import ReadingError
from app.services.research_readings import ReadingService
from app.workers import research_public
from app.workers.research_public import PublicResearchWorker


async def test_routes_roles_dedupe_current_window_and_local_verify(api, withdrawals, monkeypatch):
    client, workbench, app = api
    service, state = withdrawals
    monkeypatch.setattr(research_eth_withdrawals, "ETHWithdrawalService", lambda *args: service)
    monkeypatch.setattr(settings, "research_external_reads_enabled", True)
    gate, original = asyncio.Event(), service.sync

    async def held(**kwargs):
        await gate.wait()
        return await original(**kwargs)

    monkeypatch.setattr(service, "sync", held)
    a = (await client.get("/api/v1/research/eth-withdrawals/ETH")).json()
    b = (await client.post("/api/v1/research/eth-withdrawals/ETH/refresh")).json()
    assert a["refresh_job_id"] == b["job"]["job_id"] and b["status"] == "queued"
    historical = (
        await client.get("/api/v1/research/eth-withdrawals/ETH", params={"as_of": NOW.isoformat()})
    ).json()
    assert historical["refresh_job_id"] is None
    gate.set()
    assert (await workbench.jobs.wait(a["refresh_job_id"], timeout_seconds=4)).status == "success"
    view = (await client.get("/api/v1/research/eth-withdrawals/ETH")).json()
    assert view["status"] == "ready" and len(view["records"]) == 1
    calls = sum(n["calls"] for n in state["sessions"])
    current = await client.post("/api/v1/research/eth-withdrawals/ETH/refresh")
    assert (
        current.status_code == 200
        and current.json()["status"] == "current"
        and current.json()["job"] is None
    )
    assert sum(n["calls"] for n in state["sessions"]) == calls
    audit = await client.post(
        "/api/v1/research/eth-withdrawals-attempts/" + view["publication_attempt_id"] + "/verify"
    )
    assert audit.status_code == 200 and audit.json()["matched"] and not audit.json()["network_used"]
    assert (await client.get("/api/v1/research/eth-withdrawals/HYPE")).json()[
        "status"
    ] == "not_applicable"
    assert (await client.get("/api/v1/research/eth-withdrawals/DOGE")).status_code == 422
    for point in [NOW.replace(tzinfo=None), NOW + timedelta(seconds=1)]:
        assert (
            await client.get(
                "/api/v1/research/eth-withdrawals/ETH", params={"as_of": point.isoformat()}
            )
        ).status_code == 422
    assert (
        await client.post("/api/v1/research/eth-withdrawals-attempts/missing/verify")
    ).status_code == 404
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="viewer", tenant_id="local", username="viewer", roles=["viewer"], is_active=True
    )
    assert (await client.get("/api/v1/research/eth-withdrawals/ETH")).status_code == 200
    assert (await client.post("/api/v1/research/eth-withdrawals/ETH/refresh")).status_code == 403


async def test_shared_unattended_slot_uses_same_queue_and_no_repeat_for_published_window(
    withdrawals, publisher, monkeypatch
):
    service, state = withdrawals
    monkeypatch.setattr(settings, "research_external_reads_enabled", True)
    monkeypatch.setattr(settings, "research_public_worker_enabled", True)
    monkeypatch.setattr(research_public, "PUBLIC_SOURCES", {})
    jobs = RefreshJobService()
    worker = PublicResearchWorker(
        SimpleNamespace(database=publisher.database, documents=publisher.documents),
        jobs,
        clock=lambda: state["at"],
        collect_macro=False,
        collect_staking=False,
        withdrawal_service=service,
    )
    first = await worker.run_once()
    assert len(first) == 1 and (await service.view("ETH", jobs)).refresh_job_id == first[0].job_id
    assert (await jobs.wait(first[0].job_id, timeout_seconds=4)).status == "success"
    assert not await worker.run_once()
    await jobs.shutdown()


async def with_flow(publisher, withdrawals):
    service, state = withdrawals
    await service.sync()
    state["at"] += timedelta(seconds=2)
    request = await capture_request(publisher, observed=False, asset="ETH")
    request.inputs["data"]["generated_at"] = state["at"].isoformat()
    for row in request.inputs["data"]["prices"]:
        row["status"] = "stale"
    previous = reading_output(request.inputs)
    request.inputs["ethWithdrawals"] = (
        await service.view("ETH", RefreshJobService(), as_of=state["at"], allow_refresh=False)
    ).model_dump(mode="json")
    return request.model_copy(update={"output": reading_output(request.inputs)}), previous


async def test_complete_flow_freezes_inputs_and_does_not_change_price_conditions(
    publisher, withdrawals
):
    request, before = await with_flow(publisher, withdrawals)
    _, state = withdrawals
    assert (
        request.output["version"] == "research-reading-v28"
        and "0.000000006 ETH" in request.output["ethWithdrawalTakeaway"]
    )
    for key in ["regime", "title", "tone", "next", "scenarios", "availability"]:
        assert request.output[key] == before[key]
    reader = ReadingService(publisher, clock=lambda: state["at"] + timedelta(seconds=1))
    receipt = await reader.capture(request, tenant_id="local", actor_id="analyst")
    assert len(receipt.fact_ids) == 1
    saved = await reader.get(receipt.reading_id, "local")
    assert reading_output(saved.artifact.request.inputs) == request.output


@pytest.mark.parametrize("defect", ["asset", "scope", "future", "amount", "record_clock", "window"])
async def test_forged_or_future_withdrawal_view_cannot_be_captured(publisher, withdrawals, defect):
    request, _ = await with_flow(publisher, withdrawals)
    _, state = withdrawals
    view = request.inputs["ethWithdrawals"]
    if defect == "asset":
        view["asset"] = "BTC"
    elif defect == "scope":
        view["scope"] = "same_venue_flow"
    elif defect == "future":
        view["as_of"] = (state["at"] + timedelta(seconds=1)).isoformat()
    elif defect == "amount":
        view["records"][0]["fact"]["values"]["total"] = "123"
    elif defect == "record_clock":
        view["records"][0]["recorded_at"] = (state["at"] + timedelta(days=1)).isoformat()
    else:
        view["records"][0]["fact"]["metadata"]["window_end"] = state["at"].isoformat()
    request = request.model_copy(update={"output": reading_output(request.inputs)})
    with pytest.raises((ValueError, ReadingError)):
        await ReadingService(publisher, clock=lambda: state["at"] + timedelta(seconds=1)).capture(
            request, tenant_id="local", actor_id="analyst"
        )
