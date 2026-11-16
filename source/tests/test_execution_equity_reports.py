"""Immutable publication from real journals, atomic writer and frozen replay."""

import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import OperationalError
from test_execution_equity import EVIDENCE, cash, number
from test_execution_equity_reader import seed
from test_execution_report_journal import basis_journal as basis_journal_fixture
from test_execution_report_journal import journal as input_journal_fixture

from app.core import execution_equity_report_schema as schema
from app.db.models.execution_equity_reports import (
    EquityReportAmount,
    EquityReportFact,
    EquityReportImport,
)
from app.schemas.execution_cash import CashImport
from app.schemas.execution_equity_reports import EquityReportPublication
from app.services import execution_equity_reports as reports_module
from app.services.execution_equity_reader import equity_period_view
from app.services.execution_equity_reports import EquityReportService

basis_journal = basis_journal_fixture
input_journal = input_journal_fixture
pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def journal(input_journal):
    manager, _, _, _ = input_journal
    path = manager._engine.url.database
    await manager.disconnect()
    assert schema.migrate(path, apply=True)["status"] == "ready"
    await manager.connect()
    return input_journal


async def publication(journal):
    manager, _, clock, _ = journal
    reader, selection, cash_service, _ = await seed(journal)
    service = EquityReportService(manager, "t", actor_id="publisher", clock=lambda: clock[0])
    command = EquityReportPublication(
        request_id=uuid4(), client_report_id="account-period", selection=selection
    )
    return service, command, reader, cash_service


async def counts(manager):
    async with manager.session() as session:
        return tuple(
            [
                await session.scalar(select(func.count()).select_from(table))
                for table in (EquityReportFact, EquityReportAmount, EquityReportImport)
            ]
        )


async def test_real_publication_receipt_exact_values_and_replay(journal, caplog):
    manager, _, clock, _ = journal
    service, command, reader, _ = await publication(journal)
    with caplog.at_level("INFO"):
        receipt = await service.publish(command)
    assert receipt.status == "created" and receipt.published_at == receipt.accepted_at == clock[0]
    report = await service.get(receipt.report_id)
    assert report.result == equity_period_view(await reader.evaluate(command.selection))
    assert report.result.period_pnl.numerator == "0" and report.result.equity.decimal == "1500"
    assert report.recorded_by == "publisher" and report.origin_request_id == command.request_id
    assert report.publication_status == "published"
    replay = await service.replay(report.report_id)
    assert (
        replay.reproduced
        and replay.result == report.result
        and replay.result_hash == report.result_hash
    )
    assert await service.receipt(command.request_id) == receipt
    assert "equity report publication: status=created" in caplog.text
    async with manager.session() as session:
        row = (
            await session.execute(
                text(
                    "SELECT numerator,denominator,typeof(numerator),typeof(denominator) "
                    "FROM execution_equity_report_amounts WHERE amount_path='/period_pnl'"
                )
            )
        ).one()
    assert row == ("0", "1", "text", "text")


async def test_retry_returns_original_receipt_and_new_request_duplicate_does_not_recompute(journal):
    _, _, clock, _ = journal
    service, command, reader, ledger = await publication(journal)
    first = await service.publish(command)
    before = await service.get(first.report_id)
    # A later registration can have the same coarse clock in an imported test.
    # The current preview changes, but the original published input set cannot.
    await ledger.append(
        CashImport(
            request_id=uuid4(),
            event=cash("later-registration", amount="100").event,
            evidence=EVIDENCE,
        )
    )
    assert number((await reader.evaluate(command.selection)).period_pnl) == -100
    clock[0] += timedelta(seconds=1)
    assert await service.publish(command) == first
    repeated = command.model_copy(update=dict(request_id=uuid4()))
    duplicate = await service.publish(repeated)
    assert duplicate.status == "duplicate" and duplicate.report_id == first.report_id
    assert duplicate.published_at == first.published_at and duplicate.accepted_at == clock[0]
    assert await service.get(first.report_id) == before
    assert (await service.replay(first.report_id)).result == before.result


async def test_report_name_and_request_ids_are_immutable_separately(journal):
    service, command, _, _ = await publication(journal)
    first = await service.publish(command)
    with pytest.raises(ValueError, match="request_conflict"):
        await service.publish(command.model_copy(update=dict(client_report_id="other")))
    changed = command.selection.model_copy(update=dict(maximum_quote_age_seconds=60))
    conflict = await service.publish(
        command.model_copy(update=dict(request_id=uuid4(), selection=changed))
    )
    assert conflict.status == "conflict" and conflict.report_id == first.report_id
    assert (await service.get(first.report_id)).selection == command.selection


async def test_concurrent_idempotent_publish_is_one_full_transaction(journal):
    service, command, _, _ = await publication(journal)
    receipts = await asyncio.gather(*(service.publish(command) for _ in range(6)))
    assert all(value == receipts[0] for value in receipts)
    count, amounts, imports = await counts(journal[0])
    assert count == imports == 1 and amounts > 0


