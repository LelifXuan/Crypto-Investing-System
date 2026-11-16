"""Published common-pair REST, native day independence and shared source-session budget."""

import asyncio
from datetime import timedelta

import pytest
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError
from test_research_participation import inputs
from test_research_participation_comparison import short_case
from test_research_participation_reader import legacy_capture
from test_research_publication import publisher as publisher
from test_research_temporal import counts, publish
from test_research_workbench_api import api as api

from app.api.dependencies import CurrentUser, get_current_user
from app.repositories.research_participation import ParticipationRepository
from app.services.research_participation_comparison_reader import (
    ResearchParticipationComparisonService,
)
from app.services.research_participation_reader import (
    ResearchParticipationError,
    ResearchParticipationService,
)


async def published_case(pub):
    snap, history, _, _ = short_case()
    four, _ = await publish(
        pub, snap.published_at - timedelta(seconds=1), bars=history.candles, seen=snap.published_at
    )
    _, _, _, _, bodies = inputs(count=20, deltas=[1] * 20)
    attempt, _ = await legacy_capture(pub, bodies, known=snap.published_at + timedelta(seconds=2))
    as_of = snap.published_at + timedelta(seconds=10)
    return four, attempt, as_of


def read_args(four, as_of):
    return dict(asset="BTC", product="SPOT", as_of=as_of, four_hour_snapshot_id=four.snapshot_id)


def find_pair(context):
    return next(p for p in context.four_hour.pairs if p.first.index == 5 and p.second.index == 14)


async def test_published_comparisons_bind_independent_sources_and_trace_loader_stays_equal(
    publisher,
):
    four, attempt, as_of = await published_case(publisher)
    before = await counts(publisher)
    result = await ResearchParticipationComparisonService(publisher, clock=lambda: as_of).read(
        **read_args(four, as_of)
    )
    observed = find_pair(result)
    assert observed.metrics[0].kind == observed.metrics[1].kind == "regular_bullish"
    assert observed.metrics[1].raw_change == 9
    assert (
        result.spot.source.attempt_id
        == result.swap.source.attempt_id
        == result.oi.source.attempt_id
        == attempt
    )
    assert observed.metrics[1].knowledge_floor_at == result.spot.source.published_at
    trace = await ResearchParticipationService(publisher, clock=lambda: as_of).read(
        **read_args(four, as_of)
    )
    assert trace.spot_cvd.source == result.spot.source
    assert trace.four_hour.input_hash == result.four_hour.input_hash
    assert await counts(publisher) == before


async def test_one_source_index_error_keeps_other_comparisons(publisher, monkeypatch):
    four, _, as_of = await published_case(publisher)
    original = ParticipationRepository.candidates

    async def candidates(self, **kwargs):
        if kwargs["kind"] == "spot":
            raise OperationalError("SELECT fixture", {}, RuntimeError("fixture unavailable"))
        return await original(self, **kwargs)

    monkeypatch.setattr(ParticipationRepository, "candidates", candidates)
    result = await ResearchParticipationComparisonService(publisher, clock=lambda: as_of).read(
        **read_args(four, as_of)
    )
    observed = find_pair(result)
    assert result.spot.source.availability == "source_unavailable"
    assert (
        observed.metrics[1].raw_change is None and observed.metrics[1].status == "coverage_missing"
    )
    assert observed.metrics[0].status == observed.metrics[2].status == "observed"
    assert observed.quantity_oi.status == "endpoints_observed"


async def test_native_day_and_failed_daily_archive_do_not_erase_four_hour(publisher):
    four, _, as_of = await published_case(publisher)
    snap, history, _, _ = short_case(timeframe="1d")
    day, _ = await publish(
        publisher,
        snap.published_at - timedelta(seconds=1),
        bars=history.candles,
        timeframe="1d",
        seen=snap.published_at,
    )
    # The day root closes after the primary price, so the reader keeps it separate.
    clock = max(as_of, day.published_at)
    service = ResearchParticipationComparisonService(publisher, clock=lambda: clock)
    result = await service.read(**read_args(four, clock), day_snapshot_id=day.snapshot_id)
    assert result.daily is None and result.daily_status == "after_four_hour_close"
    assert find_pair(result).metrics[1].raw_change == 9
    # A smaller native daily history fits the 4H price boundary and is projected independently.
    small_snap, small_history, _, _ = short_case(timeframe="1d")
    bars = small_history.candles[:3]
    close = four.analysis.event_time_ms
    day, _ = await publish(
        publisher,
        four.published_at - timedelta(seconds=1),
        bars=bars,
        timeframe="1d",
        seen=four.published_at,
    )
    assert day.analysis.event_time_ms <= close
    result = await service.read(**read_args(four, clock), day_snapshot_id=day.snapshot_id)
    assert result.daily_status == "projected" and result.daily.series.timeframe == "1d"
    publisher.documents._path(day.history_document).write_bytes(b"fixture-broken-archive")
    failed = await service.read(**read_args(four, clock), day_snapshot_id=day.snapshot_id)
    assert failed.daily_status == "unreadable" and failed.daily is None
    assert find_pair(failed).metrics[1].raw_change == 9


