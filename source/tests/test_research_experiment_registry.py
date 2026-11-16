"""Minimal SQLite protects append-only attempt history and registration clocks."""

import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from test_research_experiment_metrics import BASE, registration
from test_research_strategy_sources import publications as publications

from app.db.models.eventing import EventStore
from app.repositories.research_experiments import (
    EXPERIMENT_EVENT,
    ResearchExperimentRepository,
)
from app.schemas.research_strategy_experiment import ExperimentRecord, ExperimentWrite
from app.services.research_experiments import (
    ResearchExperimentError,
    ResearchExperimentService,
)


@pytest.fixture
async def registry(publications):
    clock = {"now": BASE + timedelta(days=61)}
    return ResearchExperimentService(publications.database, clock=lambda: clock["now"]), clock


def request(*, protocol=None, previous=None, count=0, identity=None):
    protocol = protocol or registration().protocol
    body = protocol.model_dump(mode="json")
    body["declared_previous_attempts"] = count
    return ExperimentWrite(
        request_id=identity or uuid4(),
        expected_registration_id=previous,
        reason="Freeze explicit parameters before comparison",
        protocol=body,
    )


async def count(service):
    async with service.database.session_factory() as session:
        return await session.scalar(
            select(func.count())
            .select_from(EventStore)
            .where(EventStore.event_type == EXPERIMENT_EVENT)
        )


async def register(service, req, *, tenant="a", actor="researcher"):
    return await service.register(req, tenant_id=tenant, actor_id=actor)


async def test_exact_retry_and_append_keep_old_attempt_immutable(registry):
    service, clock = registry
    req = request()
    first = await register(service, req)
    retry = await register(service, req, actor="retrying-user")
    assert retry == first and retry.actor_id == "researcher" and await count(service) == 1
    clock["now"] += timedelta(seconds=1)
    next_req = request(protocol=req.protocol, previous=first.registration_id, count=1)
    second = await register(service, next_req)
    assert second.attempt_number == 2 and second.previous_registration_id == first.registration_id
    assert await service.get(first.registration_id, tenant_id="a") == first
    assert await service.history(req.protocol.campaign_id, tenant_id="a") == (
        second,
        first,
    )
    assert await count(service) == 2
    assert first.attempt_audit == "local_registry_plus_user_declared_external_attempts"


async def test_changed_retry_and_wrong_head_do_not_append(registry):
    service, _ = registry
    req = request()
    first = await register(service, req)
    changed = ExperimentWrite.model_validate(req.model_dump(mode="json") | {"reason": "Changed"})
    with pytest.raises(ResearchExperimentError, match="idempotency_conflict"):
        await register(service, changed)
    with pytest.raises(ResearchExperimentError, match="head_conflict"):
        await register(service, request(protocol=req.protocol, count=1))
    assert await count(service) == 1
    assert await service.get(first.registration_id, tenant_id="a") == first


async def test_tenant_and_first_known_clocks_are_not_bypassed(registry):
    service, clock = registry
    req = request()
    first = await register(service, req)
    with pytest.raises(ResearchExperimentError, match="not_found"):
        await service.get(first.registration_id, tenant_id="b")
    with pytest.raises(ResearchExperimentError, match="not_found"):
        await service.get(
            first.registration_id,
            tenant_id="a",
            as_of=clock["now"] - timedelta(seconds=1),
        )
    assert (
        await service.history(
            req.protocol.campaign_id,
            tenant_id="a",
            as_of=clock["now"] - timedelta(seconds=1),
        )
        == ()
    )
    other = await register(service, req, tenant="b")
    assert other.registration_id != first.registration_id and other.attempt_number == 1
    clock["now"] -= timedelta(seconds=1)
    with pytest.raises(ResearchExperimentError, match="clock_regression"):
        await register(service, req)
    assert await count(service) == 2


async def test_existing_holdout_dates_or_direction_cannot_be_moved(registry):
    service, _ = registry
    req = request()
    first = await register(service, req)
    for changes in (dict(direction="short"), dict(cohort="prospective_pit")):
        new = request(protocol=req.protocol, previous=first.registration_id, count=1)
        raw = new.model_dump(mode="json")
        raw["protocol"].update(changes)
        with pytest.raises(ResearchExperimentError, match="scope_or_split_changed"):
            await register(service, ExperimentWrite.model_validate(raw))
    assert await count(service) == 1


