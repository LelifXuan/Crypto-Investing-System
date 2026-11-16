"""Prospective inventory cannot be populated with hindsight or claimed returns."""

import asyncio
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy import func, select
from test_research_opportunity_experiment_replays import paired as paired
from test_research_strategies import registered_inputs as registered_inputs
from test_research_strategy_sources import publications as publications

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints.research_experiment_opportunities import (
    make_experiment_opportunity_router,
)
from app.db.models.eventing import EventStore
from app.repositories.research_experiment_opportunities import (
    OPPORTUNITY_EVENT,
    ResearchExperimentOpportunityRepository,
)
from app.schemas.research_experiment_opportunity import (
    ExperimentOpportunityRecord,
    ExperimentOpportunityWrite,
    opportunity_source_key,
)
from app.schemas.research_strategy import (
    ResearchStrategyClose,
    ResearchStrategyWrite,
    strategy_identity,
    strategy_payload_hash,
)
from app.schemas.research_strategy_experiment import OpportunityExperimentWrite
from app.services.research_archive_inventory import inventory_archive
from app.services.research_experiment_opportunities import ResearchExperimentOpportunityService
from app.services.research_experiments import ResearchExperimentError
from app.services.research_opportunity_experiment_replays import (
    registered_opportunity_episode_outcomes,
)


@pytest.fixture
async def opportunity(paired):
    record, selection, strategies, time, revisions = paired
    # Future publications deliberately exist in this PIT fixture. The binding
    # operation must read only receipts known at this earlier clock, and must
    # never ask for their outcome histories.
    time["now"] = max(r.recorded_at for r in revisions) + timedelta(seconds=1)
    return ResearchExperimentOpportunityService(strategies), record, selection, time, revisions


def request(record, selection, **changes):
    return ExperimentOpportunityWrite.model_validate(
        dict(
            request_id=uuid4(),
            registration_id=record.registration_id,
            revision_ids=selection.revision_ids,
            reason="Freeze all three matched arms before entry",
        )
        | changes
    )


async def count(service):
    async with service.database.session_factory() as session:
        return await session.scalar(
            select(func.count())
            .select_from(EventStore)
            .where(EventStore.event_type == OPPORTUNITY_EVENT)
        )


async def register(service, req):
    return await service.register(req, tenant_id="a", actor_id="researcher")


async def test_registration_is_pre_entry_idempotent_and_does_not_read_outcomes(
    opportunity, monkeypatch
):
    service, record, selection, time, revisions = opportunity

    async def no_replay(*args, **kwargs):
        raise AssertionError("Outcome evaluation is forbidden during registration")

    monkeypatch.setattr(service.strategies, "replay", no_replay)
    req = request(record, selection)
    first = await register(service, req)
    assert first.opportunity_number == 1 and first.previous_opportunity_id is None
    assert first.contracts_known_at == max(r.recorded_at for r in revisions)
    assert first.episode.decision_at == time["now"]
    assert first.market_universe_completeness == "not_established"
    assert await register(service, req) == first and await count(service) == 1
    # The receipt remains recoverable after entry has started or source services
    # fail. This retry must not mint a later observation or a new UUID.
    time["now"] += timedelta(days=1)
    assert await register(service, req) == first
    with pytest.raises(ResearchExperimentError, match="idempotency_conflict"):
        await register(
            service, request(record, selection, request_id=req.request_id, reason="Changed")
        )


async def test_same_root_or_parallel_retry_cannot_inflate_opportunity_count(opportunity):
    service, record, selection, _, _ = opportunity
    req = request(record, selection)
    first, retry = await asyncio.gather(register(service, req), register(service, req))
    assert first == retry and await count(service) == 1
    with pytest.raises(ResearchExperimentError, match="price_root_already_registered"):
        await register(
            service,
            request(record, selection, revision_ids=tuple(reversed(selection.revision_ids))),
        )
    assert await count(service) == 1


