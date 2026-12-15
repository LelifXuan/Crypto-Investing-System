"""Frozen native transfers add context without changing trading conditions."""

from datetime import timedelta

import pytest
from test_coinmetrics_parser import NOW
from test_research_onchain import onchain as onchain
from test_research_publication import publisher as publisher
from test_research_readings import capture_request, reading_output

from app.services.refresh_jobs import RefreshJobService
from app.services.research_archive_inventory import inventory_archive
from app.services.research_reading_inputs import ReadingError
from app.services.research_readings import ReadingService


async def request_with_onchain(publisher, onchain):
    service, state = onchain
    request = await capture_request(publisher, observed=False)
    await service.sync("BTC")
    state["at"] = NOW + timedelta(seconds=2)
    inputs = request.inputs
    inputs["data"]["generated_at"] = state["at"].isoformat()
    for view in inputs["data"]["prices"]:
        view["status"] = "stale"
    before = reading_output(inputs)
    inputs["onchain"] = (
        await service.view("BTC", RefreshJobService(), as_of=state["at"], allow_refresh=False)
    ).model_dump(mode="json")
    output = reading_output(inputs)
    return request.model_copy(update={"output": output}), before


async def test_whole_explanation_contains_provisional_scope_and_replays_exact_inputs(
    publisher, onchain, tmp_path
):
    request, before = await request_with_onchain(publisher, onchain)
    service, state = onchain
    after = request.output
    assert after["version"] == "research-reading-v28"
    assert (
        "初值待复核" in after["onchainTakeaway"]
        and "不能当作投资者净买卖" in after["fundingTakeaway"]
    )
    for key in ["regime", "tone", "title", "next", "scenarios", "availability"]:
        assert before[key] == after[key]
    calls = state["requests"]
    reader = ReadingService(publisher, clock=lambda: state["at"] + timedelta(seconds=1))
    receipt = await reader.capture(request, tenant_id="local", actor_id="analyst")
    detail = await reader.get(receipt.reading_id, "local")
    assert state["requests"] == calls and reading_output(detail.artifact.request.inputs) == after
    assert len(receipt.fact_ids) == 2
    assert not inventory_archive(tmp_path / "publication.db", publisher.documents.root).issues


@pytest.mark.parametrize("defect", ["asset", "future", "value", "review"])
async def test_capture_rejects_wrong_scope_or_modified_facts(publisher, onchain, defect):
    request, _ = await request_with_onchain(publisher, onchain)
    service, state = onchain
    view = request.inputs["onchain"]
    if defect == "asset":
        view["asset"] = "ETH"
    elif defect == "future":
        view["as_of"] = (state["at"] + timedelta(seconds=1)).isoformat()
    elif defect == "value":
        view["records"][0]["fact"]["values"]["inflow"] = "999999"
    else:
        view["records"][0]["fact"]["metadata"]["review"]["inflow"]["status"] = "reviewed"
    request = request.model_copy(update={"output": reading_output(request.inputs)})
    with pytest.raises(ReadingError, match="onchain_(scope_or_clock_invalid|projection_changed)"):
        await ReadingService(publisher, clock=lambda: state["at"] + timedelta(seconds=2)).capture(
            request, tenant_id="local", actor_id="analyst"
        )


async def test_browser_failure_flag_captures_last_known_context_without_direction_change(
    publisher, onchain
):
    request, before = await request_with_onchain(publisher, onchain)
    _, state = onchain
    request.inputs["onchainError"] = True
    output = reading_output(request.inputs)
    assert "上次链上证据" in output["onchainTakeaway"]
    assert output["scenarios"] == before["scenarios"]
    await ReadingService(publisher, clock=lambda: state["at"] + timedelta(seconds=1)).capture(
        request.model_copy(update={"output": output}), tenant_id="local", actor_id="analyst"
    )