async def test_attempt_count_cannot_be_reduced_or_existing_attempts_hidden(registry):
    service, _ = registry
    req = request(count=7)
    first = await register(service, req)
    for previous_count in (0, 1, 6, 7):
        new = request(protocol=req.protocol, previous=first.registration_id, count=previous_count)
        with pytest.raises(ResearchExperimentError, match="attempts_cannot_be_hidden"):
            await register(service, new)
    second = await register(
        service, request(protocol=req.protocol, previous=first.registration_id, count=8)
    )
    assert second.attempt_number == 2 and second.protocol.declared_previous_attempts == 8


async def test_concurrent_attempts_from_same_head_admit_only_one(registry):
    service, _ = registry
    req = request()
    first = await register(service, req)
    new = [
        request(protocol=req.protocol, previous=first.registration_id, count=1) for _ in range(2)
    ]
    outcomes = await asyncio.gather(*(register(service, r) for r in new), return_exceptions=True)
    assert sum(isinstance(value, ExperimentRecord) for value in outcomes) == 1
    assert sum(isinstance(value, ResearchExperimentError) for value in outcomes) == 1
    assert await count(service) == 2


async def test_append_failure_rolls_back_then_next_attempt_is_usable(registry, monkeypatch):
    service, _ = registry
    original = ResearchExperimentRepository.append

    async def fail_after_flush(self, record):
        await original(self, record)
        raise RuntimeError("injected failure after flush")

    with monkeypatch.context() as patch:
        patch.setattr(ResearchExperimentRepository, "append", fail_after_flush)
        with pytest.raises(RuntimeError, match="injected failure"):
            await register(service, request())
    assert await count(service) == 0
    assert (await register(service, request())).attempt_number == 1
    assert await count(service) == 1


async def test_prospective_and_diagnostic_acceptance_clocks_are_enforced(registry):
    service, clock = registry
    prospective = registration("prospective_pit").protocol
    with pytest.raises(ResearchExperimentError, match="prospective_test_already_started"):
        await register(service, request(protocol=prospective))
    clock["now"] = BASE + timedelta(days=39)
    first = await register(service, request(protocol=prospective))
    assert first.recorded_at < first.protocol.test.start
    with pytest.raises(ResearchExperimentError, match="diagnostic_window_not_ended"):
        await register(service, request())
    assert await count(service) == 1


async def test_attempt_history_pages_do_not_hide_older_attempts_or_drift_on_append(
    registry,
):
    service, clock = registry
    protocol = registration().protocol
    previous = None
    for index in range(56):
        value = await register(service, request(protocol=protocol, previous=previous, count=index))
        previous = value.registration_id
        clock["now"] += timedelta(seconds=1)
    first = await service.history_page(protocol.campaign_id, tenant_id="a")
    assert len(first.items) == 50 and first.total_registered_attempts == 56
    await register(service, request(protocol=protocol, previous=previous, count=56))
    second = await service.history_page(
        protocol.campaign_id,
        tenant_id="a",
        cursor=first.next_cursor,
        as_of=first.as_of,
        snapshot_id=first.snapshot_registration_id,
    )
    assert len(second.items) == 6 and second.next_cursor is None
    assert second.total_registered_attempts == 56
    assert [r.attempt_number for r in (*first.items, *second.items)] == list(range(56, 0, -1))
    with pytest.raises(ResearchExperimentError, match="requires_original_cutoff"):
        await service.history_page(protocol.campaign_id, tenant_id="a", cursor=first.next_cursor)
    with pytest.raises(ResearchExperimentError, match="snapshot_invalid"):
        await service.history_page(
            uuid4(),
            tenant_id="a",
            cursor=first.next_cursor,
            as_of=first.as_of,
            snapshot_id=first.snapshot_registration_id,
        )


async def test_read_limits_and_record_digest_tampering_are_rejected(registry):
    service, _ = registry
    req = request()
    first = await register(service, req)
    for limit in (0, 51, True):
        with pytest.raises(ResearchExperimentError, match="limit_out_of_range"):
            await service.history(req.protocol.campaign_id, tenant_id="a", limit=limit)
    with pytest.raises(ValidationError, match="identity_invalid"):
        ExperimentRecord.model_validate(first.model_dump(mode="json") | {"protocol_hash": "f" * 64})
    assert await count(service) == 1
