"""Canonical context capture, historical recomputation, old nine-module replay."""

from copy import deepcopy
from pathlib import Path

import pytest
from test_research_classic_capture import classic_request
from test_research_momentum_inputs import legacy_output
from test_research_publication import publisher as publisher
from test_research_readings import reading_output
from test_research_temporal import counts

from app.schemas.research_reading import ReadingRules
from app.services.research_archive_inventory import inventory_archive
from app.services.research_observations import ResearchObservationService
from app.services.research_reading_inputs import ReadingError
from app.services.research_reading_rules import validate_rules
from app.services.research_readings import ReadingService


async def indicator_request(publisher):
    request, cutoff = await classic_request(publisher)
    state = deepcopy(request.inputs)
    four = next(p["snapshot"] for p in state["data"]["prices"] if p["series"]["timeframe"] == "4h")
    day = next(p["snapshot"] for p in state["data"]["prices"] if p["series"]["timeframe"] == "1d")
    state["observations"] = (
        await ResearchObservationService(publisher, clock=lambda: cutoff).read(
            asset="BTC",
            product="SPOT",
            snapshot_id=four["snapshot_id"],
            as_of=cutoff,
            day_snapshot_id=day["snapshot_id"],
            include_context=True,
            include_historical=True,
            include_momentum=True,
            include_classic=True,
            include_indicator_context=True,
            include_horizons=True,
        )
    ).model_dump(mode="json")
    return request.model_copy(update={"inputs": state, "output": reading_output(state)}), cutoff


async def test_context_capture_recomputes_both_clocks_and_archives_ten_modules(publisher):
    request, cutoff = await indicator_request(publisher)
    assert request.output["version"] == "research-reading-v27"
    assert "ADX" in request.output["indicatorContextTakeaway"]
    assert "CCI" in request.output["indicatorContextTakeaway"]
    assert (
        request.output["situation"]["groups"]["indicatorContext"]["fourHour"]["cciZone"]
        != "unknown"
    )
    assert (
        request.output["situation"]["groups"]["indicatorContext"]["fourHour"]["obvBalance"]
        != "unknown"
    )
    historical = request.inputs["observations"]["historical_research"]
    assert historical["observations"]["indicator_context"] is not None
    before = await counts(publisher)
    reader = ReadingService(publisher, clock=lambda: cutoff)
    receipt = await reader.capture(request, tenant_id="local", actor_id="a")
    detail = await reader.get(receipt.reading_id, "local")
    assert (
        len(detail.artifact.rules.files) == 33
        and "indicator_context.js" in detail.artifact.rules.files
    )
    assert reading_output(detail.artifact.request.inputs) == request.output
    assert receipt.context_snapshot_ids
    assert (
        inventory_archive(
            publisher.documents.root.parent / "publication.db", publisher.documents.root
        ).status
        == "ready"
    )
    assert await counts(publisher) != before


@pytest.mark.parametrize("target", ["current", "historical"])
@pytest.mark.parametrize(
    "indicator,field", [("vwap50", "value"), ("obv", "delta5"), ("cci", "value")]
)
async def test_plausible_but_forged_context_value_is_rejected_before_append(
    publisher, target, indicator, field
):
    request, cutoff = await indicator_request(publisher)
    state = deepcopy(request.inputs)
    bundle = (
        state["observations"]
        if target == "current"
        else state["observations"]["historical_research"]["observations"]
    )
    bundle["indicator_context"]["four_hour"]["current"][indicator][field] = "123"
    altered = request.model_copy(update={"inputs": state, "output": reading_output(state)})
    before = await counts(publisher)
    with pytest.raises(ReadingError, match="observations_changed"):
        await ReadingService(publisher, clock=lambda: cutoff).capture(
            altered, tenant_id="local", actor_id="a"
        )
    assert await counts(publisher) == before


async def test_original_v16_nine_module_graph_remains_exact(publisher, monkeypatch, tmp_path):
    from app.services import research_readings

    old = validate_rules(
        ReadingRules.model_validate_json(
            (Path(__file__).parent / "fixtures/research-reading-v16.rules.json").read_bytes()
        )
    )
    assert old.rule_digest == "9faf2562848408ce4c885870067db45b40ab3af61fdc89e0ae6b2f8cb2bc233b"
    request, cutoff = await indicator_request(publisher)
    state = deepcopy(request.inputs)
    for key in (
        "compression",
        "compressionError",
        "compressionEpisodes",
        "compressionEpisodeErrors",
        "participation",
        "participationError",
    ):
        state.pop(key, None)
    state["observations"].pop("weekly_context", None)
    state["observations"]["historical_research"]["observations"].pop("weekly_context", None)
    state["observations"].pop("indicator_context")
    state["observations"]["historical_research"]["observations"].pop("indicator_context")
    output = legacy_output(state, old, tmp_path)
    assert output["version"] == "research-reading-v16" and "indicatorContextTakeaway" not in output
    monkeypatch.setattr(research_readings, "current_rules", lambda: old)
    request = request.model_copy(
        update={"rule_digest": old.rule_digest, "inputs": state, "output": output}
    )
    reader = ReadingService(publisher, clock=lambda: cutoff)
    receipt = await reader.capture(request, tenant_id="local", actor_id="a")
    detail = await reader.get(receipt.reading_id, "local")
    assert detail.artifact.rules == old and len(old.files) == 9
    assert legacy_output(detail.artifact.request.inputs, old, tmp_path) == output
