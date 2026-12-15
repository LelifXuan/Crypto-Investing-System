"""Plans freeze evidence, reject forward knowledge and never create executions."""

import asyncio
import hashlib
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from test_research_evidence import fact
from test_research_publication import publisher as publisher

from app.db.models.eventing import EventOutbox, EventStore
from app.repositories.research_repository import ResearchRepository
from app.schemas.research import ResearchCandle, ResearchHistory, ResearchSeries
from app.schemas.research_plan import ResearchPlanWrite, ResearchReplayRequest
from app.schemas.research_price import ResearchPriceSnapshot
from app.services.research_plan_replay import replay_plan
from app.services.research_plans import ResearchPlanError, ResearchPlanService
from app.services.research_price import FORMULA_VERSION, analyze_history
from app.services.research_publication import PRICE_EVENT

BASE = datetime(2026, 10, 1, tzinfo=timezone.utc)


def bar(at, *, close="100", high="120", low="95"):
    return ResearchCandle(
        ts_open=int(at.timestamp() * 1000),
        open="100",
        high=high,
        low=low,
        close=close,
        volume="2",
        quote_volume="200",
        closed=True,
    )


async def publish(
    publisher, *, timeframe="4h", asset="BTC", at=BASE, bars=None, formula=FORMULA_VERSION
):
    series = ResearchSeries(asset=asset, product="SPOT", timeframe=timeframe)
    rows = bars or [
        bar(at - timedelta(milliseconds=series.duration_ms * (200 - i))) for i in range(200)
    ]
    source = ResearchHistory(
        series=series,
        candles=rows,
        received_at=at,
        source_url="https://www.okx.com/api/v5/market/history-candles",
    )
    content = source.model_dump_json().encode()
    document = publisher.documents.put(content)
    sid = "research-price:" + hashlib.sha256(content).hexdigest()
    snap = ResearchPriceSnapshot(
        snapshot_id=sid,
        published_at=at,
        history_document=document,
        analysis=analyze_history(source, now=at, formula_version=formula),
    )
    async with publisher.database.writer_session() as session:
        session.add(
            EventStore(
                event_id=sid,
                event_type=PRICE_EVENT,
                schema_version=1,
                source="okx",
                partition_key=f"research-price:{series.key}",
                ts_event=at,
                ts_ingest=at,
                payload=snap.model_dump(mode="json"),
            )
        )
    return snap, source


def write_request(ids, **changes):
    body = {
        "request_id": str(uuid4()),
        "reason": "Initial research hypothesis",
        "terms": {
            "asset": "BTC",
            "product": "SPOT",
            "hypothesis": "trend_follow",
            "direction": "long",
            "thesis": "Review a closed-bar threshold",
            "execution_context": "Manual spot idea; no order has been submitted",
            "trigger": {"kind": "touch_above", "price": "110"},
            "invalidation": {"kind": "touch_below", "price": "90"},
            "initial_capital": "100.123456789012345678",
            "additional_capital_limit": "0",
            "loss_limit": "10",
            "budget_currency": "USDT",
            "expires_at": (BASE + timedelta(days=90)).isoformat(),
        },
        "evidence": {"price_snapshot_ids": ids},
    }
    body.update(changes)
    return ResearchPlanWrite.model_validate(body)


@pytest.fixture
async def plans(publisher):
    day, _ = await publish(publisher, timeframe="1d")
    four, _ = await publish(publisher)
    service = ResearchPlanService(publisher, clock=lambda: BASE + timedelta(minutes=15))
    return service, write_request([day.snapshot_id, four.snapshot_id])


