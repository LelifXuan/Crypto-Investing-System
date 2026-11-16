"""A plan references the exact historical reading without upgrading its authority."""

import asyncio
import hashlib
import json
from datetime import timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from test_research_plan_references import referenced as referenced
from test_research_plans import BASE, write_request
from test_research_publication import publisher as publisher
from test_research_readings import capture_request
from test_research_workbench_api import api as api

from app.db.models.eventing import EventOutbox, EventStore
from app.schemas.research_plan import ResearchPlanRevision
from app.services.research_plans import ResearchPlanError, ResearchPlanService
from app.services.research_readings import ReadingService


async def linked(publisher):
    capture = await capture_request(publisher, observed=False)
    reading = await ReadingService(publisher, clock=lambda: BASE + timedelta(minutes=3)).capture(
        capture, tenant_id="local", actor_id="a"
    )
    request = write_request(reading.price_snapshot_ids)
    request = request.model_copy(
        update={"evidence": request.evidence.model_copy(update={"reading_id": reading.reading_id})}
    )
    return (
        ResearchPlanService(publisher, clock=lambda: BASE + timedelta(minutes=15)),
        request,
        reading,
    )


async def test_linked_plan_freezes_receipt_retries_and_closes_when_archive_is_down(
    publisher, monkeypatch
):
    service, request, reading = await linked(publisher)
    monkeypatch.setattr(
        "app.services.research_readings.current_rules",
        lambda: (_ for _ in ()).throw(AssertionError("must not use latest rules")),
    )
    first = await service.write(request, tenant_id="local", actor_id="a")
    assert first.frozen.reading == reading
    assert first.frozen.captured_at != reading.recorded_at
    assert first.execution_authority == first.frozen.reading.execution_authority == "none"
    # Simulate storage outage after successful association, never production damage.
    publisher.documents._path(reading.reading_document).write_bytes(b"unavailable")
    assert await service.write(request, tenant_id="local", actor_id="a") == first
    close = request.model_copy(
        update={
            "request_id": uuid4(),
            "expected_revision_id": first.revision_id,
            "status": "closed",
            "reason": "End original hypothesis",
        }
    )
    ended = await service.write(close, tenant_id="local", actor_id="a", plan_id=first.plan_id)
    assert ended.frozen.reading == first.frozen.reading
    assert ended.frozen.captured_at == first.frozen.captured_at
    assert ended.request.evidence == first.request.evidence
    assert (await service.get(first.revision_id, "local")).frozen.reading == reading
    async with publisher.database.session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(EventOutbox)) == 0


@pytest.mark.parametrize(
    "case,code",
    [
        ("foreign", "not_found"),
        ("future", "not_yet_known"),
        ("product", "market_mismatch"),
        ("price", "evidence_mismatch"),
        ("extra_fact", "evidence_mismatch"),
        ("corrupt", "archive_unavailable"),
    ],
)
async def test_link_rejects_wrong_scope_clock_input_or_unreadable_archive(publisher, case, code):
    service, request, reading = await linked(publisher)
    tenant = "local"
    if case == "foreign":
        tenant = "other"
    elif case == "future":
        service.clock = lambda: BASE + timedelta(minutes=2)
    elif case == "product":
        request = request.model_copy(
            update={"terms": request.terms.model_copy(update={"product": "SWAP"})}
        )
    elif case == "price":
        request = request.model_copy(
            update={
                "evidence": request.evidence.model_copy(
                    update={
                        "price_snapshot_ids": (
                            request.evidence.price_snapshot_ids[0],
                            "research-price:" + "0" * 64,
                        )
                    }
                )
            }
        )
    elif case == "extra_fact":
        request = request.model_copy(
            update={
                "evidence": request.evidence.model_copy(
                    update={"fact_ids": ("research:" + "0" * 64,)}
                )
            }
        )
    elif case == "corrupt":
        publisher.documents._path(reading.reading_document).write_bytes(b"corrupt")
    with pytest.raises(ResearchPlanError, match=code) as caught:
        await service.write(request, tenant_id=tenant, actor_id="a")
    assert caught.value.status == (503 if case == "corrupt" else 422)
    async with publisher.database.session_factory() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(EventStore)
                .where(EventStore.event_type == "research.plan_revision.v1")
            )
            == 0
        )