async def test_failed_import_insert_rolls_back_report_and_amount_children(journal):
    manager = journal[0]
    service, command, _, _ = await publication(journal)

    def fail(_conn, _cursor, statement, *_):
        if statement.startswith("INSERT INTO execution_equity_report_imports"):
            raise OperationalError(statement, {}, RuntimeError("injected publication failure"))

    event.listen(manager._engine.sync_engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(OperationalError):
            await service.publish(command)
    finally:
        event.remove(manager._engine.sync_engine, "before_cursor_execute", fail)
    assert await counts(manager) == (0, 0, 0)
    assert (await service.publish(command)).status == "created"


async def test_capsule_budget_is_an_explicit_whole_failure(journal, monkeypatch):
    service, command, _, _ = await publication(journal)
    monkeypatch.setattr(reports_module, "MAX_CAPSULE_BYTES", 1)
    with pytest.raises(ValueError, match="capsule_budget_exceeded"):
        await service.publish(command)
    assert await counts(journal[0]) == (0, 0, 0)


async def test_replay_never_fetches_current_account_data(journal, monkeypatch):
    service, command, _, _ = await publication(journal)
    receipt = await service.publish(command)

    async def forbidden(*_args, **_kwargs):
        raise AssertionError("replay must use captured input facts")

    monkeypatch.setattr(reports_module.ReportedEquityReader, "capture", forbidden)
    assert (await service.replay(receipt.report_id)).reproduced


async def test_partial_result_is_published_as_unknown_not_zero(journal):
    service, command, _, _ = await publication(journal)
    selected = command.selection.model_copy(update=dict(coverage_fact_ids=()))
    receipt = await service.publish(command.model_copy(update=dict(selection=selected)))
    report = await service.get(receipt.report_id)
    assert report.result.period_pnl is report.result.external_net_flow is None
    assert report.result.equity.decimal == "1500" and report.result.issues
    assert (await service.replay(receipt.report_id)).reproduced


async def test_tenant_isolation_and_clock_regression(journal):
    manager, _, clock, _ = journal
    service, command, _, _ = await publication(journal)
    receipt = await service.publish(command)
    foreign = EquityReportService(manager, "other", actor_id="other", clock=lambda: clock[0])
    with pytest.raises(ValueError, match="report_unavailable"):
        await foreign.get(receipt.report_id)
    with pytest.raises(ValueError, match="receipt_unavailable"):
        await foreign.receipt(command.request_id)
    clock[0] -= timedelta(seconds=1)
    with pytest.raises(ValueError, match="clock_regressed"):
        await service.publish(command.model_copy(update=dict(request_id=uuid4())))


@pytest.mark.parametrize("operation", ["UPDATE", "DELETE"])
async def test_every_report_table_is_append_only(journal, operation):
    from sqlalchemy.exc import IntegrityError

    service, command, _, _ = await publication(journal)
    await service.publish(command)
    async with journal[0].session() as session:
        for table in schema.resource()["tables"]:
            sql = (
                f"DELETE FROM {table}"
                if operation == "DELETE"
                else f"UPDATE {table} SET rowid=rowid"
            )
            with pytest.raises(IntegrityError, match="append_only"):
                async with session.begin_nested():
                    await session.execute(text(sql))


@pytest.mark.parametrize("corruption", ["amount", "result", "capture", "origin", "receipt"])
async def test_data_corruption_is_detected_even_with_the_schema_restored(journal, corruption):
    service, command, _, _ = await publication(journal)
    receipt = await service.publish(command)
    resource = schema.resource()
    table = (
        "execution_equity_report_amounts"
        if corruption == "amount"
        else "execution_equity_report_imports"
        if corruption == "receipt"
        else "execution_equity_report_facts"
    )
    trigger = table + "_no_update"
    # Only this owned synthetic DB is deliberately corrupted. Restore its exact
    # trigger before reading, so this checks DATA integrity rather than DDL drift.
    async with journal[0].writer_session() as session:
        await session.execute(text("DROP TRIGGER " + trigger))
        statement = {
            "amount": (
                "UPDATE execution_equity_report_amounts SET numerator='999' "
                "WHERE amount_path='/period_pnl'"
            ),
            "result": "UPDATE execution_equity_report_facts SET result_hash='" + "f" * 64 + "'",
            "capture": "UPDATE execution_equity_report_facts SET input_hash='" + "f" * 64 + "'",
            "origin": (
                "UPDATE execution_equity_report_facts SET "
                "origin_request_id='00000000-0000-4000-8000-000000000000'"
            ),
            "receipt": "UPDATE execution_equity_report_imports SET recorded_by='forged'",
        }[corruption]
        await session.execute(text(statement))
        await session.execute(text(resource["triggers"][trigger]))
    with pytest.raises(ValueError, match="persisted|origin"):
        await service.get(receipt.report_id)


async def test_replay_refuses_a_changed_calculation_instead_of_updating_old_result(
    journal, monkeypatch
):
    from dataclasses import replace
    from fractions import Fraction

    from app.domain.execution.positions import ExactAmount

    service, command, _, _ = await publication(journal)
    receipt = await service.publish(command)
    original = reports_module.calculate_capture
    monkeypatch.setattr(
        reports_module,
        "calculate_capture",
        lambda capture: replace(
            original(capture),
            period_pnl=ExactAmount.of(Fraction(1)),
        ),
    )
    with pytest.raises(ValueError, match="replay_result_mismatch"):
        await service.replay(receipt.report_id)
    assert (await service.get(receipt.report_id)).result.period_pnl.decimal == "0"