async def test_idempotent_append_only_revision_freezes_inputs_and_emits_no_outbox(plans):
    service, request = plans
    first = await service.write(request, tenant_id="local", actor_id="author")
    again = await service.write(request, tenant_id="local", actor_id="author")
    assert first == again
    assert first.request.terms.initial_capital == Decimal("100.123456789012345678")
    assert "100.123456789012345678" in first.model_dump_json()
    assert "not_frozen_family:onchain" in first.frozen.warnings
    changed = request.model_copy(
        update={
            "request_id": uuid4(),
            "expected_revision_id": first.revision_id,
            "reason": "Recorded a new thesis",
        }
    )
    second = await service.write(
        changed, tenant_id="local", actor_id="author", plan_id=first.plan_id
    )
    assert second.revision_number == 2 and second.previous_revision_id == first.revision_id
    assert await service.get(first.revision_id, "local") == first
    assert await service.history(first.plan_id, "local") == (second, first)
    async with service.database.session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(EventOutbox)) == 0
        rows = (
            await session.scalars(
                select(EventStore).where(EventStore.source.like("research-plans:%"))
            )
        ).all()
        assert len(rows) == 2 and all(row.schema_version == 1 for row in rows)


async def test_retry_conflict_and_optimistic_concurrent_revision(plans):
    service, request = plans
    first = await service.write(request, tenant_id="local", actor_id="author")
    with pytest.raises(ResearchPlanError, match="idempotency_conflict"):
        await service.write(
            request.model_copy(update={"reason": "different"}), tenant_id="local", actor_id="author"
        )
    updates = [
        request.model_copy(
            update={"request_id": uuid4(), "expected_revision_id": first.revision_id}
        )
        for _ in range(2)
    ]
    results = await asyncio.gather(
        *(
            service.write(r, tenant_id="local", actor_id="author", plan_id=first.plan_id)
            for r in updates
        ),
        return_exceptions=True,
    )
    assert sum(not isinstance(r, Exception) for r in results) == 1
    assert any(
        isinstance(r, ResearchPlanError) and str(r) == "research_plan_revision_conflict"
        for r in results
    )
    assert not service.database._write_lock.locked()


async def test_tenant_boundaries_and_tied_time_pagination(plans):
    service, request = plans
    created = [
        await service.write(
            request.model_copy(update={"request_id": uuid4()}), tenant_id="local", actor_id="author"
        )
        for _ in range(3)
    ]
    first = await service.list(tenant_id="local", asset="BTC", product="SPOT", limit=2)
    rest = await service.list(
        tenant_id="local", asset="BTC", product="SPOT", limit=2, cursor=first.next_cursor
    )
    assert {r.plan_id for r in (*first.items, *rest.items)} == {r.plan_id for r in created}
    assert not rest.next_cursor
    assert not (await service.list(tenant_id="foreign", asset="BTC", product="SPOT")).items
    with pytest.raises(ResearchPlanError, match="not_found"):
        await service.get(created[0].revision_id, "foreign")
    with pytest.raises(ResearchPlanError, match="not_found"):
        await service.write(
            request, tenant_id="foreign", actor_id="author", plan_id=created[0].plan_id
        )


async def test_freeze_rejects_cross_asset_unknown_future_and_duplicate_timeframe(plans):
    service, request = plans
    other, _ = await publish(service.publications, asset="ETH")
    future, _ = await publish(service.publications, at=BASE + timedelta(hours=4))
    for sid, error in (
        (other.snapshot_id, "market_mismatch"),
        (future.snapshot_id, "not_yet_known"),
        ("missing", "not_found"),
    ):
        altered = request.model_dump(mode="json")
        altered["evidence"]["price_snapshot_ids"][1] = sid
        with pytest.raises(ResearchPlanError, match=error):
            await service.write(
                ResearchPlanWrite.model_validate(altered), tenant_id="local", actor_id="author"
            )
    async with service.database.writer_session() as session:
        record = await ResearchRepository(session).append_fact(
            fact(asset="ETH", event_time=BASE, available_at=BASE), recorded_at=BASE
        )
    altered = request.model_dump(mode="json")
    altered["evidence"]["fact_ids"] = [record.fact_id]
    with pytest.raises(ResearchPlanError, match="fact_asset_mismatch"):
        await service.write(
            ResearchPlanWrite.model_validate(altered), tenant_id="local", actor_id="author"
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("initial_capital", 1.1),
        ("loss_limit", "NaN"),
        ("additional_capital_limit", "-1"),
        ("loss_limit", "1000"),
        ("thesis", " "),
    ],
)
def test_plan_rejects_inexact_unbounded_or_empty_terms(field, value):
    body = write_request(["one", "two"]).model_dump(mode="json")
    body["terms"][field] = value
    with pytest.raises(ValidationError):
        ResearchPlanWrite.model_validate(body)