async def test_unlink_is_explicit_new_revision_and_old_version_stays_linked(publisher):
    service, request, reading = await linked(publisher)
    first = await service.write(request, tenant_id="local", actor_id="a")
    second_request = request.model_copy(
        update={
            "request_id": uuid4(),
            "expected_revision_id": first.revision_id,
            "reason": "Use independent evidence",
            "evidence": request.evidence.model_copy(update={"reading_id": None}),
        }
    )
    second = await service.write(
        second_request, tenant_id="local", actor_id="a", plan_id=first.plan_id
    )
    assert second.frozen.reading is None and second.request.evidence.reading_id is None
    assert (await service.get(first.revision_id, "local")).frozen.reading == reading
    bad = first.model_dump(mode="json")
    bad["request"]["evidence"]["reading_id"] = None
    with pytest.raises(ValidationError, match="receipt_mismatch"):
        ResearchPlanRevision.model_validate(bad)


async def test_concurrent_link_is_idempotent_and_retarget_requires_a_revision(publisher):
    service, request, reading = await linked(publisher)
    a, b = await asyncio.gather(
        *(service.write(request, tenant_id="local", actor_id="a") for _ in range(2))
    )
    assert a == b
    changed = request.model_copy(
        update={
            "evidence": request.evidence.model_copy(
                update={"reading_id": "research-reading:" + "0" * 64}
            )
        }
    )
    with pytest.raises(ResearchPlanError, match="idempotency_conflict"):
        await service.write(changed, tenant_id="local", actor_id="a")
    assert a.frozen.reading == reading


async def test_linked_plan_rest_contract_and_immutable_reading_metadata(api):
    client, workbench, app = api
    _, request, reading = await linked(workbench.publications)
    created = await client.post("/api/v1/research/plans", json=request.model_dump(mode="json"))
    assert created.status_code == 201, created.text
    plan = created.json()
    assert plan["frozen"]["reading"]["reading_id"] == reading.reading_id
    assert (
        plan["frozen"]["reading"]["verification"]
        == "immutable_inputs_verified_browser_output_captured"
    )
    detail = await client.get(f"/api/v1/research/plan-revisions/{plan['revision_id']}")
    assert detail.json() == plan
    schemas = app.openapi()["components"]["schemas"]
    assert any(
        "reading_id" in schema.get("properties", {})
        for name, schema in schemas.items()
        if name.startswith("PlanEvidenceSelection")
    )


async def test_plan_inventory_protects_both_reading_event_and_document(publisher):
    from pathlib import Path

    from app.services.research_archive_inventory import inventory_archive

    service, request, reading = await linked(publisher)
    plan = await service.write(request, tenant_id="local", actor_id="a")
    database = Path(publisher.database._session_factory.kw["bind"].url.database)
    report = inventory_archive(database, publisher.documents.root)
    assert report.status == "ready", report.issues
    archive = next(o for o in report.objects if o.sha256 == reading.reading_document)
    assert any(plan.revision_id in ref for ref in archive.referenced_by)
    assert any(reading.reading_id in ref for ref in archive.referenced_by)


async def test_previous_fibonacci_request_hash_ignores_only_absent_reading(referenced):
    from app.schemas.research_plan import ResearchPlanWrite

    service, body, _, _ = referenced
    parsed = ResearchPlanWrite.model_validate(body)
    body = parsed.model_dump(mode="json")
    body["evidence"].pop("reading_id", None)
    expected = hashlib.sha256(
        json.dumps(
            {"plan_id": None, "request": body},
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    plan = await service.write(
        ResearchPlanWrite.model_validate(body), tenant_id="local", actor_id="a"
    )
    assert plan.request_hash == expected
    assert plan.frozen.reading is None and len(plan.frozen.level_references) == 2
