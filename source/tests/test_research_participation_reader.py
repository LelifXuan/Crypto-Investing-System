"""Real archived publications, independent fallback, boundary witnesses and read-only REST."""

import hashlib
import json
from datetime import timedelta

import pytest
from sqlalchemy.exc import OperationalError
from test_research_momentum import projection
from test_research_participation import inputs, request_source
from test_research_publication import publisher as publisher
from test_research_temporal import counts, publish
from test_research_workbench_api import api as api

from app.api.dependencies import CurrentUser, get_current_user
from app.integrations.coinglass_flow import flow_facts
from app.integrations.coinglass_research import CoinGlassResearchClient
from app.repositories.research_participation import ParticipationRepository
from app.repositories.research_repository import ResearchRepository
from app.services.research_participation_reader import (
    ResearchParticipationError,
    ResearchParticipationService,
)


async def published_price(publisher, *, product="SPOT", asset="BTC"):
    snap, history, _, cutoff, bodies = inputs(asset=asset, product=product)
    four, _ = await publish(
        publisher,
        snap.analysis.calculated_at - timedelta(seconds=1),
        asset=asset,
        product=product,
        bars=history.candles,
        seen=snap.published_at,
    )
    return four, cutoff, bodies


async def legacy_capture(publisher, bodies, *, known, asset="BTC", override=None, received=None):
    raw = {k: json.loads(v)["data"] for k, v in bodies.items()}
    captures = {
        k: (
            rows,
            hashlib.sha256(bodies[k]).hexdigest(),
            received.get(k, known) if received else known,
        )
        for k, rows in raw.items()
    }
    facts = flow_facts(asset, captures)
    hashes = {k: publisher.documents.put(v) for k, v in bodies.items()}
    documents = list(hashes.values())
    for _, body in facts:
        documents.append(publisher.documents.put(body))
    async with publisher.database.writer_session() as session:
        repository = ResearchRepository(session)
        ids = [
            (await repository.append_fact(f, recorded_at=known + timedelta(seconds=1))).fact_id
            for f, _ in facts
        ]
        payload = dict(
            status="ready",
            checked_at=known.isoformat(),
            fact_count=len(ids),
            fact_ids=ids,
            scope="OKX_SPOT_USDT_SWAP",
            source_response_sha256=hashes,
            archive_document_hashes=documents,
        )
        if override:
            payload.update(override)
        identity = await repository.append_source_attempt(
            f"coinglass:{asset}:flow", payload, at=known + timedelta(seconds=1)
        )
    return identity, payload


async def independent_capture(
    publisher, *, kind="spot", bad_request=None, failed=False, asset="BTC", delay=0
):
    _, source, request, _, body = request_source(kind)
    known = source.published_at + timedelta(seconds=delay)
    if bad_request:
        request["parameters"].update(bad_request)
    raw = json.dumps(request).encode()
    body_hash = publisher.documents.put(body)
    request_hash = publisher.documents.put(raw)
    payload = dict(
        status="source_unavailable" if failed else "ready",
        checked_at=known.isoformat(),
        error_code="coinglass_api_key_missing" if failed else None,
        participation_version="reported-okx-participation-v1",
        participation_asset=asset,
        participation_kind=kind,
        participation_body_sha256=body_hash,
        participation_request_sha256=request_hash,
        archive_document_hashes=[body_hash, request_hash],
    )
    async with publisher.database.writer_session() as session:
        identity = await ResearchRepository(session).append_source_attempt(
            f"coinglass:{asset}:participation:{kind}", payload, at=known + timedelta(seconds=1)
        )
    return identity, known + timedelta(seconds=2)


async def test_legacy_raw_recovers_first_taker_and_oi_without_previous_joint_oi(publisher):
    four, cutoff, bodies = await published_price(publisher)
    identity, payload = await legacy_capture(
        publisher, bodies, known=four.published_at + timedelta(seconds=2)
    )
    assert payload["fact_count"] == 7
    before = await counts(publisher)
    service = ResearchParticipationService(publisher, clock=lambda: cutoff)
    result = await service.read(
        asset="BTC", product="SPOT", as_of=cutoff, four_hour_snapshot_id=four.snapshot_id
    )
    assert len(result.four_hour.points) == 8
    assert result.spot_cvd.actual_buckets == 8 and result.swap_cvd.actual_buckets == 8
    assert result.quantity_oi.actual_buckets == 8
    assert (
        result.quantity_oi.points[0].quantity == 100 and result.quantity_oi.points[0].change is None
    )
    assert result.spot_cvd.points[-1].value == 36
    assert result.spot_cvd.source.attempt_id == identity
    assert result.spot_cvd.source.scope_basis == "published_source_claim_not_archived_request"
    assert result.spot_cvd.source.close_clock_basis == "joint_fact_witness"
    assert result.spot_cvd.source.response_received_at is None
    assert await counts(publisher) == before


