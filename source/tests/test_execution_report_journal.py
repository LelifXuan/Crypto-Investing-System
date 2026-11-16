"""Synthetic prerequisites across real owned SQLite writer transactions."""

import asyncio
import logging
from datetime import timedelta
from decimal import Decimal, Inexact, localcontext
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from test_execution_basis_contracts import command as basis_command
from test_execution_basis_contracts import position, wallet
from test_execution_basis_journal import journal as basis_journal_fixture
from test_execution_report_contracts import EVIDENCE, NOW, command, declaration, fx

from app.core import execution_cash_schema
from app.core import execution_report_schema as schema
from app.db.models.execution_report_inputs import (
    ReportInputAmount,
    ReportInputEvidence,
    ReportInputFact,
    ReportInputImportRecord,
)
from app.schemas.execution_cash import CashImport
from app.services.execution_cash import CashJournalService
from app.services.execution_report_inputs import ReportInputJournalService, report_valuation_input

basis_journal = basis_journal_fixture
KEY = b"synthetic-report-input-cursor-key-32"
TABLES = (ReportInputFact, ReportInputAmount, ReportInputEvidence, ReportInputImportRecord)
pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def journal(basis_journal):
    manager, basis, clock = basis_journal
    path = manager._engine.url.database
    await manager.disconnect()
    assert execution_cash_schema.migrate(path, apply=True)["status"] == "ready"
    assert schema.migrate(path, apply=True)["status"] == "ready"
    await manager.connect()
    clock[0] = NOW + timedelta(days=2)
    service = ReportInputJournalService(
        manager, "t", actor_id="actor", cursor_key=KEY, clock=lambda: clock[0]
    )
    return manager, service, clock, basis


async def counts(manager):
    async with manager.session() as session:
        return tuple(
            [await session.scalar(select(func.count()).select_from(model)) for model in TABLES]
        )


async def test_original_receipt_clock_actor_and_exact_native_quote(journal, caplog):
    manager, service, clock, _ = journal
    request = command(fx(reporting_units_per_native="0.999999999999999999"))
    with caplog.at_level(logging.INFO), localcontext() as context:
        context.prec = 3
        context.traps[Inexact] = True
        first = await service.append(request)
        saved = await service.get(first.fact_id)
    assert first.status == "created" and saved.known_at == clock[0]
    assert saved.fact.reporting_units_per_native == Decimal("0.999999999999999999")
    assert saved.origin_evidence == request.evidence
    quote = report_valuation_input(saved)
    assert quote.quote_id == saved.fact_id and quote.known_at == clock[0]
    assert quote.reporting_units_per_native == saved.fact.reporting_units_per_native
    assert "report input published: kind=FX_QUOTE status=created" in caplog.text
    clock[0] += timedelta(hours=1)
    other = ReportInputJournalService(
        manager, "t", actor_id="other", cursor_key=KEY, clock=lambda: clock[0]
    )
    assert await other.append(request) == first == await service.receipt(request.request_id)
    assert await counts(manager) == (1, 1, 1, 1)
    async with manager.session() as session:
        raw = (
            await session.execute(
                text("SELECT amount,typeof(amount) FROM execution_report_input_amounts")
            )
        ).one()
    assert raw == ("0.999999999999999999", "text")


async def test_duplicate_new_evidence_and_conflict_do_not_overwrite_original(journal):
    manager, service, _, _ = journal
    first = await service.append(command())
    repeated = command(evidence={**EVIDENCE, "row_reference": "another"})
    assert (await service.append(repeated)).status == "duplicate"
    conflict = command(fx(reporting_units_per_native="1.1"))
    result = await service.append(conflict)
    assert result.status == "conflict" and result.fact_id == first.fact_id
    assert (await service.get(first.fact_id)).fact.reporting_units_per_native == Decimal("0.9999")
    assert await counts(manager) == (1, 1, 2, 3)
    changed_request = repeated.model_copy(update={"request_id": conflict.request_id})
    with pytest.raises(ValueError, match="request_identity_conflict"):
        await service.append(changed_request)


async def test_declaration_preserves_liabilities_and_referenced_wallet_scope(journal):
    manager, service, _, basis = journal
    stored_wallet = await basis.append(basis_command(wallet()))
    result = await service.append(command(declaration(stored_wallet.fact_id)))
    saved = await service.get(result.fact_id)
    assert saved.fact.declarations.wallet_semantics.liabilities[0].amount == Decimal("1e-18")
    with pytest.raises(ValueError, match="quote_kind_required"):
        report_valuation_input(saved)
    assert await counts(manager) == (1, 1, 1, 1)
    wrong = declaration(stored_wallet.fact_id, account_id="b", input_id="b")
    wrong["declarations"]["universe"].update(account_id="b", declaration_id="b")
    wrong["declarations"]["wallet_semantics"]["account_id"] = "b"
    with pytest.raises(ValueError, match="reference_unavailable"):
        await service.append(command(wrong))


