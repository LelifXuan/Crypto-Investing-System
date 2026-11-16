"""Frozen input identity, attempts, clock separation and strict append-only retries."""

import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from test_research_diagnostic_engine import protocol
from test_research_strategy_sources import END, READ, publish
from test_research_strategy_sources import publications as source_publications

from app.db.models.eventing import EventOutbox, EventStore
from app.repositories.research_diagnostic_registry import (
    DIAGNOSTIC_REGISTRATION_EVENT,
    DiagnosticRegistrationRepository,
)
from app.schemas.research_diagnostic_registry import (
    DiagnosticRegistration,
    DiagnosticRegistrationWrite,
)
from app.services.research_archive_inventory import inventory_archive
from app.services.research_diagnostic_engine import DiagnosticEngine
from app.services.research_diagnostic_registry import (
    DiagnosticRegistryError,
    DiagnosticRegistryService,
)


@pytest.fixture
async def context(tmp_path):
    async for pub in source_publications.__wrapped__(tmp_path):
        clock = [READ]
        yield pub, DiagnosticRegistryService(pub, clock=lambda current=clock: current[0]), clock


async def request(pub):
    roots = [await publish(pub, tf, count=40) for tf in ("4h", "1d")]
    return DiagnosticRegistrationWrite(
        request_id=uuid4(),
        protocol=protocol(universe=[dict(asset="BTC", product="SPOT", timeframe="4h")]),
        sources=[dict(series=r.analysis.series, snapshot_id=r.snapshot_id) for r in roots],
    )


async def register(domain, value, *, tenant="local", actor="analyst"):
    return await domain.register(value, tenant_id=tenant, actor_id=actor)


async def row_count(pub):
    async with pub.database.session_factory() as session:
        return await session.scalar(
            select(func.count())
            .select_from(EventStore)
            .where(EventStore.event_type == DIAGNOSTIC_REGISTRATION_EVENT)
        )


async def test_registration_keeps_actual_clocks_and_no_writer_around_source_reads(
    context, monkeypatch
):
    pub, domain, clock = context
    selected = await request(pub)
    original = pub.history

    async def history(snapshot):
        assert not pub.database._write_lock.locked()
        result = await original(snapshot)
        clock[0] = READ + timedelta(seconds=2)
        return result

    monkeypatch.setattr(pub, "history", history)
    value = await register(domain, selected)
    assert value.source_cutoff == READ and value.recorded_at == clock[0] > READ
    assert value.attempt_number == 1 and value.previous_registration_id is None
    assert value.point_in_time_claim is False and value.authority == "none"
    assert len(value.inputs.source_hashes) == 2
    assert all(v.status == "verified" for v in value.inputs.receipts)
    assert all(v.source_known_at == END + timedelta(seconds=1) for v in value.inputs.receipts)
    assert await domain.get(value.registration_id, tenant_id="local") == value
    async with pub.database.session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(EventOutbox)) == 0


async def test_exact_retry_does_not_reread_or_upgrade_inputs_and_changed_payload_conflicts(
    context, monkeypatch
):
    pub, domain, clock = context
    selected = await request(pub)
    clock[0] = END  # These actual roots are first published one second later.
    first = await register(domain, selected)
    assert not first.inputs.source_hashes
    clock[0] = READ

    async def forbidden(*_args):
        raise AssertionError("idempotent retry must not read mutable availability")

    monkeypatch.setattr(pub, "history", forbidden)
    assert await register(domain, selected) == first
    loaded = await domain.frozen_sources(first)
    assert not loaded.sources and loaded.receipts == first.inputs.receipts
    assert set(loaded.errors.values()) == {"source_snapshot_not_known"}
    raw = selected.model_dump(mode="json")
    raw["protocol"]["direction"] = "short"
    with pytest.raises(DiagnosticRegistryError, match="idempotency_conflict"):
        await register(domain, DiagnosticRegistrationWrite.model_validate(raw))
    assert await row_count(pub) == 1