async def test_independent_verified_spot_survives_absent_swap_and_failed_oi(publisher):
    four, _, _ = await published_price(publisher)
    identity, cutoff = await independent_capture(publisher)
    _, cutoff = await independent_capture(publisher, kind="oi", failed=True)
    service = ResearchParticipationService(publisher, clock=lambda: cutoff)
    result = await service.read(
        asset="BTC", product="SPOT", as_of=cutoff, four_hour_snapshot_id=four.snapshot_id
    )
    assert result.spot_cvd.actual_buckets == 8 and result.spot_cvd.source.attempt_id == identity
    assert result.spot_cvd.source.scope_basis == "archived_request_verified"
    assert (
        result.swap_cvd.status == "coverage_missing"
        and result.swap_cvd.source.availability == "not_observed"
    )
    assert result.quantity_oi.status == "coverage_missing"
    assert result.quantity_oi.source.availability == "source_unavailable"
    assert result.quantity_oi.source.error_code == "coinglass_api_key_missing"


async def test_one_unreadable_source_index_is_not_unobserved_or_a_global_failure(
    publisher, monkeypatch
):
    four, cutoff, bodies = await published_price(publisher)
    await legacy_capture(publisher, bodies, known=four.published_at + timedelta(seconds=2))
    before = await counts(publisher)
    original = ParticipationRepository.candidates

    async def fail_spot(self, **kwargs):
        if kwargs["kind"] == "spot":
            raise OperationalError("SELECT source attempts", {}, RuntimeError("fixture read error"))
        return await original(self, **kwargs)

    monkeypatch.setattr(ParticipationRepository, "candidates", fail_spot)
    result = await ResearchParticipationService(publisher, clock=lambda: cutoff).read(
        asset="BTC", product="SPOT", as_of=cutoff, four_hour_snapshot_id=four.snapshot_id
    )
    assert len(result.four_hour.points) == 8
    assert result.spot_cvd.status == "coverage_missing"
    assert result.spot_cvd.source.availability == "source_unavailable"
    assert result.spot_cvd.source.error_code == "participation_publication_unreadable"
    assert result.spot_cvd.source.latest_attempt_id is None
    assert result.swap_cvd.status == result.quantity_oi.status == "ready"
    assert await counts(publisher) == before


async def test_unreadable_new_spot_falls_back_without_erasing_good_swap_or_oi(publisher):
    four, cutoff, bodies = await published_price(publisher)
    old, _ = await legacy_capture(publisher, bodies, known=four.published_at + timedelta(seconds=1))
    body = json.loads(bodies["spot"])
    body["data"][0]["taker_buy_volume_usd"] = "-1"
    bad = publisher.documents.put(json.dumps(body).encode())
    hashes = {k: hashlib.sha256(v).hexdigest() for k, v in bodies.items()}
    hashes["spot"] = bad
    new, _ = await legacy_capture(
        publisher,
        bodies,
        known=four.published_at + timedelta(seconds=3),
        override=dict(source_response_sha256=hashes, archive_document_hashes=[*hashes.values()]),
    )
    result = await ResearchParticipationService(publisher, clock=lambda: cutoff).read(
        asset="BTC", product="SPOT", as_of=cutoff, four_hour_snapshot_id=four.snapshot_id
    )
    assert result.spot_cvd.source.attempt_id == old and result.spot_cvd.source.read_fallback
    assert result.spot_cvd.source.availability == "stale" and result.spot_cvd.points[-1].value == 36
    assert (
        result.swap_cvd.source.attempt_id == new and result.swap_cvd.source.availability == "ready"
    )
    assert result.quantity_oi.source.attempt_id == new and result.quantity_oi.status == "ready"


