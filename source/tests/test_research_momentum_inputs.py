"""Optional momentum reaches REST and historical inputs without changing v14."""

import json
import subprocess
from copy import deepcopy
from datetime import timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError
from test_research_condition_reading import condition_request
from test_research_historical_inputs import setup_prices
from test_research_publication import publisher as publisher
from test_research_temporal import CLOSE, counts, publish
from test_research_workbench_api import api as api

from app.schemas.research_momentum import ResearchMomentumInputs
from app.schemas.research_observations import ResearchSnapshotObservations
from app.schemas.research_reading import ReadingRules
from app.services.research_observations import ResearchObservationError, ResearchObservationService
from app.services.research_reading_inputs import ReadingError
from app.services.research_reading_rules import validate_rules
from app.services.research_readings import ReadingService


async def observe(publisher, four, day=None, **kwargs):
    cutoff = max(four.published_at, CLOSE) + timedelta(minutes=1)
    return await ResearchObservationService(publisher, clock=lambda: cutoff).read(
        asset=four.analysis.series.asset,
        product=four.analysis.series.product,
        snapshot_id=four.snapshot_id,
        as_of=cutoff,
        day_snapshot_id=day.snapshot_id if day else None,
        **kwargs,
    )


@pytest.mark.parametrize("asset", ["BTC", "ETH", "HYPE", "OKB"])
@pytest.mark.parametrize("product", ["SPOT", "SWAP"])
async def test_both_periods_are_bound_repeatable_and_read_only(publisher, asset, product):
    _, day, four = await setup_prices(publisher, asset=asset, product=product)
    before = await counts(publisher)
    result = await observe(publisher, four, day, include_momentum=True)
    assert result.condition_context is None and result.historical_research is None
    momentum = result.momentum
    assert momentum.daily_status == "projected"
    assert momentum.four_hour.snapshot_id == four.snapshot_id
    assert momentum.daily.snapshot_id == day.snapshot_id
    assert momentum.four_hour.series.asset == momentum.daily.series.asset == asset
    assert momentum.four_hour.series.product == momentum.daily.series.product == product
    assert momentum.four_hour.status == momentum.daily.status == "ready"
    assert momentum.four_hour.current.macd.histogram == 0
    assert result == await observe(publisher, four, day, include_momentum=True)
    assert await counts(publisher) == before


def legacy_output(inputs, rules, folder):
    for name, source in rules.files.items():
        (folder / name).write_bytes(source.encode("utf-8"))
    entry = (
        "reading_v28.js"
        if rules.reader_version == "research-reading-v28"
        else "reading_v27.js"
        if rules.reader_version == "research-reading-v27"
        else "reading_v26.js"
        if rules.reader_version == "research-reading-v26"
        else "reading_v25.js"
        if rules.reader_version == "research-reading-v25"
        else "reading_v24.js"
        if rules.reader_version == "research-reading-v24"
        else "reading_v23.js"
        if rules.reader_version == "research-reading-v23"
        else "reading_v22.js"
        if rules.reader_version == "research-reading-v22"
        else "reading_v21.js"
        if rules.reader_version == "research-reading-v21"
        else "reading_v20.js"
        if rules.reader_version == "research-reading-v20"
        else "reading_v19.js"
        if rules.reader_version == "research-reading-v19"
        else "reading_v18.js"
        if rules.reader_version == "research-reading-v18"
        else "reasoning.js"
    )
    uri = (folder / entry).as_uri()
    script = (
        f"import{{researchReading}}from{json.dumps(uri)};"
        "import{readFileSync}from'node:fs';"
        "process.stdout.write(JSON.stringify(researchReading(JSON.parse(readFileSync(0,'utf8')))));"
    )
    return json.loads(
        subprocess.check_output(
            ["node", "--input-type=module", "-e", script],
            input=json.dumps(inputs),
            text=True,
            encoding="utf-8",
        )
    )