async def test_missing_archive_later_repaired_stays_unknown_until_a_new_registered_attempt(context):
    pub, domain, _clock = context
    selected = await request(pub)
    snapshot = await pub.snapshot(selected.sources[0].snapshot_id, as_of=READ)
    path = pub.documents._path(snapshot.history_document)
    original = path.read_bytes()
    path.unlink()
    first = await register(domain, selected)
    assert [v.status for v in first.inputs.receipts] == ["unavailable", "verified"]
    path.write_bytes(original)  # Fixture repair, no publication or clock rewrite.
    frozen = await domain.frozen_sources(first)
    assert len(frozen.sources) == 1 and frozen.receipts == first.inputs.receipts
    raw = selected.model_dump(mode="json")
    raw.update(request_id=str(uuid4()), expected_registration_id=first.registration_id)
    raw["protocol"]["declared_previous_attempts"] = 1
    second = await register(domain, DiagnosticRegistrationWrite.model_validate(raw))
    assert second.attempt_number == 2 and second.inputs != first.inputs
    assert len((await domain.frozen_sources(second)).sources) == 2
    assert await domain.get(first.registration_id, tenant_id="local") == first


async def test_a_previously_verified_archive_cannot_silently_become_unknown(context):
    pub, domain, _ = context
    value = await register(domain, await request(pub))
    path = pub.documents._path(value.inputs.receipts[0].history_document)
    path.unlink()
    with pytest.raises(
        DiagnosticRegistryError, match="frozen_sources_unavailable_or_changed"
    ) as error:
        await domain.frozen_sources(value)
    assert error.value.status == 503
    assert await row_count(pub) == 1


async def test_concurrent_exact_retry_appends_once_and_independent_campaign_writers_commit(context):
    pub, domain, _ = context
    selected = await request(pub)
    a, b = await asyncio.gather(register(domain, selected), register(domain, selected))
    assert a == b and await row_count(pub) == 1
    variants = []
    for _ in range(3):
        raw = selected.model_dump(mode="json")
        raw["request_id"] = str(uuid4())
        raw["protocol"]["campaign_id"] = str(uuid4())
        variants.append(DiagnosticRegistrationWrite.model_validate(raw))
    await asyncio.gather(*(register(domain, value) for value in variants))
    assert await row_count(pub) == 4


@pytest.mark.parametrize("change", ["hidden_attempt", "head", "scope", "window"])
async def test_campaign_cannot_hide_parameter_attempts_or_move_holdout_after_a_trial(
    context, change
):
    pub, domain, _ = context
    selected = await request(pub)
    first = await register(domain, selected)
    raw = selected.model_dump(mode="json")
    raw.update(request_id=str(uuid4()), expected_registration_id=first.registration_id)
    raw["protocol"]["declared_previous_attempts"] = 1
    if change == "hidden_attempt":
        raw["protocol"]["declared_previous_attempts"] = 0
        reason = "previous_attempts_cannot_be_hidden"
    elif change == "head":
        raw["expected_registration_id"] = None
        reason = "campaign_head_conflict"
    elif change == "scope":
        raw["protocol"]["direction"] = "short"
        reason = "scope_or_split_changed"
    else:
        raw["protocol"]["development"]["start"] = "2026-09-13T00:00:00Z"
        reason = "scope_or_split_changed"
    with pytest.raises(DiagnosticRegistryError, match=reason):
        await register(domain, DiagnosticRegistrationWrite.model_validate(raw))
    assert await row_count(pub) == 1


async def test_tenant_and_knowledge_cutoffs_do_not_leak_or_backdate_records(context):
    pub, domain, clock = context
    value = await register(domain, await request(pub))
    for tenant, at in (("other", None), ("local", READ - timedelta(seconds=1))):
        with pytest.raises(DiagnosticRegistryError, match="not_found") as error:
            await domain.get(value.registration_id, tenant_id=tenant, as_of=at)
        assert error.value.status == 404
    with pytest.raises(DiagnosticRegistryError, match="cutoff_not_known"):
        await domain.get(
            value.registration_id, tenant_id="local", as_of=READ + timedelta(seconds=1)
        )
    clock[0] = READ - timedelta(seconds=1)
    with pytest.raises(DiagnosticRegistryError, match="clock_regression"):
        await register(domain, value.request)


