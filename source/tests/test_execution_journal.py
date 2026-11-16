"""Isolated real SQLite transactions; no source or user database migration."""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
import pytest_asyncio
from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import DatabaseManager
from app.db.models.account import Account
from app.db.models.core_entities import Tenant
from app.db.models.execution import (
    FillEvidence,
    FillFact,
    ImportReceipt,
    LedgerBase,
    SpecificationFact,
)
from app.db.models.instrument import Instrument
from app.domain.execution.contracts import Execution, InstrumentTerms, OpeningBasis
from app.domain.execution.positions import replay_position
from app.schemas.execution_import import FillImport
from app.services.execution_journal import FillJournalService

T = datetime(2026, 10, 24, tzinfo=UTC)


def command(**changes):
    value = dict(
        request_id=str(uuid4()),
        fill=dict(
            source="venue",
            account_id="a",
            fill_id="fill1",
            executed_at=T.isoformat(),
            signed_quantity="1",
            price="100",
        ),
        specification=dict(
            spec_id="spec1",
            instrument_id="btc",
            payoff="LINEAR",
            base_currency="BTC",
            quote_currency="USDT",
            settlement_currency="USDT",
            multiplier="1",
        ),
        evidence=dict(document_sha256="a" * 64, row_reference="row:1"),
    )
    for key, item in changes.items():
        if isinstance(item, dict):
            value[key].update(item)
        else:
            value[key] = item
    return FillImport.model_validate(value)