async def test_mark_requires_existing_immutable_specification(journal):
    _, service, _, basis = journal
    fact = dict(
        kind="MARK_QUOTE",
        account_id="a",
        source="mark",
        input_id="m1",
        price_at=NOW,
        spec_id="missing",
        price="80000.123456789012345678",
    )
    with pytest.raises(ValueError, match="reference_unavailable"):
        await service.append(command(fact))
    request = basis_command(position())
    await basis.append(request)
    fact["spec_id"] = request.fact.specification.spec_id
    created = await service.append(command(fact))
    assert (await service.get(created.fact_id)).fact.price == Decimal(fact["price"])
    quote = report_valuation_input(await service.get(created.fact_id))
    assert quote.mark_id == created.fact_id and quote.known_at == created.fact_known_at


async def test_settlement_selection_keeps_explicit_classification_not_profit(journal):
    manager, service, clock, _ = journal
    cash = CashJournalService(
        manager, "t", actor_id="cash-actor", cursor_key=KEY, clock=lambda: clock[0]
    )
    request = CashImport.model_validate(
        dict(
            request_id=str(uuid4()),
            evidence=EVIDENCE,
            event=dict(
                source="venue",
                account_id="a",
                event_id="settlement",
                kind="SETTLEMENT",
                currency="USDT",
                wallet_delta="25",
                effective_at=NOW + timedelta(hours=1),
            ),
        )
    )
    row = await cash.append(request)
    selected = dict(
        selection_id="s1",
        account_id="a",
        source="assertion",
        from_exclusive=NOW,
        through_inclusive=NOW + timedelta(hours=2),
        groups=[
            dict(
                cash_fact_id=row.fact_id,
                mode="ATOMIC",
                components_complete=True,
                components=[],
                evidence=EVIDENCE,
                allocations=[
                    dict(
                        allocation_id="unresolved",
                        purpose="OTHER",
                        wallet_delta="25",
                        evidence=EVIDENCE,
                    )
                ],
            )
        ],
    )
    fact = dict(
        kind="SETTLEMENT_SELECTION",
        account_id="a",
        source="assertion",
        input_id="s1",
        selection=selected,
    )
    result = await service.append(command(fact))
    saved = await service.get(result.fact_id)
    assert saved.fact.selection.groups[0].allocations[0].purpose == "OTHER"
    assert "realized_pnl" not in saved.model_dump()
    selected["groups"][0]["cash_fact_id"] = "missing"
    fact["input_id"] = selected["selection_id"] = "s2"
    with pytest.raises(ValueError, match="reference_unavailable"):
        await service.append(command(fact))


async def test_concurrent_identical_requests_have_one_committed_fact(journal):
    manager, service, _, _ = journal
    request = command()
    values = await asyncio.gather(*(service.append(request) for _ in range(6)))
    assert all(value == values[0] for value in values)
    assert await counts(manager) == (1, 1, 1, 1)


