"""Owned SQLite transactions with synthetic assertions only."""

import asyncio
import logging
from datetime import timedelta
from decimal import Decimal, Inexact, localcontext
from fractions import Fraction
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from test_execution_basis_contracts import NOW, command, coverage, position, wallet

from app.core import execution_basis_schema as schema
from app.core import execution_schema, sqlite_migrations
from app.core.config import settings
from app.core.db import DatabaseManager
from app.db.models.account import Account
from app.db.models.core_entities import Tenant
from app.db.models.execution import SpecificationFact
from app.db.models.execution_basis import (
    BasisEvidence,
    BasisFact,
    BasisImportRecord,
    PositionLot,
    WalletBalance,
)
from app.db.models.instrument import Instrument
from app.domain.execution.contracts import Execution, InstrumentTerms
from app.domain.execution.positions import replay_position
from app.schemas.execution_basis import BasisImport
from app.services.execution_basis import BasisJournalService
from app.services.execution_basis_coverage import assess_selected_coverage

pytestmark = pytest.mark.asyncio
KEY = b"synthetic-basis-cursor-key-not-a-secret"
TABLES = (BasisFact, WalletBalance, PositionLot, BasisEvidence, BasisImportRecord)


@pytest_asyncio.fixture
async def journal(tmp_path, monkeypatch):
    path = tmp_path / "basis.db"
    sqlite_migrations.migrate(path, initialize=True, apply=True)
    assert execution_schema.migrate(path, apply=True)["status"] == "ready"
    assert schema.migrate(path, apply=True)["status"] == "ready"
    monkeypatch.setattr(settings, "database_url", f"sqlite+aiosqlite:///{path}")
    manager = DatabaseManager()
    await manager.connect()
    async with manager.writer_session() as session:
        session.add_all(
            [Tenant(tenant_id="t", name="synthetic"), Tenant(tenant_id="other", name="other")]
        )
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
                instrument_id="btc-usdt-perp",
                venue="test",
                symbol="BTCUSDT",
                asset_class="PERP",
                base_ccy="BTC",
                quote_ccy="USDT",
                settle_ccy="USDT",
                tick_size=Decimal("0.1"),
                lot_size=Decimal("0.001"),
                contract_multiplier=Decimal("0.01"),
            )
        )
    clock = [NOW + timedelta(days=2)]
    service = BasisJournalService(
        manager, "t", actor_id="actor", cursor_key=KEY, clock=lambda: clock[0]
    )
    try:
        yield manager, service, clock
    finally:
        await manager.disconnect()


async def counts(manager):
    async with manager.session() as session:
        return tuple(
            [await session.scalar(select(func.count()).select_from(table)) for table in TABLES]
        )


async def test_wallet_exactness_and_original_retry_clock_actor(journal):
    manager, service, clock = journal
    request = command(
        wallet(
            balances=[
                dict(currency="USDT", amount="100.123456789012345678"),
                dict(currency="BTC", amount="-0.000000000000000001"),
            ]
        )
    )
    with localcontext() as context:
        context.prec = 3
        context.traps[Inexact] = True
        first = await service.append(request)
        saved = await service.get(first.fact_id)
    assert first.status == "created"
    assert [(item.currency, item.amount) for item in saved.fact.balances] == [
        ("BTC", Decimal("-0.000000000000000001")),
        ("USDT", Decimal("100.123456789012345678")),
    ]
    assert saved.known_at == first.accepted_at == clock[0]
    clock[0] += timedelta(hours=1)
    other_actor = BasisJournalService(
        manager, "t", actor_id="another", cursor_key=KEY, clock=lambda: clock[0]
    )
    assert await other_actor.append(request) == first == await service.receipt(request.request_id)
    assert await counts(manager) == (1, 2, 0, 1, 1)
    async with manager.session() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT currency,amount,typeof(amount) FROM "
                    "execution_basis_wallet_balances ORDER BY currency"
                )
            )
        ).all()
    assert rows == [
        ("BTC", "-0.000000000000000001", "text"),
        ("USDT", "100.123456789012345678", "text"),
    ]


async def test_reordered_currencies_deduplicate_but_fifo_order_is_economic(journal):
    manager, service, _ = journal
    items = [dict(currency="USDT", amount="3"), dict(currency="BTC", amount="1")]
    first = await service.append(command(wallet(balances=items)))
    repeated = await service.append(command(wallet(balances=items[::-1])))
    assert repeated.status == "duplicate" and repeated.fact_id == first.fact_id
    initial = command(position())
    original = await service.append(initial)
    reversed_lots = command(position(lots=list(reversed(position()["lots"]))))
    conflict = await service.append(reversed_lots)
    assert conflict.status == "conflict" and conflict.error_code == "basis_identity_conflict"
    assert (await service.get(original.fact_id)).fact.lots[0].lot_id == "z-first"
    assert await counts(manager) == (2, 2, 2, 2, 4)


