"""Known-time, readonly REST and degraded daily references on actual archive writes."""

from datetime import timedelta

import pytest
from test_research_divergence import event, history_case
from test_research_momentum import projection
from test_research_publication import publisher as publisher
from test_research_temporal import counts, publish
from test_research_workbench_api import api as api

from app.schemas.research_divergence import ResearchDivergenceContext
from app.services.research_divergence_reader import (
    ResearchDivergenceError,
    ResearchDivergenceService,
)


async def archived_case(publications, *, timeframe="4h", **options):
    _, history = history_case(timeframe=timeframe, **options)
    return await publish(
        publications,
        history.received_at - timedelta(seconds=1),
        seen=history.received_at,
        bars=history.candles,
        timeframe=timeframe,
        asset=history.series.asset,
        product=history.series.product,
    )


async def test_known_cutoff_archive_read_is_exact_repeatable_and_never_writes(publisher):
    snapshot, history = await archived_case(publisher)
    as_of = snapshot.published_at + timedelta(seconds=1)
    service = ResearchDivergenceService(publisher, clock=lambda: as_of)
    args = dict(
        asset="BTC",
        product="SPOT",
        as_of=as_of,
        four_hour_snapshot_id=snapshot.snapshot_id,
    )
    before = await counts(publisher)
    result = await service.read(**args)
    assert result.daily_status == "not_requested" and result.daily is None
    assert (
        result.four_hour.status == "ready"
        and event(result.four_hour).metrics[0].kind == "regular_bullish"
    )
    assert result.four_hour.history_document == snapshot.history_document
    assert result == await service.read(**args)
    encoded = result.model_dump(mode="json")
    assert isinstance(encoded["four_hour"]["events"][0]["first"]["price"], str)
    assert result == ResearchDivergenceContext.model_validate(encoded)
    for changes, code, status in [
        ({"asset": "ETH"}, "scope_mismatch", 422),
        ({"product": "SWAP"}, "scope_mismatch", 422),
        ({"as_of": history.received_at - timedelta(microseconds=1)}, "price_not_known", 404),
        ({"as_of": as_of + timedelta(microseconds=1)}, "cutoff_not_known", 422),
        ({"as_of": as_of.replace(tzinfo=None)}, "cutoff_not_known", 422),
    ]:
        with pytest.raises(ResearchDivergenceError, match=code) as caught:
            await service.read(**{**args, **changes})
        assert caught.value.status == status
    assert await counts(publisher) == before


@pytest.mark.parametrize("mode", ["projected", "not_known", "after_four_hour_close", "unreadable"])
async def test_daily_failure_never_erases_valid_four_hour_evidence(publisher, monkeypatch, mode):
    snapshot, _ = await archived_case(publisher, shift_days=100, touch=True)
    _, day_history = projection(
        [80] * (120 if mode == "after_four_hour_close" else 116), timeframe="1d"
    )
    daily, _ = await publish(
        publisher,
        day_history.received_at - timedelta(seconds=1),
        timeframe="1d",
        bars=day_history.candles,
        seen=day_history.received_at,
    )
    as_of = max(snapshot.published_at, daily.published_at) + timedelta(seconds=1)
    original = publisher.history

    async def history(value):
        if mode == "unreadable" and value.snapshot_id == daily.snapshot_id:
            raise OSError("unit fixture: document unavailable")
        return await original(value)

    monkeypatch.setattr(publisher, "history", history)
    before = await counts(publisher)
    result = await ResearchDivergenceService(publisher, clock=lambda: as_of).read(
        asset="BTC",
        product="SPOT",
        as_of=as_of,
        four_hour_snapshot_id=snapshot.snapshot_id,
        day_snapshot_id="research-price:" + "f" * 64 if mode == "not_known" else daily.snapshot_id,
    )
    assert result.daily_status == mode
    assert result.four_hour.status == "ready" and result.four_hour.events
    if mode == "projected":
        assert result.daily.status == "ready"
        assert any(
            c.source_series.timeframe == "1d" for e in result.four_hour.events for c in e.contacts
        )
    else:
        assert result.daily is None
    assert await counts(publisher) == before


async def test_wrong_daily_market_is_rejected_and_primary_corruption_is_explicit(
    publisher, monkeypatch
):
    snapshot, _ = await archived_case(publisher)
    daily, _ = await archived_case(publisher, asset="ETH", timeframe="1d")
    as_of = max(snapshot.published_at, daily.published_at) + timedelta(seconds=1)
    service = ResearchDivergenceService(publisher, clock=lambda: as_of)
    args = dict(
        asset="BTC", product="SPOT", as_of=as_of, four_hour_snapshot_id=snapshot.snapshot_id
    )
    with pytest.raises(ResearchDivergenceError, match="scope_mismatch"):
        await service.read(**args, day_snapshot_id=daily.snapshot_id)

    async def damaged(_):
        raise ValueError("unit fixture: corrupt archive")

    monkeypatch.setattr(publisher, "history", damaged)
    with pytest.raises(ResearchDivergenceError, match="price_unreadable") as caught:
        await service.read(**args)
    assert caught.value.status == 503


async def test_rest_contract_openapi_bounds_and_store_failure(api, monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError

    client, workbench, app = api
    snapshot, _ = await archived_case(workbench.publications)
    params = dict(
        product="SPOT",
        as_of=(snapshot.published_at + timedelta(seconds=1)).isoformat(),
        four_hour_snapshot_id=snapshot.snapshot_id,
    )
    path = "/api/v1/research/divergence-context/BTC"
    before = await counts(workbench.publications)
    response = await client.get(path, params=params)
    assert response.status_code == 200, response.text
    data = ResearchDivergenceContext.model_validate(response.json())
    assert data.four_hour.snapshot_id == snapshot.snapshot_id and data.four_hour.status == "ready"
    for changes in ({"limit": 25}, {"expiry_bars": 0}, {"four_hour_snapshot_id": "bad"}):
        assert (await client.get(path, params={**params, **changes})).status_code == 422
    assert (await client.get(path, params={**params, "product": "SWAP"})).status_code == 422
    assert (
        await client.get(
            path, params={**params, "four_hour_snapshot_id": "research-price:" + "f" * 64}
        )
    ).status_code == 404
    assert await counts(workbench.publications) == before
    spec = app.openapi()["paths"]["/api/v1/research/divergence-context/{asset}"]["get"]
    assert spec["responses"]["200"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "ResearchDivergenceContext"
    )

    async def failed(*args, **kwargs):
        raise SQLAlchemyError("unit fixture: store unavailable")

    monkeypatch.setattr(workbench.publications, "snapshot", failed)
    response = await client.get(path, params=params)
    assert (
        response.status_code == 503
        and response.json()["detail"] == "research_divergence_store_unavailable"
    )