async def evaluation(service, request, *, ambiguous=False, gap=False):
    revision = await service.write(request, tenant_id="local", actor_id="author")
    rows = [
        bar(BASE + timedelta(hours=h), close="100", high="105", low="95") for h in (0, 4, 8, 12, 16)
    ]
    rows[1] = bar(
        BASE + timedelta(hours=4), close="110", high="115", low="85" if ambiguous else "95"
    )
    rows[2] = bar(BASE + timedelta(hours=8), close="95", high="105", low="85")
    if gap:
        rows.pop(2)
    snap, source = await publish(service.publications, at=BASE + timedelta(hours=20), bars=rows)
    service.clock = lambda: BASE + timedelta(days=1)
    return revision, snap, source


async def test_replay_conditions_are_descriptive_and_exclude_initial_partial_bar(plans):
    service, request = plans
    revision, snap, source = await evaluation(service, request)
    replay = await service.replay(
        revision.revision_id,
        ResearchReplayRequest(price_snapshot_id=snap.snapshot_id),
        tenant_id="local",
    )
    # A later data gap cannot undo a terminal condition already observed.
    assert replay.state == "invalidation_after_trigger" and replay.data_status == "history_gap"
    assert "data_gap_after_observed_terminal_condition" in replay.notes
    replay = replay_plan(revision, snap.snapshot_id, source, BASE + timedelta(hours=20))
    assert replay.state == "invalidation_after_trigger" and replay.expected_bars == 4
    assert [e.kind for e in replay.events] == ["trigger", "invalidation"]
    assert "initial_partial_bar_excluded" in replay.notes
    assert replay.execution_evaluation == "not_evaluated_no_fills_or_fee_model"
    assert all(not event.execution_time_known for event in replay.events)


async def test_same_bar_touch_ambiguity_and_history_gap_are_not_wins_or_stops(plans):
    service, request = plans
    revision, snap, source = await evaluation(service, request, ambiguous=True)
    result = replay_plan(revision, snap.snapshot_id, source, BASE + timedelta(hours=20))
    assert result.state == "ambiguous"
    gapped = source.model_copy(update={"candles": source.candles[:2] + source.candles[3:]})
    result = replay_plan(revision, snap.snapshot_id, gapped, BASE + timedelta(hours=20))
    assert result.state == "ambiguous" and result.data_status == "history_gap"
    missing_first = source.model_copy(update={"candles": source.candles[2:]})
    result = replay_plan(revision, snap.snapshot_id, missing_first, BASE + timedelta(hours=20))
    assert result.state == "insufficient_data"


async def test_successor_limits_old_version_replay_to_its_actual_lifetime(plans):
    service, request = plans
    first = await service.write(request, tenant_id="local", actor_id="author")
    service.clock = lambda: BASE + timedelta(hours=4)
    second = await service.write(
        request.model_copy(
            update={"request_id": uuid4(), "expected_revision_id": first.revision_id}
        ),
        tenant_id="local",
        actor_id="author",
        plan_id=first.plan_id,
    )
    snap, _ = await publish(
        service.publications,
        at=BASE + timedelta(hours=20),
        bars=[bar(BASE + timedelta(hours=h)) for h in (0, 4, 8, 12, 16)],
    )
    service.clock = lambda: BASE + timedelta(hours=20)
    replay = await service.replay(
        first.revision_id,
        ResearchReplayRequest(price_snapshot_id=snap.snapshot_id),
        tenant_id="local",
    )
    assert replay.state == "version_ended" and replay.evaluated_bars == 0
    assert replay.superseded_at == second.recorded_at
    assert replay.condition_cutoff == second.recorded_at