async def test_as_of_and_explicit_pins_do_not_silently_select_later_data(publisher):
    four, attempt, as_of = await published_case(publisher)
    service = ResearchParticipationComparisonService(publisher, clock=lambda: as_of)
    early = four.published_at + timedelta(seconds=1)
    result = await service.read(**read_args(four, early))
    assert find_pair(result).metrics[1].status == "coverage_missing"
    with pytest.raises(ResearchParticipationError, match="attempt_not_known"):
        await service.read(**read_args(four, early), spot_attempt_id=attempt)
    with pytest.raises(ResearchParticipationError, match="price_scope_mismatch"):
        await service.read(**{**read_args(four, as_of), "asset": "ETH"})


@pytest.mark.parametrize("change", ["knowledge", "source_asset", "source_kind"])
async def test_context_rejects_changed_knowledge_or_source_identity(publisher, change):
    four, _, as_of = await published_case(publisher)
    result = await ResearchParticipationComparisonService(publisher, clock=lambda: as_of).read(
        **read_args(four, as_of)
    )
    body = result.model_dump(mode="json")
    if change == "knowledge":
        target = next(
            p
            for p in body["four_hour"]["pairs"]
            if p["first"]["index"] == 5 and p["second"]["index"] == 14
        )
        target["metrics"][1]["knowledge_floor_at"] = four.published_at.isoformat()
    elif change == "source_asset":
        body["spot"]["source"]["source_key"] = "coinglass:ETH:flow"
    else:
        body["spot"]["source"]["kind"] = "swap"
    with pytest.raises(ValidationError):
        type(result).model_validate(body)


async def test_rest_read_only_roles_openapi_and_shared_session_limit(api, monkeypatch):
    client, workbench, app = api
    pub = workbench.publications
    four, _, as_of = await published_case(pub)
    before = await counts(pub)
    original = ParticipationRepository.candidates
    active, peak = 0, 0

    async def measured(self, **kwargs):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.01)
            return await original(self, **kwargs)
        finally:
            active -= 1

    def forbidden(*args, **kwargs):
        raise AssertionError("GET attempted source HTTP or a refresh")

    monkeypatch.setattr(ParticipationRepository, "candidates", measured)
    monkeypatch.setattr(workbench, "refresh", forbidden)
    monkeypatch.setattr("socket.socket.connect", forbidden)
    monkeypatch.setattr("app.services.refresh_jobs.RefreshJobService.enqueue", forbidden)
    params = dict(product="SPOT", as_of=as_of.isoformat(), four_hour_snapshot_id=four.snapshot_id)
    trace, comparison = await asyncio.gather(
        client.get("/api/v1/research/participation/BTC", params=params),
        client.get("/api/v1/research/participation-comparisons/BTC", params=params),
    )
    assert trace.status_code == comparison.status_code == 200, comparison.text
    assert peak == 3 and active == 0
    assert await counts(pub) == before
    schema = (await client.get("/openapi.json")).json()
    assert schema["paths"]["/api/v1/research/participation-comparisons/{asset}"]["get"][
        "responses"
    ]["200"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "ParticipationComparisonContext"
    )
    for patch in (
        {"limit": 65},
        {"expiry_bars": 121},
        {"as_of": "2026-01-01T00:00:00"},
        {"spot_attempt_id": "invalid"},
    ):
        assert (
            await client.get(
                "/api/v1/research/participation-comparisons/BTC", params={**params, **patch}
            )
        ).status_code == 422
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="u", tenant_id="local", username="u", roles=[], is_active=True
    )
    assert (
        await client.get("/api/v1/research/participation-comparisons/BTC", params=params)
    ).status_code == 403