async def test_default_and_original_v14_capture_do_not_consume_new_input(
    publisher, monkeypatch, tmp_path
):
    from app.services import research_readings

    original = research_readings.current_rules
    legacy = validate_rules(
        ReadingRules.model_validate_json(
            (Path(__file__).parent / "fixtures/research-reading-v14.rules.json").read_bytes()
        )
    )
    assert legacy.rule_digest == "07b69239664bd5f8970b09bb735ac48ca6d182241779a1d4b676884c47a23ae4"
    request, _, cutoff = await condition_request(publisher)
    for key in (
        "compression",
        "compressionError",
        "compressionEpisodes",
        "compressionEpisodeErrors",
        "participation",
        "participationError",
    ):
        request.inputs.pop(key, None)
    assert request.inputs["observations"]["momentum"] is None
    request = request.model_copy(
        update={
            "rule_digest": legacy.rule_digest,
            "output": legacy_output(request.inputs, legacy, tmp_path),
        }
    )
    monkeypatch.setattr(research_readings, "current_rules", lambda: legacy)
    four, day = [p["snapshot"] for p in reversed(request.inputs["data"]["prices"])]
    service = ResearchObservationService(publisher, clock=lambda: cutoff)
    observations = await service.read(
        asset="BTC",
        product="SPOT",
        snapshot_id=four["snapshot_id"],
        as_of=cutoff,
        include_context=True,
        include_historical=True,
        include_momentum=True,
        day_snapshot_id=day["snapshot_id"],
    )
    raw = deepcopy(request.inputs)
    raw["observations"] = observations.model_dump(mode="json")
    altered = request.model_copy(
        update={"inputs": raw, "output": legacy_output(raw, legacy, tmp_path)}
    )
    before = await counts(publisher)
    with pytest.raises(ReadingError, match="momentum_version_invalid"):
        await ReadingService(publisher, clock=lambda: cutoff).capture(
            altered, tenant_id="local", actor_id="a"
        )
    assert await counts(publisher) == before
    request.inputs["observations"].pop("momentum")
    request = request.model_copy(update={"output": legacy_output(request.inputs, legacy, tmp_path)})
    reader = ReadingService(publisher, clock=lambda: cutoff)
    receipt = await reader.capture(request, tenant_id="local", actor_id="a")
    monkeypatch.setattr(research_readings, "current_rules", original)
    detail = await reader.get(receipt.reading_id, "local")
    assert "momentum" not in detail.artifact.request.inputs["observations"]
    assert detail.artifact.request == request
    assert await reader.capture(request, tenant_id="local", actor_id="a") == receipt
    assert legacy_output(detail.artifact.request.inputs, legacy, tmp_path) == request.output


async def test_historical_momentum_uses_old_prices_and_no_recursive_context(publisher):
    old, day, four = await setup_prices(publisher)
    before = await counts(publisher)
    result = await observe(
        publisher, four, day, include_momentum=True, include_context=True, include_historical=True
    )
    old_observations = result.historical_research.observations
    assert old_observations.condition_context is None
    assert old_observations.momentum.four_hour.snapshot_id == old.snapshot_id
    assert old_observations.momentum.daily.snapshot_id == day.snapshot_id
    assert old_observations.momentum.as_of == CLOSE - timedelta(milliseconds=1)
    assert result.momentum.as_of == CLOSE + timedelta(minutes=1)
    assert old_observations.momentum.four_hour.event_time_ms == result.price.from_close_ms
    assert result.momentum.four_hour.event_time_ms == result.price.to_close_ms
    assert await counts(publisher) == before


async def test_midnight_history_does_not_borrow_the_new_daily_close(publisher):
    close = CLOSE.replace(hour=0)
    previous_day, _ = await publish(publisher, close - timedelta(days=1), timeframe="1d")
    await publish(publisher, close - timedelta(hours=4))
    current_day, _ = await publish(publisher, close, timeframe="1d")
    four, _ = await publish(publisher, close)
    result = await observe(
        publisher,
        four,
        current_day,
        include_momentum=True,
        include_context=True,
        include_historical=True,
    )
    assert result.momentum.daily.snapshot_id == current_day.snapshot_id
    old = result.historical_research.observations.momentum
    assert old.daily.snapshot_id == previous_day.snapshot_id
    assert old.daily.event_time_ms < result.momentum.daily.event_time_ms