async def test_replay_rejects_snapshot_unknown_at_cutoff_wrong_market_and_lost_archive(
    plans, monkeypatch
):
    service, request = plans
    revision, snap, _ = await evaluation(service, request)
    with pytest.raises(ResearchPlanError, match="not_known_at_as_of"):
        await service.replay(
            revision.revision_id,
            ResearchReplayRequest(
                price_snapshot_id=snap.snapshot_id, as_of=BASE + timedelta(hours=16)
            ),
            tenant_id="local",
        )
    day, _ = await publish(service.publications, timeframe="1d", at=BASE + timedelta(days=1))
    with pytest.raises(ResearchPlanError, match="market_mismatch"):
        await service.replay(
            revision.revision_id,
            ResearchReplayRequest(price_snapshot_id=day.snapshot_id),
            tenant_id="local",
        )

    def unavailable(_):
        raise OSError("lost")

    monkeypatch.setattr(service.publications.documents, "get", unavailable)
    with pytest.raises(ResearchPlanError, match="archive_unavailable") as exc:
        await service.replay(
            revision.revision_id,
            ResearchReplayRequest(price_snapshot_id=snap.snapshot_id),
            tenant_id="local",
        )
    assert exc.value.status == 503


async def test_microsecond_creation_expiry_precedence_and_same_close_rejection(plans):
    service, request = plans
    service.clock = lambda: BASE + timedelta(microseconds=1)
    revision = await service.write(request, tenant_id="local", actor_id="author")
    _, source = await publish(
        service.publications,
        at=BASE + timedelta(hours=8),
        bars=[bar(BASE), bar(BASE + timedelta(hours=4))],
    )
    result = replay_plan(revision, "fixture", source, BASE + timedelta(hours=8))
    assert result.expected_bars == 1 and "initial_partial_bar_excluded" in result.notes
    body = request.model_dump(mode="json")
    body["terms"]["trigger"] = {"kind": "close_below", "price": "110"}
    body["terms"]["invalidation"] = {"kind": "close_below", "price": "90"}
    body["terms"]["expires_at"] = (BASE + timedelta(hours=8)).isoformat()
    body["request_id"] = str(uuid4())
    other = await service.write(
        ResearchPlanWrite.model_validate(body), tenant_id="local", actor_id="author"
    )
    closed = source.model_copy(
        update={"candles": (bar(BASE + timedelta(hours=4), close="85", low="80"),)}
    )
    assert (
        replay_plan(other, "fixture", closed, BASE + timedelta(hours=8)).state
        == "invalidation_before_trigger"
    )
    neutral = source.model_copy(update={"candles": (bar(BASE + timedelta(hours=4), close="115"),)})
    expired = replay_plan(
        other, "fixture", neutral, BASE + timedelta(hours=16), BASE + timedelta(hours=12)
    )
    assert expired.state == "expiry_observed" and expired.condition_cutoff == BASE + timedelta(
        hours=8
    )


async def test_manual_close_reuses_frozen_evidence_during_source_outage(plans, monkeypatch):
    service, request = plans
    first = await service.write(request, tenant_id="local", actor_id="author")
    service.clock = lambda: BASE + timedelta(days=100)

    async def forbidden(*args):
        raise AssertionError("manual closure depends on current market data")

    monkeypatch.setattr(service, "_freeze", forbidden)
    closing = request.model_copy(
        update={
            "request_id": uuid4(),
            "expected_revision_id": first.revision_id,
            "status": "closed",
            "reason": "Expired hypothesis",
        }
    )
    closed = await service.write(
        closing, tenant_id="local", actor_id="author", plan_id=first.plan_id
    )
    assert closed.request.status == "closed"
    assert closed.request.terms == first.request.terms
    assert closed.frozen.prices == first.frozen.prices
    assert closed.frozen.captured_at == first.recorded_at
    assert "closure_reuses_frozen_evidence" in closed.frozen.warnings
    assert (
        await service.write(closing, tenant_id="local", actor_id="author", plan_id=first.plan_id)
        == closed
    )
    assert await service.get(first.revision_id, "local") == first


