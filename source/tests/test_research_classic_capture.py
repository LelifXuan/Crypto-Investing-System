"""Canonical geometry captured with the nine-module reader, old v15 preserved."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from test_research_classic import shape_projection
from test_research_condition_reading import condition_request
from test_research_momentum_inputs import legacy_output
from test_research_publication import publisher as publisher
from test_research_readings import reading_output
from test_research_temporal import counts, publish

from app.schemas.research_reading import ReadingRules
from app.services.research_archive_inventory import inventory_archive
from app.services.research_observations import ResearchObservationService
from app.services.research_reading_inputs import ReadingError
from app.services.research_reading_rules import validate_rules
from app.services.research_readings import ReadingService
from app.services.research_technical import trend_systems


async def classic_request(publisher):
    _, four_history = shape_projection("channel", length=600)
    _, day_history = shape_projection("rectangle_range", length=100, timeframe="1d")
    close = datetime.fromtimestamp(
        (four_history.candles[-1].ts_open + 14_400_000) // 1000, timezone.utc
    )
    await publish(publisher, close - timedelta(hours=4), bars=four_history.candles[:-1])
    await publish(
        publisher, close - timedelta(days=1), timeframe="1d", bars=day_history.candles[:-1]
    )
    four, _ = await publish(publisher, close, bars=four_history.candles)
    daily, _ = await publish(publisher, close, timeframe="1d", bars=day_history.candles)
    request, _, _ = await condition_request(publisher)
    cutoff = close + timedelta(minutes=1)
    state = deepcopy(request.inputs)
    state["data"] = dict(
        product="SPOT",
        generated_at=cutoff.isoformat(),
        prices=[
            dict(
                series=s.analysis.series.model_dump(mode="json"),
                snapshot=s.model_dump(mode="json"),
                status="ready",
                trend_systems=trend_systems(s.analysis).model_dump(mode="json"),
            )
            for s in (daily, four)
        ],
    )
    state["observations"] = (
        await ResearchObservationService(publisher, clock=lambda: cutoff).read(
            asset="BTC",
            product="SPOT",
            snapshot_id=four.snapshot_id,
            as_of=cutoff,
            include_context=True,
            include_historical=True,
            include_momentum=True,
            include_classic=True,
            day_snapshot_id=daily.snapshot_id,
        )
    ).model_dump(mode="json")
    return request.model_copy(update={"inputs": state, "output": reading_output(state)}), cutoff


async def test_canonical_capture_independently_checks_geometry_and_old_inputs(publisher):
    request, cutoff = await classic_request(publisher)
    assert request.output["version"] == "research-reading-v27"
    assert "通道" in request.output["classicTakeaway"]
    reader = ReadingService(publisher, clock=lambda: cutoff)
    receipt = await reader.capture(request, tenant_id="local", actor_id="a")
    detail = await reader.get(receipt.reading_id, "local")
    assert len(detail.artifact.rules.files) == 33 and "classic.js" in detail.artifact.rules.files
    assert reading_output(detail.artifact.request.inputs) == request.output
    assert (
        inventory_archive(
            publisher.documents.root.parent / "publication.db", publisher.documents.root
        ).status
        == "ready"
    )


@pytest.mark.parametrize("target", ["current", "historical"])
async def test_forged_geometry_rejected_before_append(publisher, target):
    request, cutoff = await classic_request(publisher)
    state = deepcopy(request.inputs)
    bundle = (
        state["observations"]
        if target == "current"
        else state["observations"]["historical_research"]["observations"]
    )
    frame = bundle["classic"]["four_hour"]
    # A well-formed hash is insufficient: recompute the actual source window.
    frame["window_input_hash"] = "f" * 64
    altered = request.model_copy(update={"inputs": state, "output": reading_output(state)})
    before = await counts(publisher)
    with pytest.raises(ReadingError, match="observations_changed"):
        await ReadingService(publisher, clock=lambda: cutoff).capture(
            altered, tenant_id="local", actor_id="a"
        )
    assert await counts(publisher) == before


async def test_original_v15_graph_still_captures_and_replays_without_classic(
    publisher, monkeypatch, tmp_path
):
    from app.services import research_readings

    legacy = validate_rules(
        ReadingRules.model_validate_json(
            (Path(__file__).parent / "fixtures/research-reading-v15.rules.json").read_bytes()
        )
    )
    assert legacy.rule_digest == "e1a6ee2de5831c504a5e5a5e27c11b5f61808d55bfdd9150e431cb59fec59897"
    request, cutoff = await classic_request(publisher)
    original = research_readings.current_rules
    old_inputs = deepcopy(request.inputs)
    for field in (
        "compression",
        "compressionError",
        "compressionEpisodes",
        "compressionEpisodeErrors",
        "participation",
        "participationError",
    ):
        old_inputs.pop(field)
    old_inputs["observations"].pop("classic")
    old_inputs["observations"]["historical_research"]["observations"].pop("classic")
    request = request.model_copy(
        update={
            "inputs": old_inputs,
            "rule_digest": legacy.rule_digest,
            "output": legacy_output(old_inputs, legacy, tmp_path),
        }
    )
    monkeypatch.setattr(research_readings, "current_rules", lambda: legacy)
    reader = ReadingService(publisher, clock=lambda: cutoff)
    receipt = await reader.capture(request, tenant_id="local", actor_id="a")
    monkeypatch.setattr(research_readings, "current_rules", original)
    detail = await reader.get(receipt.reading_id, "local")
    assert (
        detail.artifact.rules == legacy
        and legacy_output(detail.artifact.request.inputs, legacy, tmp_path) == request.output
    )
