"""Future-target forecasts stay observed context, not future release facts."""

from datetime import UTC, datetime, timedelta

import pytest
from test_research_macro_parser import NOW, synthetic_row
from test_research_macro_publication import macro as macro
from test_research_publication import publisher as publisher
from test_research_readings import capture_request, reading_output

from app.services.refresh_jobs import RefreshJobService
from app.services.research_archive_inventory import inventory_archive
from app.services.research_reading_inputs import ReadingError
from app.services.research_readings import ReadingService


async def with_macro(publisher, macro):
    service, state = macro
    request = await capture_request(publisher, observed=False)
    for source in ["fed_policy", "ff_forecasts"]:
        await service.sync(source)
    state["at"] += timedelta(seconds=2)
    request.inputs["data"]["generated_at"] = state["at"].isoformat()
    for view in request.inputs["data"]["prices"]:
        view["status"] = "stale"
    before = reading_output(request.inputs)
    request.inputs["macroContext"] = (
        await service.view(RefreshJobService(), as_of=state["at"], allow_refresh=False)
    ).model_dump(mode="json")
    return request.model_copy(update={"output": reading_output(request.inputs)}), before


async def test_global_policy_and_future_forecast_are_frozen_without_changing_trade_conditions(
    publisher, macro, tmp_path
):
    request, before = await with_macro(publisher, macro)
    _, state = macro
    output = request.output
    assert output["version"] == "research-reading-v28"
    assert any("目标区间为3.75%至4%" in r["text"] for r in output["reasons"])
    assert output["macroTakeaway"] == "—"
    assert output["macroReleases"]["status"] == "unknown"
    assert not any("不计算超预期" in r["text"] for r in output["reasons"])
    for key in ["regime", "tone", "title", "next", "scenarios", "availability"]:
        assert before[key] == output[key]
    calls = state["requests"]
    reader = ReadingService(publisher, clock=lambda: state["at"] + timedelta(seconds=1))
    receipt = await reader.capture(request, tenant_id="local", actor_id="analyst")
    detail = await reader.get(receipt.reading_id, "local")
    assert reading_output(detail.artifact.request.inputs) == output and calls == state["requests"]
    quote = request.inputs["macroContext"]["sources"][1]["forecasts"][0]
    assert quote["forecast_id"] in output["inputIds"]
    assert quote["forecast_id"] not in receipt.fact_ids and len(receipt.fact_ids) == 1
    assert not inventory_archive(tmp_path / "publication.db", publisher.documents.root).issues


@pytest.mark.parametrize("defect", ["scope", "clock", "policy", "forecast", "schedule", "known"])
async def test_macro_wrong_scope_values_and_observation_clocks_cannot_be_captured(
    publisher, macro, defect
):
    request, _ = await with_macro(publisher, macro)
    _, state = macro
    data = request.inputs["macroContext"]
    if defect == "scope":
        data["scope"] = "BTC"
    elif defect == "clock":
        data["as_of"] = (state["at"] + timedelta(seconds=1)).isoformat()
    elif defect == "policy":
        data["sources"][0]["facts"][0]["fact"]["values"]["upper"] = "10"
    elif defect == "forecast":
        data["sources"][1]["forecasts"][0]["forecast"]["value"] = "0.4"
    elif defect == "schedule":
        data["sources"][1]["forecasts"][0]["forecast"]["scheduled_at"] = NOW.isoformat()
    else:
        data["sources"][1]["forecasts"][0]["forecast"]["available_at"] = (
            NOW - timedelta(days=10)
        ).isoformat()
    request = request.model_copy(update={"output": reading_output(request.inputs)})
    with pytest.raises(ValueError):
        await ReadingService(publisher, clock=lambda: state["at"] + timedelta(seconds=1)).capture(
            request, tenant_id="local", actor_id="analyst"
        )


async def test_an_unknown_forecast_reference_is_not_treated_as_a_known_fact(publisher, macro):
    request, _ = await with_macro(publisher, macro)
    _, state = macro
    request.output["inputIds"].append("research-forecast:" + "0" * 64)
    with pytest.raises(ReadingError, match="output_references_not_known"):
        await ReadingService(publisher, clock=lambda: state["at"] + timedelta(seconds=1)).capture(
            request, tenant_id="local", actor_id="analyst"
        )


async def test_failed_browser_read_keeps_explicit_last_known_context_without_direction_change(
    publisher, macro
):
    request, before = await with_macro(publisher, macro)
    _, state = macro
    request.inputs["macroContextError"] = True
    output = reading_output(request.inputs)
    assert output["macroContextTakeaway"] == ""
    assert any("上次政策文档" in r["text"] for r in output["reasons"])
    assert output["scenarios"] == before["scenarios"]
    await ReadingService(publisher, clock=lambda: state["at"] + timedelta(seconds=1)).capture(
        request.model_copy(update={"output": output}), tenant_id="local", actor_id="analyst"
    )


async def test_old_policy_without_nearby_quote_stays_below_the_default_reading(publisher, macro):
    _, state = macro
    state["rows"] = [{**synthetic_row(), "country": "CAD"}]
    request, before = await with_macro(publisher, macro)
    assert request.output["macroContextTakeaway"] == ""
    assert request.output["macroTakeaway"] == before["macroTakeaway"]
    assert any("目标区间为" in r["text"] for r in request.output["reasons"])


async def test_recent_policy_enters_default_context_under_a_synthetic_observation_clock(
    publisher, macro
):
    _, state = macro
    state["at"] = datetime(2026, 9, 17, tzinfo=UTC)
    state["rows"] = [{**synthetic_row(), "date": "2026-09-18T08:30:00-04:00"}]
    request, before = await with_macro(publisher, macro)
    assert "目标区间为3.75%至4%" in request.output["macroContextTakeaway"]
    assert request.output["scenarios"] == before["scenarios"]