async def test_frozen_source_status_obeys_knowledge_clock_and_is_immutable(plans):
    service, request = plans
    async with service.database.writer_session() as session:
        repo = ResearchRepository(session)
        await repo.append_source_attempt(
            "coinglass:BTC:oi",
            {
                "status": "source_unavailable",
                "checked_at": BASE.isoformat(),
                "error_code": "coinglass_endpoint_not_entitled",
            },
            at=BASE,
        )
        await repo.append_source_attempt(
            "coinglass:BTC:funding",
            {
                "status": "ready",
                "checked_at": (BASE + timedelta(hours=1)).isoformat(),
                "error_code": None,
            },
            at=BASE + timedelta(hours=1),
        )
    first = await service.write(request, tenant_id="local", actor_id="author")
    sources = {s.source_key: s for s in first.frozen.sources}
    assert sources["coinglass:BTC:oi"].status == "source_unavailable"
    assert sources["coinglass:BTC:oi"].attempt_id
    assert sources["coinglass:BTC:funding"].status == "not_observed"
    async with service.database.writer_session() as session:
        await ResearchRepository(session).append_source_attempt(
            "coinglass:BTC:oi",
            {
                "status": "ready",
                "checked_at": (BASE + timedelta(hours=2)).isoformat(),
                "error_code": None,
            },
            at=BASE + timedelta(hours=2),
        )
    assert await service.get(first.revision_id, "local") == first


async def test_close_cannot_rewrite_original_terms(plans):
    service, request = plans
    first = await service.write(request, tenant_id="local", actor_id="author")
    altered = request.model_dump(mode="json")
    altered.update(request_id=str(uuid4()), expected_revision_id=first.revision_id, status="closed")
    altered["terms"]["loss_limit"] = "5"
    with pytest.raises(ResearchPlanError, match="close_must_keep_terms"):
        await service.write(
            ResearchPlanWrite.model_validate(altered),
            tenant_id="local",
            actor_id="author",
            plan_id=first.plan_id,
        )
    assert len(await service.history(first.plan_id, "local")) == 1


async def test_invalid_source_check_does_not_block_plan_or_invent_read_success(plans):
    service, request = plans
    async with service.database.writer_session() as session:
        await ResearchRepository(session).append_source_attempt(
            "coinglass:BTC:oi",
            {"status": "ready", "checked_at": (BASE + timedelta(days=1)).isoformat()},
            at=BASE,
        )
    first = await service.write(request, tenant_id="local", actor_id="author")
    source = next(s for s in first.frozen.sources if s.source_key == "coinglass:BTC:oi")
    assert source.status == "not_observed" and source.checked_at is None
    assert source.error_code == "research_source_attempt_metadata_invalid"
    assert "invalid_source_status:coinglass:BTC:oi" in first.frozen.warnings


async def test_close_cannot_change_original_evidence(plans):
    service, request = plans
    first = await service.write(request, tenant_id="local", actor_id="author")
    # Even the same two publications in reversed order is a different request.
    altered = request.model_dump(mode="json")
    altered.update(request_id=str(uuid4()), expected_revision_id=first.revision_id, status="closed")
    altered["evidence"]["price_snapshot_ids"].reverse()
    with pytest.raises(ResearchPlanError, match="close_must_keep_evidence"):
        await service.write(
            ResearchPlanWrite.model_validate(altered),
            tenant_id="local",
            actor_id="author",
            plan_id=first.plan_id,
        )
    assert len(await service.history(first.plan_id, "local")) == 1