async def test_all_rejected_arms_still_cannot_be_added_after_their_entry_horizon(opportunity):
    service, record, _, time, revisions = opportunity
    protocol = record.protocol.model_dump(mode="json")
    protocol.update(campaign_id=str(uuid4()), direction="short")
    protocol["test"]["start"] = time["now"].isoformat()
    reg = await service.experiments.register(
        OpportunityExperimentWrite(
            request_id=uuid4(),
            reason="Separate opposite-direction rejection control",
            protocol=protocol,
        ),
        tenant_id="a",
        actor_id="researcher",
    )
    arms = []
    for old in revisions:
        terms = old.proposal.terms.model_dump(mode="json") | {"direction": "short"}
        arm = await service.strategies.write(
            ResearchStrategyWrite(
                request_id=uuid4(),
                expected_revision_id=None,
                operation="write",
                reason="Opposite-direction control",
                terms=terms,
            ),
            tenant_id="a",
            actor_id="researcher",
        )
        assert arm.proposal.status == "blocked"
        arms.append(arm.revision_id)
    time["now"] += timedelta(hours=5)
    with pytest.raises(ResearchExperimentError, match="entry_horizon_already_started"):
        await register(
            service,
            ExperimentOpportunityWrite(
                request_id=uuid4(),
                registration_id=reg.registration_id,
                revision_ids=tuple(arms),
                reason="Late rejected control",
            ),
        )
    assert await count(service) == 0


async def test_inventory_page_snapshot_does_not_drift_on_same_clock_append(opportunity):
    service, record, selection, _, _ = opportunity
    first = await register(service, request(record, selection))

    # Minimal repository-only rows exercise stable pagination, independently of
    # the raw-archive binding tests. These roots are not real market evidence.
    async def append(previous, index):
        body = request(record, selection)
        raw = first.model_dump(mode="json")
        raw["episode"]["price_snapshot_id"] = "research-price:" + str(index) * 64
        raw["episode"]["episode_id"] = str(index) * 64
        raw.update(
            opportunity_id="research-experiment-opportunity:"
            + strategy_identity("a", body.request_id),
            previous_opportunity_id=previous.opportunity_id,
            opportunity_number=index,
            request=body.model_dump(mode="json"),
            request_hash=strategy_payload_hash(body),
        )
        from app.schemas.research_opportunity_experiment import OpportunityExperimentEpisode

        raw["source_key"] = opportunity_source_key(
            record.registration_id, OpportunityExperimentEpisode.model_validate(raw["episode"])
        )
        value = ExperimentOpportunityRecord.model_validate(raw)
        async with service.database.writer_session() as session:
            await ResearchExperimentOpportunityRepository(session, "a").append(value)
        return value

    second = await append(first, 2)
    page = await service.history_page(record.registration_id, tenant_id="a", limit=1)
    assert page.items == (second,) and page.total_registered_opportunities == 2
    await append(second, 3)
    older = await service.history_page(
        record.registration_id,
        tenant_id="a",
        limit=1,
        cursor=page.next_cursor,
        as_of=page.as_of,
        snapshot_id=page.snapshot_opportunity_id,
    )
    assert older.items == (first,) and older.total_registered_opportunities == 2
    assert older.next_cursor is None


async def test_entry_horizon_or_prior_management_close_blocks_late_registration(opportunity):
    service, record, selection, time, revisions = opportunity
    original = time["now"]
    time["now"] += timedelta(hours=5)
    with pytest.raises(ResearchExperimentError, match="entry_horizon_already_started"):
        await register(service, request(record, selection))
    time["now"] = original
    first = revisions[0]
    await service.strategies.write(
        ResearchStrategyClose(
            request_id=uuid4(),
            expected_revision_id=first.revision_id,
            reason="Close before selecting experiment opportunity",
        ),
        tenant_id="a",
        actor_id="researcher",
        strategy_id=first.strategy_id,
    )
    with pytest.raises(ResearchExperimentError, match="contract_already_changed"):
        await register(service, request(record, selection))
    assert await count(service) == 0


async def test_writer_failure_rolls_back_and_retry_preserves_first_sequence(
    opportunity, monkeypatch
):
    service, record, selection, _, _ = opportunity
    original = ResearchExperimentOpportunityRepository.append

    async def fail_after_flush(self, value):
        assert self.session is not None
        await original(self, value)
        raise RuntimeError("injected after opportunity flush")

    req = request(record, selection)
    with monkeypatch.context() as patch:
        patch.setattr(ResearchExperimentOpportunityRepository, "append", fail_after_flush)
        with pytest.raises(RuntimeError, match="injected"):
            await register(service, req)
    assert await count(service) == 0
    assert (await register(service, req)).opportunity_number == 1


