import asyncio
import hashlib
import json
from datetime import timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from test_research_plans import BASE, publish, write_request
from test_research_publication import publisher as publisher
from test_research_technical import swing_bars

from app.db.models.eventing import EventOutbox, EventStore
from app.repositories.research_plans import PLAN_EVENT
from app.schemas.research_plan import ResearchPlanWrite
from app.services.research_chart import build_research_chart
from app.services.research_plans import ResearchPlanError, ResearchPlanService


@pytest.fixture
async def referenced(publisher):
    day, _ = await publish(publisher, timeframe="1d")
    four, source = await publish(publisher, bars=swing_bars())
    f = build_research_chart(four, source, 20).technical.fibonacci
    request = write_request([day.snapshot_id, four.snapshot_id]).model_dump(mode="json")
    refs = []
    for target, ratio in [("trigger", "0.5"), ("invalidation", "0.786")]:
        level = next(v for v in f.levels if v.kind == "retracement" and str(v.ratio) == ratio)
        refs.append(
            dict(
                target=target,
                snapshot_id=four.snapshot_id,
                selection="automatic",
                anchor_keys=[a.key for a in f.anchors],
                kind="retracement",
                ratio=ratio,
            )
        )
        request["terms"][target]["price"] = str(level.price)
    request["evidence"]["level_references"] = refs
    service = ResearchPlanService(publisher, clock=lambda: BASE + timedelta(minutes=15))
    return service, request, source, four


async def test_reference_price_and_anchors_are_recomputed_outside_writer_and_frozen(
    referenced, monkeypatch
):
    service, body, _, four = referenced
    history = service.publications.history
    calls = []

    async def observed(snapshot):
        assert service.database._writer_owner is not asyncio.current_task()
        calls.append(snapshot.snapshot_id)
        return await history(snapshot)

    monkeypatch.setattr(service.publications, "history", observed)
    record = await service.write(
        ResearchPlanWrite.model_validate(body), tenant_id="local", actor_id="a"
    )
    assert calls == [four.snapshot_id, four.snapshot_id]
    assert len(record.frozen.level_references) == 2
    for item in record.frozen.level_references:
        assert item.price == getattr(record.request.terms, item.reference.target).price
        assert item.input_hash == four.analysis.input_hash
        assert item.verified_at == record.recorded_at
        assert len(item.anchors) == 3 and item.source_timeframe == "4h"
    assert record.execution_authority == "none"
    async with service.database.session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(EventOutbox)) == 0


async def test_retry_and_closing_keep_original_reference_without_requiring_archive(
    referenced, monkeypatch
):
    service, body, _, _ = referenced
    request = ResearchPlanWrite.model_validate(body)
    first = await service.write(request, tenant_id="local", actor_id="a")

    async def missing(_):
        raise AssertionError("retry/closure must not reload reference inputs")

    monkeypatch.setattr(service.publications, "history", missing)
    assert await service.write(request, tenant_id="local", actor_id="a") == first
    body.update(
        request_id=str(uuid4()),
        expected_revision_id=first.revision_id,
        status="closed",
        reason="End research",
    )
    closed = await service.write(
        ResearchPlanWrite.model_validate(body),
        tenant_id="local",
        actor_id="a",
        plan_id=first.plan_id,
    )
    assert closed.frozen.level_references == first.frozen.level_references
    assert closed.frozen.captured_at == first.frozen.captured_at
    assert closed.request.terms == first.request.terms


@pytest.mark.parametrize(
    "fault,error",
    [
        ("price", "price_mismatch"),
        ("ratio", "ratio_invalid"),
        ("anchors", "anchors_mismatch"),
        ("scope", "outside_evidence"),
    ],
)
async def test_forged_reference_is_rejected_without_appending_plan(referenced, fault, error):
    service, body, _, _ = referenced
    ref = body["evidence"]["level_references"][0]
    if fault == "price":
        body["terms"]["trigger"]["price"] = "116"
    elif fault == "ratio":
        ref["ratio"] = "0.619"
    elif fault == "anchors":
        ref["anchor_keys"][0] = "support:1"
    else:
        ref["snapshot_id"] = "research-price:" + "f" * 64
    with pytest.raises(ResearchPlanError, match=error):
        await service.write(ResearchPlanWrite.model_validate(body), tenant_id="local", actor_id="a")
    async with service.database.session_factory() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(EventStore)
                .where(EventStore.event_type == PLAN_EVENT)
            )
            == 0
        )


async def test_corrupt_reference_archive_is_explicit_503(referenced, monkeypatch):
    service, body, _, _ = referenced

    def missing(_):
        raise ValueError("hash mismatch")

    monkeypatch.setattr(service.publications.documents, "get", missing)
    with pytest.raises(ResearchPlanError, match="archive_unreadable") as error:
        await service.write(ResearchPlanWrite.model_validate(body), tenant_id="local", actor_id="a")
    assert error.value.status == 503


