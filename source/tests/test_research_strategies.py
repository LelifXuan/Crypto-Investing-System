"""Immutable registration, retries, source clocks, tenancy and bounded history."""

import asyncio
import hashlib
import json
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from test_research_strategy_instrument import catalog
from test_research_strategy_levels import budget, costs, parameters
from test_research_strategy_sources import (
    READ,
    filters,
    publish,
    selection,
)
from test_research_strategy_sources import (
    publications as publications,
)

from app.db.models.eventing import EventOutbox, EventStore
from app.repositories.research_strategies import STRATEGY_EVENT, ResearchStrategyRepository
from app.schemas.research_strategy import (
    ResearchStrategyClose,
    ResearchStrategyRevision,
    ResearchStrategyTerms,
    ResearchStrategyWrite,
)
from app.services.research_archive_inventory import inventory_archive
from app.services.research_strategies import ResearchStrategyError, ResearchStrategyService


@pytest.fixture
async def registered_inputs(publications):
    trigger, primary = await publish(publications, "4h"), await publish(publications, "1d")
    metadata = await catalog(publications)
    terms = ResearchStrategyTerms(
        sources=selection(trigger, primary),
        instrument=metadata,
        filters=filters(),
        parameters=parameters(),
        direction="long",
        costs=costs(),
        risk_budget=budget(observed_at=READ),
        thesis="Frozen research baseline with explicit risk scenario",
    )
    time = {"now": READ}
    service = ResearchStrategyService(publications, clock=lambda: time["now"])
    return service, terms, time


def write(terms, *, expected=None, request_id=None, reason="Register hypothesis"):
    return ResearchStrategyWrite(
        request_id=request_id or uuid4(), expected_revision_id=expected, reason=reason, terms=terms
    )


async def count(service, event_type=STRATEGY_EVENT):
    async with service.database.session_factory() as session:
        return await session.scalar(
            select(func.count())
            .select_from(EventStore)
            .where(
                EventStore.event_type == event_type,
            )
        )


