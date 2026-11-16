"""New graph captures are typed; all ten v17 sources remain replayable."""

from copy import deepcopy

import pytest
from test_research_indicator_context_capture import indicator_request
from test_research_momentum_inputs import legacy_output
from test_research_publication import publisher as publisher
from test_research_temporal import counts

from app.schemas.research_reading import ReadingRules
from app.services.research_reading_inputs import ReadingError
from app.services.research_reading_rules import (
    CONTEXT_RULE_FILES,
    content_hash,
    current_rules,
    validate_rules,
)
from app.services.research_readings import ReadingService


async def test_current_capture_keeps_original_v17_graph(publisher, tmp_path):
    request, cutoff = await indicator_request(publisher)
    assert request.output["version"] == "research-reading-v27"
    rules = current_rules()
    assert len(rules.files) == 33
    old_files = {name: rules.files[name] for name in CONTEXT_RULE_FILES}
    old = validate_rules(
        ReadingRules(
            reader_version="research-reading-v17",
            files=old_files,
            rule_digest=content_hash(old_files),
        )
    )
    replay = legacy_output(request.inputs, old, tmp_path)
    assert replay["version"] == "research-reading-v17"
    assert "primaryContext" not in replay
    reader = ReadingService(publisher, clock=lambda: cutoff)
    receipt = await reader.capture(request, tenant_id="local", actor_id="test")
    detail = await reader.get(receipt.reading_id, "local")
    assert detail.artifact.request.output == request.output
    assert detail.artifact.rules.files == rules.files


@pytest.mark.parametrize("change", ["filter", "projection", "path", "permission"])
async def test_forged_context_is_rejected_before_appending(publisher, change):
    request, cutoff = await indicator_request(publisher)
    output = deepcopy(request.output)
    context = output["primaryContext"]
    if change == "filter":
        context["fourHour"]["filter"] = (
            "no_short" if context["fourHour"]["filter"] != "no_short" else "none"
        )
    elif change == "projection":
        context["fourHour"]["ema"] = "down" if context["fourHour"]["ema"] != "down" else "up"
    elif change == "path":
        output["scenarios"][0]["research"]["flow"] = "with"
    else:
        context["permission"] = "allowed"
    before = await counts(publisher)
    with pytest.raises(ReadingError, match="primary_context"):
        await ReadingService(publisher, clock=lambda: cutoff).capture(
            request.model_copy(update={"output": output}), tenant_id="local", actor_id="test"
        )
    assert await counts(publisher) == before


async def test_original_v18_graph_captures_and_replays_without_weekly_projection(
    publisher, monkeypatch, tmp_path
):
    from app.services import research_readings
    from app.services.research_reading_rules import PRIMARY_RULE_FILES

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
    historical = state["observations"].get("historical_research")
    if historical and historical.get("observations"):
        historical["observations"].pop("weekly_context", None)
    files = {name: current_rules().files[name] for name in PRIMARY_RULE_FILES}
    old = validate_rules(
        ReadingRules(
            reader_version="research-reading-v18", files=files, rule_digest=content_hash(files)
        )
    )
    output = legacy_output(state, old, tmp_path)
    assert output["version"] == "research-reading-v18" and "horizonContext" not in output
    monkeypatch.setattr(research_readings, "current_rules", lambda: old)
    request = request.model_copy(
        update={"inputs": state, "output": output, "rule_digest": old.rule_digest}
    )
    service = ReadingService(publisher, clock=lambda: cutoff)
    receipt = await service.capture(request, tenant_id="local", actor_id="a")
    detail = await service.get(receipt.reading_id, "local")
    assert detail.artifact.rules == old and len(old.files) == 12
    assert detail.artifact.request.output == output


@pytest.mark.parametrize("change", ["weekly", "direction", "primary_role"])
async def test_forged_weekly_or_horizon_projection_cannot_be_saved(publisher, change):
    from test_research_readings import reading_output

    request, cutoff = await indicator_request(publisher)
    state, output = deepcopy(request.inputs), deepcopy(request.output)
    if change == "weekly":
        state["observations"]["weekly_context"]["ema_direction"] = "up"
        output = reading_output(state)
    elif change == "direction":
        output["horizonContext"]["rows"][1]["direction"] = "down"
    else:
        output["horizonContext"]["primarySide"] = "short"
    before = await counts(publisher)
    with pytest.raises(ReadingError, match="observations_changed|horizon_"):
        await ReadingService(publisher, clock=lambda: cutoff).capture(
            request.model_copy(update={"inputs": state, "output": output}),
            tenant_id="local",
            actor_id="a",
        )
    assert await counts(publisher) == before