async def test_history_pagination_is_fixed_before_later_registration(context):
    pub, domain, clock = context
    first = await register(domain, await request(pub))
    previous = first
    for attempt in range(1, 3):
        clock[0] += timedelta(seconds=1)
        raw = first.request.model_dump(mode="json")
        raw.update(request_id=str(uuid4()), expected_registration_id=previous.registration_id)
        raw["protocol"]["declared_previous_attempts"] = attempt
        previous = await register(domain, DiagnosticRegistrationWrite.model_validate(raw))
    page = await domain.history_page(first.request.protocol.campaign_id, tenant_id="local", limit=1)
    assert page.items == (previous,) and page.total_registered_attempts == 3
    clock[0] += timedelta(seconds=1)
    raw.update(request_id=str(uuid4()), expected_registration_id=previous.registration_id)
    raw["protocol"]["declared_previous_attempts"] = 3
    await register(domain, DiagnosticRegistrationWrite.model_validate(raw))
    second = await domain.history_page(
        first.request.protocol.campaign_id,
        tenant_id="local",
        limit=2,
        as_of=page.as_of,
        cursor=page.next_cursor,
        snapshot_id=page.snapshot_registration_id,
    )
    assert [v.attempt_number for v in second.items] == [2, 1]
    assert second.total_registered_attempts == 3 and second.next_cursor is None
    with pytest.raises(DiagnosticRegistryError, match="requires_cutoff_and_snapshot"):
        await domain.history_page(
            first.request.protocol.campaign_id, tenant_id="local", cursor=page.next_cursor
        )


@pytest.mark.parametrize("corruption", ["clock", "schema", "source_manifest"])
async def test_repository_refuses_corrupted_immutable_event_identity(context, corruption):
    pub, domain, _ = context
    value = await register(domain, await request(pub))
    async with pub.database.writer_session() as session:
        row = await session.get(EventStore, value.registration_id)
        if corruption == "clock":
            row.ts_event += timedelta(seconds=1)
        elif corruption == "schema":
            row.schema_version = 2
        else:
            row.payload = dict(row.payload, input_manifest_hash="a" * 64)
    with pytest.raises(ValueError):
        await domain.get(value.registration_id, tenant_id="local")


async def test_append_exception_rolls_back_entire_registration(context, monkeypatch):
    pub, domain, _ = context
    selected = await request(pub)
    original = DiagnosticRegistrationRepository.append

    async def broken(repo, value):
        await original(repo, value)
        raise RuntimeError("failure after flush")

    monkeypatch.setattr(DiagnosticRegistrationRepository, "append", broken)
    with pytest.raises(RuntimeError, match="after flush"):
        await register(domain, selected)
    assert await row_count(pub) == 0


@pytest.mark.parametrize("field", ["net_return_percent", "lower", "equity", "source_cutoff"])
def test_write_contract_rejects_client_outcomes_measurements_accounts_and_clock(field):
    raw = dict(request_id=str(uuid4()), protocol=protocol().model_dump(mode="json"), **{field: "1"})
    with pytest.raises(ValidationError):
        DiagnosticRegistrationWrite.model_validate(raw)


async def test_frozen_source_reconstruction_reproduces_original_diagnostic_dataset(context):
    pub, domain, _ = context
    value = await register(domain, await request(pub))
    first = await domain.frozen_sources(value)
    again = await domain.frozen_sources(
        DiagnosticRegistration.model_validate_json(value.model_dump_json())
    )
    engines = [
        DiagnosticEngine(
            value.request.protocol,
            item.sources,
            evaluated_at=value.source_cutoff,
            source_errors=item.errors,
            source_references=item.references,
        )
        for item in (first, again)
    ]
    assert engines[0].dataset_hash == engines[1].dataset_hash
    assert engines[0].batch() == engines[1].batch()


async def test_archive_protects_verified_documents_and_allows_only_frozen_missing_lookups(
    context, tmp_path
):
    pub, domain, _ = context
    selected = await request(pub)
    raw = selected.model_dump(mode="json")
    raw["sources"][0]["snapshot_id"] = "research-price:" + "f" * 64
    value = await register(domain, DiagnosticRegistrationWrite.model_validate(raw))
    assert [v.status for v in value.inputs.receipts] == ["unavailable", "verified"]
    inventory = inventory_archive(tmp_path / "source.db", pub.documents.root, now=READ)
    assert inventory.status == "ready" and not inventory.issues
    verified = value.inputs.receipts[1].history_document
    document = next(v for v in inventory.objects if v.sha256 == verified)
    assert document.status == "protected"
    assert any(value.registration_id in ref for ref in document.referenced_by)
    # A missing claimed-valid dependency still blocks; exemptions are not global.
    pub.documents._path(verified).unlink()
    assert any(
        item.code == "referenced_archive_missing"
        for item in inventory_archive(tmp_path / "source.db", pub.documents.root, now=READ).issues
    )