async def test_mid_transaction_failure_rolls_back_all_rows_and_allows_retry(journal):
    manager, service, _, _ = journal
    request = command()

    def fail(_conn, _cursor, statement, *_):
        if statement.startswith("INSERT INTO execution_report_input_imports"):
            raise OperationalError(statement, {}, RuntimeError("injected failure"))

    event.listen(manager._engine.sync_engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(OperationalError):
            await service.append(request)
    finally:
        event.remove(manager._engine.sync_engine, "before_cursor_execute", fail)
    assert await counts(manager) == (0, 0, 0, 0)
    assert (await service.append(request)).status == "created"


@pytest.mark.parametrize("operation", ["UPDATE", "DELETE"])
async def test_fact_children_evidence_and_receipts_are_append_only(journal, operation):
    manager, service, _, _ = journal
    await service.append(command())
    for model in TABLES:
        statement = f"UPDATE {model.__tablename__} SET " + (
            "amount=amount" if model is ReportInputAmount else "known_at=known_at"
        )
        if operation == "DELETE":
            statement = "DELETE FROM " + model.__tablename__
        with pytest.raises(IntegrityError, match="append_only"):
            async with manager.writer_session() as session:
                await session.execute(text(statement))


async def test_sequence_fence_excludes_late_insert_at_same_known_time(journal):
    _, service, clock, _ = journal
    ids = []
    for index in range(3):
        ids.append((await service.append(command(fx(input_id=f"fx{index}")))).fact_id)
    first = await service.page("a", limit=1)
    assert first.next_cursor and first.items[0].fact_id == ids[0]
    await service.append(command(fx(input_id="late")))
    second = await service.page("a", limit=2, cursor=first.next_cursor)
    assert [row.fact_id for row in second.items] == ids[1:] and second.next_cursor is None
    before = await service.page("a", known_as_of=clock[0] - timedelta(microseconds=1))
    assert before.items == ()
    with pytest.raises(ValueError, match="cursor_scope_mismatch"):
        await service.page("b", cursor=first.next_cursor)


async def test_corrupted_numeric_child_never_reaches_read_result(journal):
    manager, service, _, _ = journal
    result = await service.append(command())
    async with manager.writer_session() as session:
        await session.execute(text("DROP TRIGGER execution_report_input_amounts_no_update"))
        await session.execute(text("UPDATE execution_report_input_amounts SET amount='1.1'"))
        await session.execute(
            text(schema.resource()["triggers"]["execution_report_input_amounts_no_update"])
        )
    with pytest.raises(ValueError, match="persisted_fact_corrupt"):
        await service.get(result.fact_id)


async def test_future_quote_and_regressed_server_clock_do_not_publish(journal):
    manager, service, clock, _ = journal
    with pytest.raises(ValueError, match="fact_in_future"):
        await service.append(command(fx(price_at=clock[0] + timedelta(seconds=1))))
    assert await counts(manager) == (0, 0, 0, 0)
    original = command()
    first = await service.append(original)
    clock[0] -= timedelta(seconds=1)
    assert await service.append(original) == first
    with pytest.raises(ValueError, match="ingestion_clock_regressed"):
        await service.append(command(fx(input_id="second")))
    assert await counts(manager) == (1, 1, 1, 1)


@pytest.mark.parametrize("limit", [0, 21, True, 1.5])
async def test_page_limit_is_strict_and_does_not_truncate_to_empty_success(journal, limit):
    _, service, _, _ = journal
    with pytest.raises(ValueError, match="page_limit_invalid"):
        await service.page("a", limit=limit)


async def test_missing_reference_rolls_back_whole_selection(journal):
    manager, service, _, _ = journal
    with pytest.raises(ValueError, match="reference_unavailable"):
        await service.append(command(declaration("missing-wallet")))
    assert await counts(manager) == (0, 0, 0, 0)


async def test_reference_batches_validate_every_row_and_do_not_accept_a_prefix(journal):
    manager, service, clock, _ = journal
    cash = CashJournalService(manager, "t", actor_id="cash", cursor_key=KEY, clock=lambda: clock[0])
    groups = []
    for index in range(211):
        request = CashImport.model_validate(
            dict(
                request_id=str(uuid4()),
                evidence=EVIDENCE,
                event=dict(
                    source="bulk",
                    account_id="a",
                    event_id=f"s{index}",
                    kind="SETTLEMENT",
                    currency="USDT",
                    wallet_delta="1",
                    effective_at=NOW + timedelta(hours=1),
                ),
            )
        )
        row = await cash.append(request)
        groups.append(
            dict(
                cash_fact_id=row.fact_id,
                mode="ATOMIC",
                components_complete=True,
                components=[],
                evidence=EVIDENCE,
                allocations=[
                    dict(
                        allocation_id=f"a{index}",
                        purpose="OTHER",
                        wallet_delta="1",
                        evidence=EVIDENCE,
                    )
                ],
            )
        )
    selected = dict(
        selection_id="bulk-selection",
        account_id="a",
        source="assertion",
        from_exclusive=NOW,
        through_inclusive=NOW + timedelta(hours=2),
        groups=groups,
    )
    fact = dict(
        kind="SETTLEMENT_SELECTION",
        account_id="a",
        source="assertion",
        input_id="bulk-selection",
        selection=selected,
    )
    result = await service.append(command(fact))
    assert len((await service.get(result.fact_id)).fact.selection.groups) == 211
    before = await counts(manager)
    # The missing reference occurs after the first 200-key query. A resource
    # boundary is never treated as a successful truncated import.
    groups[-1]["cash_fact_id"] = "zz-missing-after-first-batch"
    fact["input_id"] = selected["selection_id"] = "bulk-with-missing-tail"
    with pytest.raises(ValueError, match="reference_unavailable"):
        await service.append(command(fact))
    assert await counts(manager) == before