async def test_paging_tenant_cutoff_and_record_identity_are_checked(opportunity):
    service, record, selection, time, _ = opportunity
    first = await register(service, request(record, selection))
    page = await service.history_page(record.registration_id, tenant_id="a", limit=1)
    assert page.items == (first,) and page.total_registered_opportunities == 1
    assert page.snapshot_opportunity_id == first.opportunity_id and page.next_cursor is None
    for tenant, at in (("b", None), ("a", time["now"] - timedelta(microseconds=1))):
        with pytest.raises(ResearchExperimentError, match="not_found"):
            await service.get(first.opportunity_id, tenant_id=tenant, as_of=at)
    with pytest.raises(ResearchExperimentError, match="requires_cutoff_and_snapshot"):
        await service.history_page(
            record.registration_id, tenant_id="a", cursor=first.opportunity_id
        )
    for limit in (0, 51, True):
        with pytest.raises(ResearchExperimentError, match="limit_invalid"):
            await service.history_page(record.registration_id, tenant_id="a", limit=limit)
    with pytest.raises(ValidationError, match="identity_or_clock_invalid"):
        ExperimentOpportunityRecord.model_validate(
            first.model_dump(mode="json") | {"source_key": "f" * 64}
        )


async def test_selected_clock_is_used_by_real_archive_replay_instead_of_backdating(opportunity):
    service, record, selection, time, _ = opportunity
    first = await register(service, request(record, selection))
    snapshot = await service.strategies.publications.snapshot(selection.evaluation_snapshot_id)
    time["now"] = snapshot.published_at
    rows, _ = await registered_opportunity_episode_outcomes(
        record,
        selection,
        service.strategies,
        tenant_id="a",
        as_of=time["now"],
        decision_at=first.recorded_at,
    )
    assert all(r.decision_at == first.recorded_at == r.inputs_known_at for r in rows)
    assert all(r.episode_id == first.episode.episode_id for r in rows)
    assert next(r for r in rows if r.arm == "price_breakout").net_return_percent is not None


async def test_inventory_protects_three_arms_and_distinguishes_episode_hash(
    opportunity,
):
    service, record, selection, _, _ = opportunity
    first = await register(service, request(record, selection))
    pub = service.strategies.publications
    async with service.database.session_factory() as session:
        database = Path(session.bind.url.database)
    before = inventory_archive(database, pub.documents.root)
    assert not before.issues, [(i.root_id, i.code) for i in before.issues]
    assert before.event_type_counts[OPPORTUNITY_EVENT] == 1
    async with service.database.writer_session() as session:
        row = await session.get(EventStore, first.opportunity_id)
        # Deliberate corruption is test-only; production exposes no update path.
        row.payload = row.payload | {"registration_id": "research-experiment:" + "f" * 64}
    broken = inventory_archive(database, pub.documents.root)
    assert any(i.code == "missing_referenced_event" for i in broken.issues)
    assert any(i.code == "invalid_reference_root" for i in broken.issues)


async def test_opportunity_rest_rejects_claims_and_respects_read_and_write_roles(opportunity):
    service, record, selection, _, _ = opportunity

    class Workbench:
        publications = SimpleNamespace(database=service.database)

    workbench = Workbench()
    app = FastAPI()
    app.include_router(
        make_experiment_opportunity_router(lambda: workbench, service_factory=lambda _: service),
        prefix="/api/v1/research",
    )
    roles = {"value": ["analyst"]}
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="researcher", tenant_id="a", username="user", roles=roles["value"], is_active=True
    )
    body = request(record, selection).model_dump(mode="json")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test/api/v1/research"
    ) as client:
        roles["value"] = ["viewer"]
        assert (await client.post("experiment-opportunities", json=body)).status_code == 403
        roles["value"] = ["analyst"]
        reply = await client.post("experiment-opportunities", json=body)
        assert reply.status_code == 201, reply.text
        receipt = reply.json()
        assert (await client.post("experiment-opportunities", json=body)).json() == receipt
        assert (
            await client.post("experiment-opportunities", json=body | {"net_return_percent": "100"})
        ).status_code == 422
        roles["value"] = ["viewer"]
        assert (
            await client.get("experiment-opportunities/" + receipt["opportunity_id"])
        ).json() == receipt
        listing = await client.get("experiments/" + record.registration_id + "/opportunities")
        assert listing.json()["items"] == [receipt]
        assert (
            await client.get(
                "experiment-opportunities/" + receipt["opportunity_id"],
                params={"as_of": "2026-01-01T00:00:00"},
            )
        ).status_code == 422
    assert len(app.openapi()["paths"]) == 3


def test_main_router_exposes_account_free_experiments_and_inventory_only():
    from app.api.v1.endpoints.research import router

    app = FastAPI()
    app.include_router(router, prefix="/api/v1")

    paths = app.openapi()["paths"]
    assert "/api/v1/research/experiments" in paths
    assert "/api/v1/research/experiment-opportunities" in paths
    assert "/api/v1/research/experiments/{registration_id}/opportunities" in paths