@pytest_asyncio.fixture
async def journal(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_url", f"sqlite+aiosqlite:///{tmp_path / 'ledger.db'}")
    manager = DatabaseManager()
    await manager.connect()
    async with manager.engine.begin() as connection:
        for table in (Tenant.__table__, Account.__table__, Instrument.__table__):
            await connection.run_sync(lambda conn, table=table: table.create(conn))
        await connection.run_sync(LedgerBase.metadata.create_all)
    async with manager.writer_session() as session:
        session.add_all([Tenant(tenant_id="t", name="t"), Tenant(tenant_id="other", name="other")])
    async with manager.writer_session() as session:
        session.add_all(
            [
                Account(account_id="a", tenant_id="t", venue="test", base_currency="USDT"),
                Account(account_id="b", tenant_id="t", venue="test", base_currency="USDT"),
                Account(
                    account_id="foreign", tenant_id="other", venue="test", base_currency="USDT"
                ),
            ]
        )
        session.add(
            Instrument(
                instrument_id="btc",
                venue="test",
                symbol="BTCUSDT",
                asset_class="PERP",
                base_ccy="BTC",
                quote_ccy="USDT",
                settle_ccy="USDT",
                tick_size=Decimal("0.1"),
                lot_size=Decimal("0.001"),
                contract_multiplier=Decimal("1"),
            )
        )
    clock = [T + timedelta(days=1)]
    service = FillJournalService(manager, "t", actor_id="test-actor", clock=lambda: clock[0])
    try:
        yield manager, service, clock
    finally:
        await manager.disconnect()


async def counts(manager):
    async with manager.session() as session:
        return tuple(
            [
                await session.scalar(select(func.count()).select_from(model))
                for model in (FillFact, ImportReceipt, SpecificationFact, FillEvidence)
            ]
        )


@pytest.mark.asyncio
async def test_exact_retry_preserves_fact_receipt_and_first_knowledge(journal):
    manager, service, clock = journal
    request = command()
    first = await service.append(request)
    clock[0] += timedelta(hours=1)
    assert await service.append(request) == first
    assert first.status == "created" and first.source_validation == "importer_asserted"
    assert first.fill_known_at == T + timedelta(days=1)
    assert await counts(manager) == (1, 1, 1, 1)
    facts = await service.list_fills("a", as_of=clock[0])
    assert facts[0].known_at == first.fill_known_at


@pytest.mark.asyncio
async def test_repeat_export_appends_provenance_without_duplicate_economics(journal):
    manager, service, clock = journal
    first = await service.append(command())
    clock[0] += timedelta(minutes=1)
    second = await service.append(
        command(
            fill=dict(price="100.000", signed_quantity="1.00"),
            specification=dict(multiplier="1.0"),
            evidence=dict(document_sha256="b" * 64),
        )
    )
    assert second.status == "duplicate" and second.fact_id == first.fact_id
    assert second.fill_known_at == first.fill_known_at
    assert second.accepted_at > first.accepted_at
    assert await counts(manager) == (1, 2, 1, 2)


@pytest.mark.asyncio
async def test_conflicting_fill_is_retained_and_cannot_overwrite_original(journal):
    manager, service, clock = journal
    original = await service.append(command())
    conflict = await service.append(command(fill=dict(price="101")))
    assert conflict.status == "conflict" and conflict.error_code == "ledger_fill_identity_conflict"
    assert conflict.fact_id == original.fact_id
    assert await counts(manager) == (1, 2, 1, 1)
    assert (await service.list_fills("a", as_of=clock[0]))[0].fill.price == 100
    async with manager.session() as session:
        receipt = await session.get(ImportReceipt, ("t", str(conflict.request_id)))
        assert receipt.request_payload["fill"]["price"] == "101"


@pytest.mark.asyncio
async def test_reusing_request_identity_with_other_content_rolls_back(journal):
    manager, service, _ = journal
    request = command()
    await service.append(request)
    altered = command(request_id=str(request.request_id), fill=dict(fill_id="other", price="99"))
    with pytest.raises(ValueError, match="request_identity_conflict"):
        await service.append(altered)
    assert await counts(manager) == (1, 1, 1, 1)


@pytest.mark.asyncio
async def test_specification_identity_never_changes_in_place(journal):
    manager, service, _ = journal
    await service.append(command())
    changed = command(fill=dict(fill_id="fill2"), specification=dict(multiplier="100"))
    result = await service.append(changed)
    assert result.status == "conflict" and result.error_code == "ledger_spec_identity_conflict"
    assert await counts(manager) == (1, 2, 1, 1)
    async with manager.session() as session:
        original = await session.get(SpecificationFact, ("t", "spec1"))
        assert original.payload["multiplier"] == "1"


@pytest.mark.asyncio
@pytest.mark.parametrize("account_id", ["foreign", "missing"])
async def test_tenant_boundary_rejects_accounts_without_publishing_facts(journal, account_id):
    manager, service, _ = journal
    with pytest.raises(ValueError, match="account_unavailable"):
        await service.append(command(fill=dict(account_id=account_id)))
    assert await counts(manager) == (0, 0, 0, 0)


@pytest.mark.asyncio
async def test_same_fill_ids_in_distinct_accounts_or_sources_are_distinct(journal):
    manager, service, _ = journal
    results = [
        await service.append(command()),
        await service.append(command(fill=dict(account_id="b"))),
        await service.append(command(fill=dict(source="other-venue"))),
    ]
    assert len({x.fact_id for x in results}) == 3
    assert await counts(manager) == (3, 3, 1, 3)


@pytest.mark.asyncio
async def test_concurrent_duplicate_imports_have_one_financial_fact(journal):
    manager, service, _ = journal
    results = await asyncio.gather(*(service.append(command()) for _ in range(40)))
    assert sum(x.status == "created" for x in results) == 1
    assert sum(x.status == "duplicate" for x in results) == 39
    assert len({x.fact_id for x in results}) == 1
    assert await counts(manager) == (1, 40, 1, 1)


@pytest.mark.asyncio
async def test_concurrent_request_identity_conflict_does_not_publish_extra_fill(journal):
    manager, service, _ = journal
    request = command()
    altered = command(request_id=str(request.request_id), fill=dict(fill_id="other"))
    results = await asyncio.gather(
        service.append(request), service.append(altered), return_exceptions=True
    )
    assert sum(isinstance(x, ValueError) for x in results) == 1
    assert await counts(manager) == (1, 1, 1, 1)


@pytest.mark.asyncio
async def test_commit_failure_rolls_back_whole_import_and_next_session_recovers(
    journal, monkeypatch
):
    manager, service, _ = journal
    original_commit = AsyncSession.commit
    failed = False

    async def fail_once(session):
        nonlocal failed
        if not failed:
            failed = True
            raise OperationalError("commit", {}, Exception("injected commit failure"))
        await original_commit(session)

    monkeypatch.setattr(AsyncSession, "commit", fail_once)
    request = command()
    with pytest.raises(OperationalError):
        await service.append(request)
    assert await counts(manager) == (0, 0, 0, 0)
    assert not manager._write_lock.locked() and manager._ambient_writer_session is None
    assert (await service.append(request)).status == "created"
    assert await counts(manager) == (1, 1, 1, 1)


@pytest.mark.asyncio
async def test_writer_gate_covers_commit_and_clock_is_taken_after_lock(journal, monkeypatch):
    manager, service, clock = journal
    entered, release = asyncio.Event(), asyncio.Event()
    original_commit = AsyncSession.commit

    async def pause_first_commit(session):
        if not entered.is_set():
            entered.set()
            await release.wait()
        await original_commit(session)

    monkeypatch.setattr(AsyncSession, "commit", pause_first_commit)
    first_task = asyncio.create_task(service.append(command()))
    await asyncio.wait_for(entered.wait(), 3)
    second_task = asyncio.create_task(service.append(command(fill=dict(fill_id="fill2"))))
    try:
        await asyncio.sleep(0)
        assert manager._write_lock.locked() and not second_task.done()
        assert await counts(manager) == (0, 0, 0, 0)
        clock[0] += timedelta(seconds=1)
    finally:
        release.set()
        first, second = await asyncio.gather(first_task, second_task)
    assert second.fill_known_at > first.fill_known_at
    assert await counts(manager) == (2, 2, 1, 2)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "table",
    [
        "execution_fill_facts",
        "execution_import_receipts",
        "execution_specification_facts",
        "execution_fill_evidence",
    ],
)
@pytest.mark.parametrize("operation", ["UPDATE", "DELETE"])
async def test_database_enforces_append_only_even_for_raw_sql(journal, table, operation):
    manager, service, _ = journal
    await service.append(command())
    statement = (
        f"UPDATE {table} SET known_at = known_at"
        if operation == "UPDATE"
        else f"DELETE FROM {table}"
    )
    with pytest.raises(IntegrityError, match="execution_facts_append_only"):
        async with manager.writer_session() as session:
            await session.execute(text(statement))
    assert await counts(manager) == (1, 1, 1, 1)