async def test_scope_upgrade_requires_real_bound_request_and_declares_legacy_fallback(publisher):
    four, cutoff, bodies = await published_price(publisher)
    old, _ = await legacy_capture(publisher, bodies, known=four.published_at + timedelta(seconds=1))
    bad, cutoff = await independent_capture(publisher, bad_request={"symbol": "ETH-USDT"})
    result = await ResearchParticipationService(publisher, clock=lambda: cutoff).read(
        asset="BTC", product="SPOT", as_of=cutoff, four_hour_snapshot_id=four.snapshot_id
    )
    assert result.spot_cvd.source.attempt_id == old
    assert result.spot_cvd.source.latest_attempt_id == bad and result.spot_cvd.source.read_fallback
    assert result.spot_cvd.source.scope_basis == "published_source_claim_not_archived_request"
    assert result.spot_cvd.source.error_code == "participation_source_unreadable"


async def test_as_of_cannot_see_late_raw_capture_or_use_late_source_in_old_price_read(publisher):
    four, cutoff, bodies = await published_price(publisher)
    old = four.published_at + timedelta(seconds=1)
    identity, _ = await legacy_capture(publisher, bodies, known=cutoff + timedelta(seconds=1))
    service = ResearchParticipationService(publisher, clock=lambda: cutoff + timedelta(minutes=1))
    before = await service.read(
        asset="BTC", product="SPOT", as_of=old, four_hour_snapshot_id=four.snapshot_id
    )
    assert before.spot_cvd.source.availability == "not_observed" and not before.spot_cvd.points
    with pytest.raises(ResearchParticipationError, match="attempt_not_known") as failure:
        await service.read(
            asset="BTC",
            product="SPOT",
            as_of=old,
            four_hour_snapshot_id=four.snapshot_id,
            spot_attempt_id=identity,
        )
    assert failure.value.status == 404


async def test_partial_source_capture_boundary_is_not_promoted_by_later_commit(publisher):
    four, cutoff, bodies = await published_price(publisher)
    close = four.published_at - timedelta(seconds=1)
    await legacy_capture(
        publisher,
        bodies,
        known=close + timedelta(seconds=2),
        received={"spot": close - timedelta(microseconds=1)},
    )
    result = await ResearchParticipationService(publisher, clock=lambda: cutoff).read(
        asset="BTC", product="SPOT", as_of=cutoff, four_hour_snapshot_id=four.snapshot_id
    )
    assert result.spot_cvd.source.closed_cutoff_ms == four.analysis.event_time_ms - 14_400_000
    assert result.spot_cvd.actual_buckets == 7
    assert result.spot_cvd.points[-1].close_ms < four.analysis.event_time_ms


async def test_explicit_source_pin_is_not_replaced_by_later_head(publisher):
    four, cutoff, bodies = await published_price(publisher)
    old, _ = await legacy_capture(publisher, bodies, known=four.published_at + timedelta(seconds=1))
    new, cutoff = await independent_capture(publisher)
    service = ResearchParticipationService(publisher, clock=lambda: cutoff)
    pinned = await service.read(
        asset="BTC",
        product="SPOT",
        as_of=cutoff,
        four_hour_snapshot_id=four.snapshot_id,
        spot_attempt_id=old,
    )
    latest = await service.read(
        asset="BTC", product="SPOT", as_of=cutoff, four_hour_snapshot_id=four.snapshot_id
    )
    assert pinned.spot_cvd.source.attempt_id == old and latest.spot_cvd.source.attempt_id == new


async def test_daily_failure_keeps_four_hour_and_cross_scope_is_rejected(publisher):
    four, cutoff, _ = await published_price(publisher)
    # An explicitly unknown daily root must not erase valid 4H diagnostics.
    service = ResearchParticipationService(publisher, clock=lambda: cutoff)
    result = await service.read(
        asset="BTC",
        product="SPOT",
        as_of=cutoff,
        four_hour_snapshot_id=four.snapshot_id,
        day_snapshot_id="research-price:" + "f" * 64,
    )
    assert result.four_hour.status == "ready" and result.daily_status == "not_known"
    assert result.daily is None
    with pytest.raises(ResearchParticipationError, match="price_scope_mismatch"):
        await service.read(
            asset="ETH", product="SPOT", as_of=cutoff, four_hour_snapshot_id=four.snapshot_id
        )


async def test_native_daily_clocks_and_unreadable_daily_are_independent(publisher):
    four, cutoff, _ = await published_price(publisher)
    snap, history = projection([100], timeframe="1d")
    day, _ = await publish(
        publisher,
        snap.published_at - timedelta(seconds=1),
        timeframe="1d",
        bars=history.candles,
        seen=snap.published_at,
    )
    service = ResearchParticipationService(publisher, clock=lambda: cutoff)
    args = dict(
        asset="BTC",
        product="SPOT",
        as_of=cutoff,
        four_hour_snapshot_id=four.snapshot_id,
        day_snapshot_id=day.snapshot_id,
    )
    result = await service.read(**args)
    assert result.daily_status == "projected" and result.daily.series.timeframe == "1d"
    assert result.daily.origin_close_ms == day.analysis.event_time_ms
    publisher.documents._path(day.history_document).write_bytes(b"fixture-corrupt-gzip")
    failed = await service.read(**args)
    assert failed.daily_status == "unreadable" and failed.daily is None
    assert failed.four_hour == result.four_hour


