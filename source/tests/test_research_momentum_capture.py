"""v15 canonical two-period inputs, historical comparison and frozen capture."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest
from test_research_condition_reading import condition_request
from test_research_momentum import projection
from test_research_publication import publisher as publisher
from test_research_readings import reading_output
from test_research_temporal import counts, publish

from app.services.research_archive_inventory import inventory_archive
from app.services.research_observations import ResearchObservationService
from app.services.research_reading_inputs import ReadingError
from app.services.research_readings import ReadingService
from app.services.research_technical import trend_systems


async def momentum_request(publisher):
    _, four_history = projection([100 + (i % 7) ** 2 for i in range(240)])
    _, day_history = projection([100 + (i % 5) ** 2 for i in range(40)], timeframe="1d")
    close = datetime.fromtimestamp(
        (four_history.candles[-1].ts_open + four_history.series.duration_ms) // 1000,
        timezone.utc,
    )
    await publish(
        publisher, close - timedelta(days=1), timeframe="1d", bars=day_history.candles[:-1]
    )
    await publish(publisher, close - timedelta(hours=4), bars=four_history.candles[:-1])
    day, _ = await publish(publisher, close, timeframe="1d", bars=day_history.candles)
    four, _ = await publish(publisher, close, bars=four_history.candles)
    base, _, _ = await condition_request(publisher)
    cutoff = close + timedelta(minutes=1)
    state = deepcopy(base.inputs)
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
            for s in (day, four)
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
            day_snapshot_id=day.snapshot_id,
        )
    ).model_dump(mode="json")
    return base.model_copy(update={"inputs": state, "output": reading_output(state)}), cutoff


async def test_v15_captures_complete_inputs_and_same_rule_scenario_comparison(publisher):
    request, cutoff = await momentum_request(publisher)
    assert request.output["version"] == "research-reading-v28"
    assert "4H：" in request.output["momentumTakeaway"]
    assert "日线：" in request.output["momentumTakeaway"]
    assert any(r["id"] == "momentum" for r in request.output["reasons"])
    assert request.output["situation"]["groups"]["momentum"]["state"] == "observed"
    assert any(
        c["group"].startswith("momentum") for c in request.output["scenarioChanges"]["changes"]
    )
    before = await counts(publisher)
    reader = ReadingService(publisher, clock=lambda: cutoff)
    receipt = await reader.capture(request, tenant_id="local", actor_id="a")
    detail = await reader.get(receipt.reading_id, "local")
    assert len(detail.artifact.rules.files) == 33
    assert "momentum.js" in detail.artifact.rules.files
    assert reading_output(detail.artifact.request.inputs) == request.output
    assert await reader.capture(request, tenant_id="local", actor_id="a") == receipt
    assert await counts(publisher) == (before[0] + 1, before[1])
    assert (
        inventory_archive(
            publisher.documents.root.parent / "publication.db", publisher.documents.root
        ).status
        == "ready"
    )


@pytest.mark.parametrize("tamper", ["current_rsi", "old_rsi", "current_macd", "old_daily"])
async def test_forged_momentum_is_independently_recomputed_before_append(publisher, tamper):
    request, cutoff = await momentum_request(publisher)
    state = deepcopy(request.inputs)
    current = state["observations"]["momentum"]
    old = state["observations"]["historical_research"]["observations"]["momentum"]
    if tamper == "current_rsi":
        current["four_hour"]["current"]["rsi"]["value"] = "20"
    elif tamper == "old_rsi":
        old["four_hour"]["current"]["rsi"]["value"] = "30"
    elif tamper == "current_macd":
        current["four_hour"]["current"]["macd"]["histogram"] = "999"
    else:
        old["daily"]["current"]["bollinger"]["bandwidth"] = "0.2"
    altered = request.model_copy(update={"inputs": state, "output": reading_output(state)})
    before = await counts(publisher)
    with pytest.raises(ReadingError, match="observations_changed"):
        await ReadingService(publisher, clock=lambda: cutoff).capture(
            altered, tenant_id="local", actor_id="a"
        )
    assert await counts(publisher) == before


async def test_chart_timeframe_does_not_change_momentum_or_its_historical_comparison(publisher):
    request, _ = await momentum_request(publisher)
    state = deepcopy(request.inputs)
    state["timeframe"] = "1d"
    result = reading_output(state)
    assert result["momentumTakeaway"] == request.output["momentumTakeaway"]
    assert (
        result["situation"]["groups"]["momentum"]
        == request.output["situation"]["groups"]["momentum"]
    )
    assert result["scenarioChanges"] == request.output["scenarioChanges"]