@pytest.mark.asyncio
async def test_native_decimal_text_storage_and_round_trip_are_exact(journal):
    manager, service, clock = journal
    price = "99999999999999999999.999999999999999999"
    quantity = "0.000000000000000001"
    await service.append(command(fill=dict(price=price, signed_quantity=quantity)))
    async with manager.session() as session:
        row = (
            await session.execute(
                text(
                    "SELECT typeof(price),price,typeof(signed_quantity),signed_quantity "
                    "FROM execution_fill_facts"
                )
            )
        ).one()
        assert row == ("text", price, "text", quantity)
    fact = (await service.list_fills("a", as_of=clock[0]))[0]
    assert fact.fill.price == Decimal(price) and fact.fill.signed_quantity == Decimal(quantity)


@pytest.mark.asyncio
async def test_historical_pagination_uses_known_clock_and_fixed_cutoff(journal):
    manager, service, clock = journal
    cutoff = clock[0]
    for i in range(3):
        await service.append(command(fill=dict(fill_id=str(i))))
    assert await service.list_fills("a", as_of=T) == ()
    first = await service.list_fills("a", as_of=cutoff, limit=1)
    clock[0] += timedelta(seconds=1)
    await service.append(command(fill=dict(fill_id="backfill")))
    remaining = await service.list_fills(
        "a", as_of=cutoff, after=(first[0].known_at, first[0].fact_id)
    )
    assert len(remaining) == 2 and first[0].fact_id not in {x.fact_id for x in remaining}
    assert len(await service.list_fills("a", as_of=clock[0])) == 4
    assert await counts(manager) == (4, 4, 1, 4)