async def test_reference_snapshot_identity_cannot_be_substituted(referenced, monkeypatch):
    service, body, _, snapshot = referenced

    async def alias(*args, **kwargs):
        return snapshot.model_copy(update={"snapshot_id": "research-price:" + "e" * 64})

    monkeypatch.setattr(service.publications, "snapshot", alias)
    with pytest.raises(ResearchPlanError, match="identity_invalid") as error:
        await service.write(ResearchPlanWrite.model_validate(body), tenant_id="local", actor_id="a")
    assert error.value.status == 503


async def test_daily_chart_reference_remains_daily_but_conditions_keep_4h_rules(referenced):
    service, body, _, _ = referenced
    rows = swing_bars()
    rows = [
        row.model_copy(
            update={"ts_open": int((BASE - timedelta(days=len(rows) - i)).timestamp() * 1000)}
        )
        for i, row in enumerate(rows)
    ]
    day, _ = await publish(service.publications, timeframe="1d", bars=rows)
    body["evidence"]["price_snapshot_ids"][0] = day.snapshot_id
    for ref in body["evidence"]["level_references"]:
        ref["snapshot_id"] = day.snapshot_id
        ref["selection"] = "manual"
        ref["anchor_keys"] = [
            f"{role}:{rows[i].ts_open}"
            for role, i in [("support", 2), ("resistance", 6), ("support", 9)]
        ]
    record = await service.write(
        ResearchPlanWrite.model_validate(body), tenant_id="local", actor_id="a"
    )
    assert {r.source_timeframe for r in record.frozen.level_references} == {"1d"}
    assert record.request.terms.rule_version == "research-plan-conditions-v1"
    assert all(r.reference.selection == "manual" for r in record.frozen.level_references)


async def test_unavailable_future_reference_and_invalidated_old_anchors_are_rejected(referenced):
    from test_research_price import candle

    service, body, _, _ = referenced
    service.clock = lambda: BASE - timedelta(seconds=1)
    with pytest.raises(ResearchPlanError, match="not_yet_known"):
        await service.write(ResearchPlanWrite.model_validate(body), tenant_id="local", actor_id="a")
    service.clock = lambda: BASE + timedelta(minutes=15)
    broken, _ = await publish(
        service.publications, bars=swing_bars() + [candle(13, price="90"), candle(14, price="125")]
    )
    body["evidence"]["price_snapshot_ids"][1] = broken.snapshot_id
    for ref in body["evidence"]["level_references"]:
        ref.update(snapshot_id=broken.snapshot_id, selection="manual")
    with pytest.raises(ResearchPlanError, match="structure_not_valid"):
        await service.write(ResearchPlanWrite.model_validate(body), tenant_id="local", actor_id="a")


async def test_legacy_empty_reference_request_hash_and_payload_remain_compatible(publisher):
    day, _ = await publish(publisher, timeframe="1d")
    four, _ = await publish(publisher)
    request = write_request([day.snapshot_id, four.snapshot_id])
    service = ResearchPlanService(publisher, clock=lambda: BASE + timedelta(minutes=15))
    first = await service.write(request, tenant_id="local", actor_id="a")
    old = first.model_dump(mode="json")
    old["request"]["evidence"].pop("level_references")
    old["request"]["evidence"].pop("reading_id")
    old["frozen"].pop("level_references")
    old["frozen"].pop("reading")
    expected = hashlib.sha256(
        json.dumps(
            {"plan_id": None, "request": old["request"]}, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()
    assert first.request_hash == expected
    # Prepare a legacy fixture, not a production mutation/migration.
    async with publisher.database.writer_session() as session:
        row = await session.get(EventStore, first.revision_id)
        row.payload = old
    retried = await service.write(request, tenant_id="local", actor_id="a")
    assert retried.revision_id == first.revision_id and retried.frozen.level_references == ()
    async with publisher.database.session_factory() as session:
        stored = await session.get(EventStore, first.revision_id)
        assert "level_references" not in stored.payload["frozen"]


def test_reference_contract_rejects_duplicate_targets_and_float_ratios():
    reference = dict(
        target="trigger",
        snapshot_id="research-price:" + "a" * 64,
        selection="automatic",
        anchor_keys=["support:1", "resistance:2"],
        kind="retracement",
        ratio="0.5",
    )
    body = write_request(["a", "b"]).model_dump(mode="json")
    body["evidence"]["level_references"] = [reference, reference]
    with pytest.raises(ValidationError, match="duplicate_plan_reference_target"):
        ResearchPlanWrite.model_validate(body)
    body["evidence"]["level_references"] = [{**reference, "ratio": 0.5}]
    with pytest.raises(ValidationError, match="exact_decimal_string_required"):
        ResearchPlanWrite.model_validate(body)
