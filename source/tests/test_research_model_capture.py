"""Model comparisons must be reconstructed from both immutable publications."""

from copy import deepcopy

import pytest
from test_research_indicator_context_capture import indicator_request
from test_research_momentum_inputs import legacy_output
from test_research_publication import publisher as publisher
from test_research_readings import reading_output
from test_research_temporal import counts

from app.schemas.research_reading import ReadingRules
from app.services.research_classic_models import ResearchClassicModelService
from app.services.research_reading_inputs import ReadingError
from app.services.research_reading_rules import (
    HORIZON_RULE_FILES,
    content_hash,
    current_rules,
    validate_rules,
)
from app.services.research_readings import ReadingService


async def model_request(publisher):
    request, cutoff = await indicator_request(publisher)
    state = deepcopy(request.inputs)
    historical = state["observations"]["historical_research"]
    service = ResearchClassicModelService(publisher, clock=lambda: cutoff)
    models = {}
    for period, key in (("4h", "fourHour"), ("1d", "daily")):
        current = next(
            v["snapshot"] for v in state["data"]["prices"] if v["series"]["timeframe"] == period
        )
        previous = next(
            v["snapshot"] for v in historical["prices"] if v["series"]["timeframe"] == period
        )
        from datetime import datetime

        models[key] = (
            await service.read(
                asset="BTC",
                product="SPOT",
                timeframe=period,
                snapshot_id=current["snapshot_id"],
                as_of=cutoff,
                previous_snapshot_id=previous["snapshot_id"],
                previous_as_of=datetime.fromisoformat(historical["as_of"]),
            )
        ).model_dump(mode="json")
    state.update(classicModels=models, classicModelsErrors={"fourHour": False, "daily": False})
    return request.model_copy(update={"inputs": state, "output": reading_output(state)}), cutoff


async def test_models_capture_freezes_both_periods_and_twenty_rules(publisher):
    request, cutoff = await model_request(publisher)
    assert request.output["modelChanges"]["fourHour"]["status"] == "observed"
    service = ReadingService(publisher, clock=lambda: cutoff)
    receipt = await service.capture(request, tenant_id="local", actor_id="a")
    saved = await service.get(receipt.reading_id, "local")
    assert saved.artifact.request == request
    assert len(saved.artifact.rules.files) == 33
    assert reading_output(saved.artifact.request.inputs) == request.output
    assert set(request.output["modelChanges"]["fourHour"]["references"]) <= set(
        receipt.price_snapshot_ids + receipt.context_snapshot_ids
    )


@pytest.mark.parametrize(
    "change", ["fit", "summary", "event", "prior", "clock", "scope", "output", "flag"]
)
async def test_forged_model_input_or_output_rejected_before_any_append(publisher, change):
    request, cutoff = await model_request(publisher)
    state, output = deepcopy(request.inputs), deepcopy(request.output)
    model = state["classicModels"]["fourHour"]
    if change == "fit":
        model["current"]["basis"]["fit_id"] = "f" * 64
    elif change == "summary":
        model["change"]["summary"] = "市场已经反转"
    elif change == "event":
        model["change"]["price_event"] = "crossed_below"
    elif change == "prior":
        model["previous"]["classic"]["snapshot_id"] = model["current"]["classic"]["snapshot_id"]
    elif change == "clock":
        model["previous_as_of"] = model["as_of"]
    elif change == "scope":
        model["current"]["classic"]["series"]["product"] = "SWAP"
    elif change == "output":
        output["modelChanges"]["notice"] = "伪造的突破提示"
    else:
        state["classicModelsErrors"]["fourHour"] = "false"
    if change != "output":
        output = reading_output(state)
    before = await counts(publisher)
    with pytest.raises(ReadingError, match="model_"):
        await ReadingService(publisher, clock=lambda: cutoff).capture(
            request.model_copy(update={"inputs": state, "output": output}),
            tenant_id="local",
            actor_id="a",
        )
    assert await counts(publisher) == before


@pytest.mark.parametrize("failed", ["fourHour", "daily", "both"])
async def test_model_read_failure_keeps_other_evidence_and_is_replayable(publisher, failed):
    request, cutoff = await model_request(publisher)
    state = deepcopy(request.inputs)
    for key in ("fourHour", "daily"):
        if failed in (key, "both"):
            state["classicModels"][key] = None
            state["classicModelsErrors"][key] = True
    output = reading_output(state)
    assert output["modelChanges"]["fourHour" if failed == "both" else failed]["summary"] == "—"
    assert output["title"] == request.output["title"]
    service = ReadingService(publisher, clock=lambda: cutoff)
    receipt = await service.capture(
        request.model_copy(update={"inputs": state, "output": output}),
        tenant_id="local",
        actor_id="a",
    )
    assert (
        reading_output((await service.get(receipt.reading_id, "local")).artifact.request.inputs)
        == output
    )


async def test_original_v19_fourteen_module_capture_remains_exact(publisher, monkeypatch, tmp_path):
    from app.services import research_readings

    request, cutoff = await model_request(publisher)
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
    state.pop("classicModels")
    state.pop("classicModelsErrors")
    files = {name: current_rules().files[name] for name in HORIZON_RULE_FILES}
    old = validate_rules(
        ReadingRules(
            reader_version="research-reading-v19", files=files, rule_digest=content_hash(files)
        )
    )
    output = legacy_output(state, old, tmp_path)
    assert output["version"] == "research-reading-v19" and "modelChanges" not in output
    monkeypatch.setattr(research_readings, "current_rules", lambda: old)
    service = ReadingService(publisher, clock=lambda: cutoff)
    receipt = await service.capture(
        request.model_copy(
            update={"inputs": state, "output": output, "rule_digest": old.rule_digest}
        ),
        tenant_id="local",
        actor_id="a",
    )
    saved = await service.get(receipt.reading_id, "local")
    assert saved.artifact.rules == old and len(old.files) == 14
    assert legacy_output(saved.artifact.request.inputs, old, tmp_path) == output