@pytest.mark.asyncio
async def test_actual_fact_adapts_to_kernel_without_rewriting_first_knowledge(journal):
    _, service, clock = journal
    await service.append(command())
    stored = (await service.list_fills("a", as_of=clock[0]))[0]
    execution = Execution(
        **stored.fill.model_dump(), spec_id=stored.specification.spec_id, known_at=stored.known_at
    )
    terms = InstrumentTerms(**stored.specification.model_dump())
    basis = OpeningBasis(
        "opening:flat", "a", "spec1", T - timedelta(seconds=1), T - timedelta(seconds=1), ()
    )
    old = replay_position(terms, basis, (execution,), as_of=T, method="FIFO")
    current = replay_position(terms, basis, (execution,), as_of=clock[0], method="FIFO")
    assert old.fill_keys == () and len(current.fill_keys) == 1
    assert current.signed_quantity.decimal == "1" and current.unrealized_gross is None


@pytest.mark.parametrize(
    "fill_changes",
    [
        dict(price=1.25),
        dict(price=True),
        dict(signed_quantity="1e-19"),
        dict(executed_at="2026-10-24T00:00:00"),
        dict(known_at=T.isoformat()),
        dict(order_at_timestamp=True),
    ],
)
def test_import_dto_rejects_precision_float_clock_and_extra_fields(fill_changes):
    with pytest.raises(ValidationError):
        command(fill=fill_changes)


@pytest.mark.asyncio
async def test_database_unique_identity_cannot_be_bypassed_with_a_new_fact_id(journal):
    manager, service, _ = journal
    await service.append(command())
    async with manager.session() as session:
        row = await session.scalar(select(FillFact))
        copied = {column.name: getattr(row, column.name) for column in FillFact.__table__.columns}
        copied["fact_id"] = "different-fact-id"
        copied.pop("sequence")
    with pytest.raises(IntegrityError, match="UNIQUE constraint failed"):
        async with manager.writer_session() as session:
            session.add(FillFact(**copied))
    assert await counts(manager) == (1, 1, 1, 1)


@pytest.mark.asyncio
async def test_unknown_instrument_future_execution_and_regressed_clock_publish_nothing(journal):
    manager, service, clock = journal
    with pytest.raises(ValueError, match="instrument_unavailable"):
        await service.append(command(specification=dict(instrument_id="missing")))
    with pytest.raises(ValueError, match="execution_in_future"):
        await service.append(
            command(fill=dict(executed_at=(clock[0] + timedelta(seconds=1)).isoformat()))
        )
    assert await counts(manager) == (0, 0, 0, 0)
    await service.append(command())
    clock[0] -= timedelta(seconds=1)
    with pytest.raises(ValueError, match="ingestion_clock_regressed"):
        await service.append(command())
    assert await counts(manager) == (1, 1, 1, 1)


@pytest.mark.asyncio
async def test_typed_column_tampering_is_detected_at_read_boundary(journal):
    manager, service, clock = journal
    await service.append(command())
    # This deliberately damages only the current test's empty fixture database.
    async with manager.writer_session() as session:
        await session.execute(text("DROP TRIGGER execution_fill_facts_no_update"))
        await session.execute(text("UPDATE execution_fill_facts SET price='101'"))
    with pytest.raises(ValueError, match="persisted_fact_corrupt"):
        await service.list_fills("a", as_of=clock[0])