async def test_daily_after_primary_close_and_foreign_daily_are_not_relabelled(publisher):
    four, _, _ = await published_price(publisher)
    snap, history = projection([100, 101], timeframe="1d")
    day, _ = await publish(
        publisher,
        snap.published_at - timedelta(seconds=1),
        timeframe="1d",
        bars=history.candles,
        seen=snap.published_at,
    )
    cutoff = day.published_at + timedelta(seconds=1)
    service = ResearchParticipationService(publisher, clock=lambda: cutoff)
    args = dict(
        asset="BTC",
        product="SPOT",
        as_of=cutoff,
        four_hour_snapshot_id=four.snapshot_id,
        day_snapshot_id=day.snapshot_id,
    )
    result = await service.read(**args)
    assert result.daily is None and result.daily_status == "after_four_hour_close"
    foreign, history = projection([100], timeframe="1d", asset="ETH")
    other, _ = await publish(
        publisher,
        foreign.published_at - timedelta(seconds=1),
        timeframe="1d",
        asset="ETH",
        bars=history.candles,
        seen=foreign.published_at,
    )
    with pytest.raises(ResearchParticipationError, match="price_scope_mismatch"):
        await service.read(**{**args, "day_snapshot_id": other.snapshot_id})


async def test_latest_failure_keeps_verified_source_and_explicit_failure_keeps_error(publisher):
    four, _, _ = await published_price(publisher)
    old, _ = await independent_capture(publisher)
    failure, cutoff = await independent_capture(publisher, failed=True, delay=1)
    service = ResearchParticipationService(publisher, clock=lambda: cutoff)
    args = dict(asset="BTC", product="SPOT", as_of=cutoff, four_hour_snapshot_id=four.snapshot_id)
    result = await service.read(**args)
    assert (
        result.spot_cvd.source.attempt_id == old and result.spot_cvd.source.availability == "stale"
    )
    assert result.spot_cvd.source.latest_error_code == "coinglass_api_key_missing"
    assert result.spot_cvd.points[-1].value == 36
    explicit = await service.read(**args, spot_attempt_id=failure)
    assert explicit.spot_cvd.source.availability == "source_unavailable"
    assert explicit.spot_cvd.source.error_code == "coinglass_api_key_missing"


async def test_rest_openapi_role_and_read_only_publication_contract(api, monkeypatch):
    client, workbench, app = api
    four, cutoff, bodies = await published_price(workbench.publications)
    await legacy_capture(
        workbench.publications, bodies, known=four.published_at + timedelta(seconds=1)
    )
    before = await counts(workbench.publications)

    async def forbidden(*args, **kwargs):
        raise AssertionError("participation GET must not request sources or refresh")

    monkeypatch.setattr(workbench.publications, "refresh", forbidden)
    monkeypatch.setattr(CoinGlassResearchClient, "_get", forbidden)
    params = dict(product="SPOT", as_of=cutoff.isoformat(), four_hour_snapshot_id=four.snapshot_id)
    response = await client.get("/api/v1/research/participation/BTC", params=params)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["spot_cvd"]["actual_buckets"] == 8
    assert payload["spot_cvd"]["points"][-1]["value"] == "36"
    assert payload["quantity_oi"]["points"][0]["change"] is None
    assert await counts(workbench.publications) == before and not workbench.jobs._tasks
    operation = app.openapi()["paths"]["/api/v1/research/participation/{asset}"]["get"]
    assert "No external requests" in operation["description"]
    assert operation["responses"]["200"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "ResearchParticipationContext"
    )
    for patch in ({"limit": 481}, {"as_of": "2026-01-01T00:00:00"}, {"spot_attempt_id": "invalid"}):
        bad = await client.get("/api/v1/research/participation/BTC", params={**params, **patch})
        assert bad.status_code == 422, bad.text
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="u", tenant_id="local", username="u", roles=[], is_active=True
    )
    assert (
        await client.get("/api/v1/research/participation/BTC", params=params)
    ).status_code == 403