async def test_daily_absent_unknown_corrupt_and_newer_than_4h_are_separate(publisher, monkeypatch):
    _, day, four = await setup_prices(publisher)
    missing = await observe(publisher, four, include_momentum=True)
    assert missing.momentum.daily_status == "not_requested"
    fake = day.model_copy(update={"snapshot_id": "research-price:" + "f" * 64})
    unknown = await observe(publisher, four, fake, include_momentum=True)
    assert unknown.momentum.daily_status == "not_known"
    wrong, _ = await publish(publisher, CLOSE.replace(hour=0), timeframe="1d", asset="ETH")
    with pytest.raises(ResearchObservationError) as error:
        await observe(publisher, four, wrong, include_momentum=True)
    assert error.value.status == 422
    later, _ = await publish(publisher, CLOSE.replace(hour=0) + timedelta(days=1), timeframe="1d")
    cutoff = later.published_at + timedelta(minutes=1)
    result = await ResearchObservationService(publisher, clock=lambda: cutoff).read(
        asset="BTC",
        product="SPOT",
        snapshot_id=four.snapshot_id,
        as_of=cutoff,
        day_snapshot_id=later.snapshot_id,
        include_momentum=True,
    )
    assert result.momentum.daily_status == "after_four_hour_close" and result.momentum.daily is None
    original = publisher.history

    async def damaged(snapshot):
        if snapshot.snapshot_id == day.snapshot_id:
            raise OSError("fixture missing daily archive")
        return await original(snapshot)

    monkeypatch.setattr(publisher, "history", damaged)
    result = await observe(publisher, four, day, include_momentum=True)
    assert result.momentum.daily_status == "unreadable" and result.momentum.daily is None
    assert result.momentum.four_hour.status == "ready"


async def test_observation_dto_cannot_rebind_momentum_or_use_future_microsecond(publisher):
    _, day, four = await setup_prices(publisher)
    result = await observe(publisher, four, day, include_momentum=True, include_context=True)
    raw = result.model_dump(mode="json")
    raw["momentum"]["four_hour"]["input_hash"] = "f" * 64
    with pytest.raises(ValidationError, match="momentum_identity"):
        ResearchSnapshotObservations.model_validate(raw)
    raw = result.momentum.model_dump(mode="json")
    raw["four_hour"]["source_available_at"] = (CLOSE - timedelta(microseconds=1)).isoformat()
    with pytest.raises(ValidationError, match="source_clock"):
        ResearchMomentumInputs.model_validate(raw)


async def test_opt_in_rest_and_openapi_expose_exact_values_without_enqueue(api):
    client, workbench, app = api
    _, day, four = await setup_prices(workbench.publications)
    params = dict(
        product="SPOT",
        snapshot_id=four.snapshot_id,
        as_of=(CLOSE + timedelta(minutes=1)).isoformat(),
        day_snapshot_id=day.snapshot_id,
        include_context=True,
    )
    default = await client.get("/api/v1/research/observations/BTC", params=params)
    assert default.status_code == 200 and default.json()["momentum"] is None
    response = await client.get(
        "/api/v1/research/observations/BTC", params={**params, "include_momentum": True}
    )
    assert response.status_code == 200
    momentum = response.json()["momentum"]
    assert momentum["formula_version"] == "crypto-momentum-v1"
    assert momentum["daily_status"] == "projected"
    assert momentum["four_hour"]["current"]["macd"]["histogram"] == "0"
    parameter = next(
        p
        for p in app.openapi()["paths"]["/api/v1/research/observations/{asset}"]["get"][
            "parameters"
        ]
        if p["name"] == "include_momentum"
    )
    assert parameter["schema"]["default"] is False