async def test_position_reconnect_and_cost_methods_use_exact_saved_basis(journal):
    manager, service, clock = journal
    result = await service.append(command(position()))
    await manager.disconnect()
    await manager.connect()
    saved = await service.get(result.fact_id)
    terms = InstrumentTerms(**saved.fact.specification.model_dump())
    opening = saved.fact.domain(saved.known_at)
    fills = (
        Execution(
            "synthetic",
            "a",
            "close",
            terms.spec_id,
            NOW + timedelta(hours=1),
            clock[0],
            Decimal(-1),
            Decimal(82000),
        ),
    )
    for method, expected in (("FIFO", Fraction(20)), ("AVG_COST", Fraction(40, 3))):
        state = replay_position(
            terms,
            opening,
            fills,
            as_of=NOW + timedelta(hours=2),
            known_as_of=clock[0],
            method=method,
        )
        assert (
            Fraction(state.realized_gross.numerator, state.realized_gross.denominator) == expected
        )
        assert state.formula_version and state.unrealized_gross is None


async def test_smallest_storable_lot_quantity_and_price_stay_decimal_text(journal):
    manager, service, _ = journal
    value = "0.000000000000000001"
    result = await service.append(
        command(position(lots=[dict(lot_id="tiny", signed_quantity=value, entry_price=value)]))
    )
    saved = await service.get(result.fact_id)
    assert saved.fact.lots[0].signed_quantity == saved.fact.lots[0].entry_price == Decimal(value)
    async with manager.session() as session:
        row = (
            await session.execute(
                text(
                    "SELECT "
                    "signed_quantity,entry_price,typeof(signed_quantity),typeof(entry_price) "
                    "FROM execution_basis_position_lots"
                )
            )
        ).one()
    assert row == (value, value, "text", "text")


async def test_explicit_flat_and_empty_wallet_do_not_replace_missing_basis(journal):
    _, service, _ = journal
    flat = await service.append(command(position(lots=[])))
    empty = await service.append(command(wallet()))
    assert (await service.get(flat.fact_id)).fact.lots == ()
    assert (await service.get(empty.fact_id)).fact.complete_currency_set is True
    with pytest.raises(ValueError, match="basis_fact_unavailable"):
        await service.get("missing")


async def test_new_evidence_is_retained_without_changing_fact(journal):
    manager, service, clock = journal
    request = command(wallet())
    first = await service.append(request)
    values = request.model_dump(mode="json")
    values.update(
        request_id=str(uuid4()),
        evidence=dict(document_sha256="b" * 64, row_reference="new-export:5"),
    )
    clock[0] += timedelta(seconds=1)
    repeated = await service.append(BasisImport.model_validate(values))
    assert repeated.status == "duplicate" and repeated.fact_known_at == first.accepted_at
    assert repeated.accepted_at == clock[0]
    assert await counts(manager) == (1, 0, 0, 2, 2)


async def test_identity_conflict_adds_only_receipt_not_new_spec_or_evidence(journal):
    manager, service, _ = journal
    original = await service.append(command(position()))
    terms = dict(position()["specification"], spec_id="new-unused-spec")
    changed = await service.append(command(position(specification=terms)))
    assert changed.status == "conflict" and changed.fact_id == original.fact_id
    assert await counts(manager) == (1, 0, 2, 1, 2)
    async with manager.session() as session:
        assert await session.scalar(select(func.count()).select_from(SpecificationFact)) == 1


async def test_spec_conflict_for_new_basis_has_no_partial_fact(journal):
    manager, service, _ = journal
    await service.append(command(position()))
    changed = command(
        position(
            basis_id="another", specification=dict(position()["specification"], multiplier="0.02")
        )
    )
    receipt = await service.append(changed)
    assert receipt.status == "conflict" and receipt.fact_id is None
    assert receipt.error_code == "basis_spec_identity_conflict"
    assert await counts(manager) == (1, 0, 2, 1, 2)
    assert await service.receipt(changed.request_id) == receipt


async def test_tenant_and_account_lookup_do_not_return_foreign_facts(journal):
    manager, service, clock = journal
    first = await service.append(command(wallet()))
    foreign = BasisJournalService(
        manager, "other", actor_id="other", cursor_key=KEY, clock=lambda: clock[0]
    )
    for operation in (
        foreign.get(first.fact_id),
        foreign.page("a"),
        service.page("foreign"),
        service.append(command(wallet(account_id="foreign"))),
    ):
        with pytest.raises(ValueError, match="unavailable"):
            await operation