async def test_preview_does_not_write_and_registration_freezes_server_derived_contract(
    registered_inputs,
):
    service, terms, _ = registered_inputs
    preview = await service.preview(terms)
    assert preview.status == "ready_for_market_scenario" and preview.blockers == ()
    assert preview.levels.entry_low >= preview.price_qualification.formation.upper
    assert preview.sizing.quantity > 0 and preview.execution_authority == "none"
    assert await count(service) == 0
    request = write(terms)
    first = await service.write(request, tenant_id="alpha", actor_id="author")
    again = await service.write(request, tenant_id="alpha", actor_id="different-retrying-actor")
    assert again == first and first.actor_id == "author"
    assert first.proposal == preview and first.recorded_at == READ
    assert first.revision_number == 1 and first.previous_revision_id is None
    assert await count(service) == 1
    payload = first.model_dump(mode="json")
    independent_hash = hashlib.sha256(
        json.dumps(payload["proposal"], sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    assert first.proposal_hash == independent_hash
    assert isinstance(payload["proposal"]["sizing"]["quantity"], str)
    assert ResearchStrategyRevision.model_validate_json(first.model_dump_json()) == first
    async with service.database.session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(EventOutbox)) == 0


async def test_append_only_revision_keeps_old_levels_and_hashes(registered_inputs):
    service, terms, time = registered_inputs
    first = await service.write(write(terms), tenant_id="alpha", actor_id="author")
    time["now"] += timedelta(seconds=1)
    new_terms = terms.model_copy(update={"parameters": parameters(max_chase_atr="2")})
    second = await service.write(
        write(new_terms, expected=first.revision_id),
        tenant_id="alpha",
        actor_id="editor",
        strategy_id=first.strategy_id,
    )
    assert second.revision_number == 2 and second.previous_revision_id == first.revision_id
    assert second.proposal.levels.entry_high > first.proposal.levels.entry_high
    assert await service.get(first.revision_id, tenant_id="alpha") == first
    assert await service.history(first.strategy_id, tenant_id="alpha") == (second, first)
    assert await service.history(first.strategy_id, tenant_id="alpha", as_of=READ) == (first,)
    assert await count(service) == 2


async def test_concurrent_same_uuid_is_one_record_and_conflicting_body_is_rejected(
    registered_inputs,
):
    service, terms, _ = registered_inputs
    request = write(terms)
    results = await asyncio.gather(
        *[service.write(request, tenant_id="alpha", actor_id="author") for _ in range(5)]
    )
    assert all(value == results[0] for value in results) and await count(service) == 1
    changed = request.model_copy(update={"reason": "Changed semantic body under same UUID"})
    with pytest.raises(ResearchStrategyError, match="strategy_idempotency_conflict"):
        await service.write(changed, tenant_id="alpha", actor_id="author")


async def test_optimistic_concurrent_revisions_have_single_winner(registered_inputs):
    service, terms, _ = registered_inputs
    first = await service.write(write(terms), tenant_id="alpha", actor_id="author")
    results = await asyncio.gather(
        *[
            service.write(
                write(terms, expected=first.revision_id),
                tenant_id="alpha",
                actor_id="author",
                strategy_id=first.strategy_id,
            )
            for _ in range(2)
        ],
        return_exceptions=True,
    )
    assert sum(isinstance(value, ResearchStrategyRevision) for value in results) == 1
    errors = [value for value in results if isinstance(value, ResearchStrategyError)]
    assert len(errors) == 1 and str(errors[0]) == "strategy_revision_conflict"
    assert await count(service) == 2


async def test_retry_and_close_survive_source_outage_but_do_not_create_fills(
    registered_inputs, monkeypatch
):
    service, terms, time = registered_inputs
    request = write(terms)
    first = await service.write(request, tenant_id="alpha", actor_id="author")

    async def forbidden(*args, **kwargs):
        raise AssertionError("retry and close must not rebuild unavailable market evidence")

    monkeypatch.setattr(service, "_resolve", forbidden)
    time["now"] += timedelta(days=30)
    assert await service.write(request, tenant_id="alpha", actor_id="author") == first
    closing = ResearchStrategyClose(
        request_id=uuid4(),
        expected_revision_id=first.revision_id,
        reason="End new-entry eligibility during outage",
    )
    closed = await service.write(
        closing, tenant_id="alpha", actor_id="author", strategy_id=first.strategy_id
    )
    assert closed.status == "closed" and closed.proposal == first.proposal
    assert closed.proposal_hash == first.proposal_hash and closed.recorded_at == time["now"]
    assert (
        await service.write(
            closing, tenant_id="alpha", actor_id="author", strategy_id=first.strategy_id
        )
        == closed
    )
    async with service.database.session_factory() as session:
        assert (
            await session.scalar(select(func.count()).select_from(EventStore)) == 5
        )  # 2 roots + catalog + 2 revisions
        assert await session.scalar(select(func.count()).select_from(EventOutbox)) == 0


async def test_tenant_isolation_applies_to_ids_lists_history_and_updates(registered_inputs):
    service, terms, _ = registered_inputs
    request = write(terms)
    first = await service.write(request, tenant_id="alpha", actor_id="author")
    other = await service.write(request, tenant_id="beta", actor_id="author")
    assert first.strategy_id != other.strategy_id and first.revision_id != other.revision_id
    for operation in (
        service.get(first.revision_id, tenant_id="beta"),
        service.history(first.strategy_id, tenant_id="beta"),
        service.write(
            write(terms, expected=first.revision_id),
            tenant_id="beta",
            actor_id="author",
            strategy_id=first.strategy_id,
        ),
    ):
        with pytest.raises(ResearchStrategyError) as error:
            await operation
        assert error.value.status == 404
    page = await service.list(tenant_id="beta", asset="BTC", product="SPOT", timeframe="4h")
    assert page.items == (other,)


async def test_rank_heads_before_cursor_and_preserve_point_in_time_history(registered_inputs):
    service, terms, time = registered_inputs
    roots = [
        await service.write(write(terms), tenant_id="alpha", actor_id="author") for _ in range(3)
    ]
    time["now"] += timedelta(seconds=1)
    close = ResearchStrategyClose(
        request_id=uuid4(),
        expected_revision_id=roots[0].revision_id,
        reason="Stop watching this contract",
    )
    closed = await service.write(
        close, tenant_id="alpha", actor_id="author", strategy_id=roots[0].strategy_id
    )
    items, cursor = [], None
    while True:
        page = await service.list(
            tenant_id="alpha", asset="BTC", product="SPOT", timeframe="4h", limit=1, cursor=cursor
        )
        items.extend(page.items)
        if page.next_cursor is None:
            break
        cursor = page.next_cursor
    assert len(items) == len({item.strategy_id for item in items}) == 3
    assert closed in items and roots[0] not in items
    old = await service.list(
        tenant_id="alpha", asset="BTC", product="SPOT", timeframe="4h", as_of=READ
    )
    assert {item.revision_id for item in old.items} == {item.revision_id for item in roots}


async def test_no_budget_remains_unknown_and_stale_budget_is_rechecked_at_registration(
    registered_inputs, monkeypatch
):
    service, terms, time = registered_inputs
    no_budget = terms.model_copy(update={"risk_budget": None})
    preview = await service.preview(no_budget)
    assert preview.status == "blocked" and preview.levels is not None
    assert preview.sizing.quantity is None and "risk_budget_missing" in preview.blockers
    original = service._resolve

    async def delayed(value):
        resolved = await original(value)
        time["now"] += timedelta(minutes=2)
        return resolved

    monkeypatch.setattr(service, "_resolve", delayed)
    frozen = await service.write(write(terms), tenant_id="alpha", actor_id="author")
    assert frozen.proposal.status == "blocked" and frozen.proposal.sizing.quantity is None
    assert "risk_budget_stale" in frozen.proposal.blockers


async def test_writer_failure_rolls_back_and_same_request_can_retry(registered_inputs, monkeypatch):
    service, terms, _ = registered_inputs
    request = write(terms)
    original = ResearchStrategyRepository.append

    async def failing(repo, revision):
        await original(repo, revision)
        raise ResearchStrategyError("injected_after_flush", 503)

    monkeypatch.setattr(ResearchStrategyRepository, "append", failing)
    with pytest.raises(ResearchStrategyError, match="injected_after_flush"):
        await service.write(request, tenant_id="alpha", actor_id="author")
    assert await count(service) == 0
    monkeypatch.setattr(ResearchStrategyRepository, "append", original)
    first = await service.write(request, tenant_id="alpha", actor_id="author")
    assert first.revision_number == 1 and await count(service) == 1


async def test_archive_inventory_protects_new_contract_dependencies(registered_inputs):
    service, terms, _ = registered_inputs
    first = await service.write(write(terms), tenant_id="alpha", actor_id="author")
    engine_url = service.database.session_factory.kw["bind"].url
    result = await asyncio.to_thread(
        inventory_archive, Path(engine_url.database), service.publications.documents.root, now=READ
    )
    assert result.issues == ()
    document = first.proposal.instrument_projection.request.catalog_document_sha256
    matches = [item for item in result.objects if item.sha256 == document]
    assert matches and matches[0].status == "protected"


async def test_revision_clock_and_market_family_constraints(registered_inputs):
    service, terms, time = registered_inputs
    first_request = write(terms)
    first = await service.write(first_request, tenant_id="alpha", actor_id="author")
    time["now"] -= timedelta(seconds=1)
    with pytest.raises(ResearchStrategyError, match="strategy_clock_regression"):
        await service.write(first_request, tenant_id="alpha", actor_id="author")
    time["now"] = READ
    changed = terms.model_copy(update={"parameters": parameters(family="left_trial")})
    with pytest.raises(
        ResearchStrategyError, match="strategy_market_direction_or_family_cannot_change"
    ):
        await service.write(
            write(changed, expected=first.revision_id),
            tenant_id="alpha",
            actor_id="author",
            strategy_id=first.strategy_id,
        )
    assert await count(service) == 1


async def test_price_freshness_is_rechecked_after_source_work_and_stays_availability(
    registered_inputs, monkeypatch
):
    service, terms, time = registered_inputs
    terms = terms.model_copy(
        update={
            "instrument": terms.instrument.model_copy(update={"maximum_age_seconds": 86400}),
            "risk_budget": terms.risk_budget.model_copy(update={"max_age_seconds": 86400}),
        }
    )
    original = service._resolve

    async def crossed_boundary(value):
        result = await original(value)
        time["now"] = READ.replace(hour=4, minute=2)
        return result

    monkeypatch.setattr(service, "_resolve", crossed_boundary)
    revision = await service.write(write(terms), tenant_id="alpha", actor_id="author")
    assert revision.proposal.generated_at == time["now"]
    assert (
        revision.proposal.status == "blocked" and revision.proposal.system_availability == "stale"
    )
    assert "trigger_price_stale" in revision.proposal.blockers
    assert revision.proposal.levels is not None and revision.proposal.sizing.quantity is None
