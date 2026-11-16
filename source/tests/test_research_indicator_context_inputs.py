"""Eight market scopes, known clocks, no writes, typed REST and opt-in defaults."""

from datetime import timedelta

import pytest
from pydantic import ValidationError
from test_research_historical_inputs import setup_prices
from test_research_publication import publisher as publisher
from test_research_temporal import CLOSE, counts, publish
from test_research_workbench_api import api as api

from app.schemas.research_observations import ResearchSnapshotObservations
from app.services.research_observations import ResearchObservationError, ResearchObservationService


async def observe(publisher, four, day=None, **kwargs):
    cutoff = max(four.published_at, CLOSE) + timedelta(minutes=1)
    return await ResearchObservationService(publisher, clock=lambda: cutoff).read(
        asset=four.analysis.series.asset,
        product=four.analysis.series.product,
        snapshot_id=four.snapshot_id,
        as_of=cutoff,
        day_snapshot_id=day.snapshot_id if day else None,
        include_indicator_context=True,
        **kwargs,
    )


@pytest.mark.parametrize("asset", ["BTC", "ETH", "HYPE", "OKB"])
@pytest.mark.parametrize("product", ["SPOT", "SWAP"])
async def test_independent_day_four_hour_current_and_previous_are_repeatable_read_only(
    publisher, asset, product
):
    old, day, four = await setup_prices(publisher, asset=asset, product=product)
    before = await counts(publisher)
    result = await observe(publisher, four, day, include_context=True, include_historical=True)
    assert result.indicator_context.daily.snapshot_id == day.snapshot_id
    assert result.indicator_context.four_hour.snapshot_id == four.snapshot_id
    assert result.indicator_context.volume_unit == (
        "contracts" if product == "SWAP" else "base_asset"
    )
    historical = result.historical_research.observations
    assert historical.condition_context is None
    assert historical.indicator_context.four_hour.snapshot_id == old.snapshot_id
    assert historical.indicator_context.as_of == CLOSE - timedelta(milliseconds=1)
    assert result == await observe(
        publisher, four, day, include_context=True, include_historical=True
    )
    assert await counts(publisher) == before


async def test_daily_absence_wrong_market_and_missing_archive_are_distinct(publisher, monkeypatch):
    _, day, four = await setup_prices(publisher)
    assert (await observe(publisher, four)).indicator_context.daily_status == "not_requested"
    unknown = day.model_copy(update={"snapshot_id": "research-price:" + "f" * 64})
    assert (await observe(publisher, four, unknown)).indicator_context.daily_status == "not_known"
    wrong, _ = await publish(publisher, CLOSE.replace(hour=0), timeframe="1d", asset="ETH")
    with pytest.raises(ResearchObservationError) as error:
        await observe(publisher, four, wrong)
    assert error.value.status == 422
    original = publisher.history

    async def damaged(snap):
        if snap.snapshot_id == day.snapshot_id:
            raise OSError("fixture unavailable")
        return await original(snap)

    monkeypatch.setattr(publisher, "history", damaged)
    result = await observe(publisher, four, day)
    assert (
        result.indicator_context.daily_status == "unreadable"
        and result.indicator_context.daily is None
    )
    assert result.indicator_context.four_hour.status == "ready"


async def test_context_cannot_rebind_price_or_daily_identity(publisher):
    _, day, four = await setup_prices(publisher)
    result = await observe(publisher, four, day, include_context=True)
    raw = result.model_dump(mode="json")
    raw["indicator_context"]["four_hour"]["input_hash"] = "f" * 64
    with pytest.raises(ValidationError, match="context_identity_invalid"):
        ResearchSnapshotObservations.model_validate(raw)


async def test_rest_opt_in_openapi_and_no_enqueue(api):
    client, workbench, app = api
    _, day, four = await setup_prices(workbench.publications)
    params = dict(
        product="SPOT",
        snapshot_id=four.snapshot_id,
        as_of=(CLOSE + timedelta(minutes=1)).isoformat(),
        day_snapshot_id=day.snapshot_id,
        include_context=True,
    )
    before = await counts(workbench.publications)
    default = await client.get("/api/v1/research/observations/BTC", params=params)
    assert default.status_code == 200 and default.json()["indicator_context"] is None
    response = await client.get(
        "/api/v1/research/observations/BTC", params={**params, "include_indicator_context": True}
    )
    assert response.status_code == 200, response.text
    context = response.json()["indicator_context"]
    assert context["formula_version"] == "crypto-indicator-context-v1"
    assert context["daily_status"] == "projected"
    assert context["four_hour"]["current"]["kdj"]["status"] == "ready"
    assert await counts(workbench.publications) == before
    parameter = next(
        p
        for p in app.openapi()["paths"]["/api/v1/research/observations/{asset}"]["get"][
            "parameters"
        ]
        if p["name"] == "include_indicator_context"
    )
    assert parameter["schema"]["default"] is False