@pytest.mark.parametrize("factory", [wallet, position, coverage])
async def test_future_facts_are_rejected_before_writes(journal, factory):
    manager, service, clock = journal
    values = factory()
    values["through_inclusive" if factory is coverage else "effective_at"] = clock[0] + timedelta(
        seconds=1
    )
    with pytest.raises(ValueError, match="basis_fact_in_future"):
        await service.append(command(values))
    assert await counts(manager) == (0, 0, 0, 0, 0)


async def test_regressed_clock_is_rejected_but_exact_old_retry_stays_original(journal):
    manager, service, clock = journal
    request = command(wallet())
    first = await service.append(request)
    clock[0] -= timedelta(hours=1)
    with pytest.raises(ValueError, match="clock_regressed"):
        await service.append(command(wallet()))
    assert await service.append(request) == first
    assert await counts(manager) == (1, 0, 0, 1, 1)


async def test_shared_spec_knowledge_cannot_be_backdated_via_another_account(journal):
    _, service, clock = journal
    await service.append(command(position()))
    clock[0] -= timedelta(hours=1)
    with pytest.raises(ValueError, match="clock_regressed"):
        await service.append(command(position(account_id="b")))


async def test_same_identity_concurrent_requests_have_one_fact_and_all_receipts(journal):
    manager, service, _ = journal
    results = await asyncio.gather(*(service.append(command(wallet())) for _ in range(8)))
    assert sum(result.status == "created" for result in results) == 1
    assert sum(result.status == "duplicate" for result in results) == 7
    assert len({result.fact_id for result in results}) == 1
    assert await counts(manager) == (1, 0, 0, 1, 8)


async def test_operational_error_rolls_back_spec_children_evidence_receipt(journal, caplog):
    manager, service, _ = journal

    def fail(_, __, statement, ___, ____, _____):
        if statement.startswith("INSERT INTO execution_basis_imports"):
            raise OperationalError(statement, {}, RuntimeError("synthetic write failure"))

    caplog.set_level(logging.INFO, logger="app.services.execution_basis")
    event.listen(manager.engine.sync_engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(OperationalError):
            await service.append(command(position()))
    finally:
        event.remove(manager.engine.sync_engine, "before_cursor_execute", fail)
    assert await counts(manager) == (0, 0, 0, 0, 0)
    async with manager.session() as session:
        assert await session.scalar(select(func.count()).select_from(SpecificationFact)) == 0
    assert not any("basis fact published" in record.message for record in caplog.records)
    assert (await service.append(command(position()))).status == "created"
    assert sum("basis fact published" in record.message for record in caplog.records) == 1


async def test_coverage_that_extends_past_report_cutoff_is_still_visible(journal):
    _, service, clock = journal
    await service.append(command(position()))
    result = await service.append(command(coverage()))
    page = await service.page("a", as_of=NOW + timedelta(hours=10), known_as_of=clock[0])
    selected = [row for row in page.items if row.fact_id == result.fact_id]
    assert len(selected) == 1
    assessment = assess_selected_coverage(
        selected,
        account_id="a",
        stream="FILLS",
        scope_id="btc-linear-v1",
        required_sources=("synthetic",),
        from_exclusive=NOW,
        through_inclusive=NOW + timedelta(hours=10),
        known_as_of=clock[0],
    )
    assert assessment.declarations_cover_interval
    assert assessment.source_validation == "importer_asserted"


async def test_coverage_cannot_create_unknown_instrument_spec(journal):
    manager, service, _ = journal
    with pytest.raises(ValueError, match="coverage_spec_unavailable"):
        await service.append(command(coverage()))
    assert await counts(manager) == (0, 0, 0, 0, 0)


@pytest.mark.parametrize(
    "table,column",
    [
        ("execution_basis_facts", "fact_id"),
        ("execution_basis_wallet_balances", "currency"),
        ("execution_basis_position_lots", "lot_id"),
        ("execution_basis_evidence", "fact_id"),
        ("execution_basis_imports", "request_id"),
        ("execution_basis_schema_migrations", "version"),
    ],
)
@pytest.mark.parametrize("operation", ["UPDATE", "DELETE"])
async def test_all_persisted_basis_and_receipt_tables_are_append_only(
    journal, table, column, operation
):
    manager, service, _ = journal
    await service.append(command(wallet(balances=[dict(currency="USDT", amount="1")])))
    await service.append(command(position()))
    statement = (
        f"UPDATE {table} SET {column}={column}" if operation == "UPDATE" else f"DELETE FROM {table}"
    )
    with pytest.raises(IntegrityError, match="execution_basis_append_only"):
        async with manager.writer_session() as session:
            await session.execute(text(statement))
    assert await counts(manager) == (2, 1, 2, 2, 2)
