"""Actual archive/known-head selection and read-only REST for the M2 supplement."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError
from test_research_divergence import history_case
from test_research_momentum import START, projection
from test_research_publication import publisher as publisher
from test_research_temporal import counts, publish
from test_research_workbench_api import api as api

from app.repositories.research_repository import ResearchRepository
from app.schemas.research_divergence_evolution import ResearchDivergenceEvolution
from app.services.research_divergence_evolution import ResearchDivergenceEvolutionService
from app.services.research_divergence_reader import ResearchDivergenceService
from app.services.research_horizons import DAY

UTC = timezone.utc


async def test_verified_current_reuse_binds_market_roots_clock_method_and_source(publisher):
    _, four, day, at = await archived_pair(publisher)
    args = dict(
        asset="BTC",
        product="SPOT",
        as_of=at,
        four_hour_snapshot_id=four.snapshot_id,
        day_snapshot_id=day.snapshot_id,
    )
    current = await ResearchDivergenceService(publisher).read(**args)
    service = ResearchDivergenceEvolutionService(publisher)
    expected = await service.read(**args)
    before = await counts(publisher)
    assert await service.read(**args, _verified_current=current) == expected
    for fault in ("product", "day", "clock", "method", "hash"):
        if fault == "product":
            bad = current.model_copy(update={"product": "SWAP"})
        elif fault == "day":
            bad = current.model_copy(update={"day_snapshot_id": None})
        elif fault == "clock":
            bad = current.model_copy(update={"as_of": at + timedelta(microseconds=1)})
        else:
            frame = current.four_hour.model_copy(
                update={
                    "expiry_bars" if fault == "method" else "input_hash": 13
                    if fault == "method"
                    else "f" * 64,
                }
            )
            bad = current.model_copy(update={"four_hour": frame})
        with pytest.raises(ValueError):
            await service.read(**args, _verified_current=bad)
    assert await counts(publisher) == before


async def archived_pair(publications, *, asset="BTC", product="SPOT", late=False):
    originals = [
        history_case(n, shift_days=200, asset=asset, product=product)[1] for n in (100, 101)
    ]
    current_close = datetime.fromtimestamp(
        (originals[1].candles[-1].ts_open + originals[1].series.duration_ms) // 1000, UTC
    )
    values = []
    for index, history in enumerate(originals):
        close = datetime.fromtimestamp(
            (history.candles[-1].ts_open + history.series.duration_ms) // 1000, UTC
        )
        seen = (
            current_close + timedelta(seconds=30)
            if late and index == 0
            else close + timedelta(seconds=1)
        )
        snapshot, _ = await publish(
            publications,
            close,
            asset=asset,
            product=product,
            bars=history.candles,
            seen=seen,
            parent=values[0].snapshot_id if index else None,
        )
        values.append(snapshot)
    daily_count = (int(current_close.timestamp() * 1000) - int(START.timestamp() * 1000)) // DAY
    day = None
    for count in (daily_count - 1, daily_count):
        _, history = projection([67] * count, timeframe="1d", asset=asset, product=product)
        close = START + timedelta(days=count)
        day, _ = await publish(
            publications,
            close,
            asset=asset,
            product=product,
            timeframe="1d",
            bars=history.candles,
            seen=close + timedelta(seconds=1),
        )
    return values[0], values[1], day, current_close + timedelta(minutes=2)


@pytest.mark.parametrize("asset", ["BTC", "ETH", "HYPE", "OKB"])
@pytest.mark.parametrize("product", ["SPOT", "SWAP"])
async def test_real_archive_projection_prior_selection_and_zero_writes(publisher, asset, product):
    old, four, day, at = await archived_pair(publisher, asset=asset, product=product)
    before = await counts(publisher)
    result = await ResearchDivergenceEvolutionService(publisher).read(
        asset=asset,
        product=product,
        as_of=at,
        four_hour_snapshot_id=four.snapshot_id,
        day_snapshot_id=day.snapshot_id,
        expiry_bars=40,
    )
    assert result.four_hour.kind == "compared"
    assert result.four_hour.previous_snapshot_id == old.snapshot_id
    assert any(c.kind == "price_confirmed" for c in result.four_hour.changes)
    assert result.daily.kind == "compared"
    assert result.weekly_four_hour.observations
    assert old.snapshot_id in result.dependency_snapshot_ids
    assert day.snapshot_id in result.dependency_snapshot_ids
    assert result.dependency_attempt_ids and not result.errors
    assert result == ResearchDivergenceEvolution.model_validate(result.model_dump(mode="json"))
    assert await counts(publisher) == before


async def test_late_old_root_and_parent_pointer_cannot_manufacture_prior_knowledge(publisher):
    old, four, day, at = await archived_pair(publisher, late=True)
    assert four.parent_snapshot_id == old.snapshot_id
    result = await ResearchDivergenceEvolutionService(publisher).read(
        asset="BTC",
        product="SPOT",
        as_of=at,
        four_hour_snapshot_id=four.snapshot_id,
        day_snapshot_id=day.snapshot_id,
    )
    assert result.four_hour.kind == "not_compared" and not result.four_hour.changes
    assert result.previous[0].status == "missing_publication"
    assert result.previous[0].snapshot_id is None


async def test_daily_archive_failure_preserves_four_hour_price_comparison(publisher, monkeypatch):
    _, four, day, at = await archived_pair(publisher)
    original = publisher.history

    async def history(snapshot):
        if snapshot.analysis.series.timeframe == "1d":
            raise OSError("fixture: daily bytes inaccessible")
        return await original(snapshot)

    monkeypatch.setattr(publisher, "history", history)
    result = await ResearchDivergenceEvolutionService(publisher).read(
        asset="BTC",
        product="SPOT",
        as_of=at,
        four_hour_snapshot_id=four.snapshot_id,
        day_snapshot_id=day.snapshot_id,
        expiry_bars=40,
    )
    assert result.four_hour.kind == "compared" and result.four_hour.changes
    assert result.weekly_four_hour.status == "unreadable" and result.errors
    assert result.current.daily_status == "unreadable" and result.daily is None
    assert day.snapshot_id in result.dependency_snapshot_ids


async def test_latest_success_attempt_restores_a_without_rewriting_a(publisher):
    old, four, day, at = await archived_pair(publisher)
    history = await publisher.history(old)
    rows = list(history.candles)
    rows[40] = rows[40].model_copy(update={"volume": rows[40].volume + 1})
    close = datetime.fromtimestamp(old.analysis.event_time_ms // 1000, UTC)
    await publish(publisher, close, bars=tuple(rows), seen=close + timedelta(minutes=1))
    async with publisher.database.writer_session() as session:
        attempt = await ResearchRepository(session).append_source_attempt(
            history.series.key,
            dict(
                status="ready",
                checked_at=(close + timedelta(minutes=2)).isoformat(),
                snapshot_id=old.snapshot_id,
            ),
            at=close + timedelta(minutes=2, milliseconds=1),
        )
    result = await ResearchDivergenceEvolutionService(publisher).read(
        asset="BTC",
        product="SPOT",
        as_of=at,
        four_hour_snapshot_id=four.snapshot_id,
        day_snapshot_id=day.snapshot_id,
        expiry_bars=40,
    )
    assert result.previous[0].snapshot_id == old.snapshot_id
    assert result.previous[0].source_attempt_id == attempt
    assert result.four_hour.kind == "compared" and not result.four_hour.revised_bars


async def test_rest_validation_openapi_and_missing_day_remain_read_only(api, monkeypatch):
    client, workbench, app = api
    old, four, day, at = await archived_pair(workbench.publications)

    def forbidden(*args, **kwargs):
        pytest.fail("evolution read started a refresh")

    monkeypatch.setattr(workbench, "refresh", forbidden)
    monkeypatch.setattr(workbench.publications, "refresh", forbidden)
    args = dict(
        product="SPOT",
        as_of=at.isoformat(),
        four_hour_snapshot_id=four.snapshot_id,
        day_snapshot_id=day.snapshot_id,
        expiry_bars=40,
    )
    before = await counts(workbench.publications)
    response = await client.get("/api/v1/research/divergence-evolution/BTC", params=args)
    assert response.status_code == 200, response.text
    value = response.json()
    assert value["four_hour"]["kind"] == "compared" and not workbench.jobs._tasks
    for changes in (
        dict(product="FUTURES"),
        dict(limit=25),
        dict(expiry_bars=0),
        dict(as_of=at.replace(tzinfo=None).isoformat()),
    ):
        invalid = await client.get(
            "/api/v1/research/divergence-evolution/BTC", params={**args, **changes}
        )
        assert invalid.status_code == 422, invalid.text
    unknown = await client.get(
        "/api/v1/research/divergence-evolution/BTC",
        params={
            **args,
            "day_snapshot_id": "research-price:" + "f" * 64,
        },
    )
    assert unknown.status_code == 200
    assert unknown.json()["weekly_four_hour"]["status"] == "not_known"
    assert "research-price:" + "f" * 64 not in unknown.json()["dependency_snapshot_ids"]
    schema = app.openapi()["paths"]["/api/v1/research/divergence-evolution/{asset}"]["get"]
    assert "ResearchDivergenceEvolution" in str(schema["responses"]["200"])
    tampered = deepcopy(value)
    tampered["dependency_snapshot_ids"].remove(old.snapshot_id)
    with pytest.raises(ValidationError, match="unprotected_prior_root"):
        ResearchDivergenceEvolution.model_validate(tampered)
    assert await counts(workbench.publications) == before
