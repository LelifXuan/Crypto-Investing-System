"""Small owned SQLite databases: append-only statements, not actual account PnL."""

import asyncio
import base64
import json
from datetime import timedelta, timezone
from decimal import Inexact, localcontext
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from test_okx_strategy_statement import KNOWN, document, parse

from app.core import execution_schema, execution_statement_schema, sqlite_migrations
from app.core.config import settings
from app.core.db import DatabaseManager
from app.db.base import Base
from app.db.models.account import Account
from app.db.models.core_entities import Tenant
from app.db.models.execution_statement import (
    StatementAccountBinding,
    StatementBase,
    StatementDocument,
    StatementImportRecord,
    StatementObservation,
)
from app.schemas.execution_statement import StatementBatchImport
from app.services.execution_statement import StatementJournalService

KEY = b"test-only-statement-cursor-signing-key"
TABLES = (StatementAccountBinding, StatementDocument, StatementObservation, StatementImportRecord)


def command(
    *, numbers=(3,), account="a", source=None, metadata=None, known_at=None, request_id=None
):
    original = parse(document())[0]
    rows = []
    for number in numbers:
        values = original.model_dump(mode="json")
        values["source_record_number"] = number
        if source:
            values["source_sha256"] = source
        if metadata:
            values["account_metadata_sha256"] = metadata
        if known_at:
            values["known_at"] = known_at.isoformat()
        rows.append(values)
    return StatementBatchImport.model_validate(
        dict(request_id=request_id or uuid4(), account_id=account, rows=rows)
    )


@pytest_asyncio.fixture
async def journal(tmp_path, monkeypatch):
    path = tmp_path / "statements.db"
    sqlite_migrations.migrate(path, initialize=True, apply=True)
    assert execution_schema.migrate(path, apply=True)["status"] == "ready"
    assert execution_statement_schema.migrate(path, apply=True)["status"] == "ready"
    monkeypatch.setattr(settings, "database_url", f"sqlite+aiosqlite:///{path}")
    manager = DatabaseManager()
    await manager.connect()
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
    clock = [KNOWN + timedelta(hours=1)]
    service = StatementJournalService(
        manager, "t", actor_id="u", cursor_key=KEY, clock=lambda: clock[0]
    )
    try:
        yield manager, service, clock
    finally:
        await manager.disconnect()


async def counts(manager):
    async with manager.session() as session:
        return tuple(
            [await session.scalar(select(func.count()).select_from(model)) for model in TABLES]
        )


@pytest.mark.asyncio
async def test_exact_retry_preserves_receipt_actor_payload_and_first_knowledge(journal):
    manager, service, clock = journal
    request = command(numbers=(3, 4))
    with localcontext() as context:
        context.prec = 2
        context.traps[Inexact] = True
        first = await service.append(request)
    later_service = StatementJournalService(
        manager, "t", actor_id="other-user", cursor_key=KEY, clock=lambda: clock[0]
    )
    clock[0] += timedelta(hours=1)
    assert await later_service.append(request) == first
    assert await later_service.get_receipt(request.request_id) == first
    assert first.created_count == 2 and first.duplicate_count == 0
    assert first.recorded_by == "u"
    page = await service.page("a")
    assert len(page.items) == 2  # Same order ID on different CSV rows is retained.
    observed = page.items[0]
    assert observed.row == request.rows[0] and observed.known_at == first.accepted_at
    assert observed.recorded_by == "u"
    async with manager.session() as session:
        stored = (
            await session.execute(
                text(
                    "SELECT typeof(quantity),quantity,typeof(fee),fee "
                    "FROM execution_statement_observations LIMIT 1"
                )
            )
        ).one()
    assert stored == ("text", "1.000000000000000001", "text", "-0.00002")
    assert await counts(manager) == (1, 1, 2, 1)


@pytest.mark.asyncio
async def test_reparse_clock_does_not_duplicate_row_or_replace_first_payload(journal):
    manager, service, clock = journal
    first_request = command()
    first = await service.append(first_request)
    clock[0] += timedelta(hours=2)
    again = await service.append(command(known_at=clock[0]))
    assert again.status == "duplicate" and again.fact_ids == first.fact_ids
    original = await service.get_observation(first.fact_ids[0])
    assert original.row.known_at == first_request.rows[0].known_at
    assert original.known_at == first.accepted_at
    assert await counts(manager) == (1, 1, 1, 2)


@pytest.mark.asyncio
async def test_later_row_conflict_keeps_entire_batch_out_of_observations(journal):
    manager, service, _ = journal
    first = await service.append(command(numbers=(4,)))
    values = command(numbers=(3, 4)).model_dump(mode="json")
    values["rows"][1]["fee_reported"] = "-0.01"
    request = StatementBatchImport.model_validate(values)
    result = await service.append(request)
    assert result.status == "conflict" and result.conflict_rows == (4,)
    assert result.created_count == result.duplicate_count == 0
    assert result.fact_ids == ()
    assert await service.get_receipt(request.request_id) == result
    assert await counts(manager) == (1, 1, 1, 2)
    assert (await service.get_observation(first.fact_ids[0])).row.fee_reported == command().rows[
        0
    ].fee_reported


@pytest.mark.asyncio
async def test_account_metadata_and_document_account_binding_cannot_drift(journal):
    manager, service, _ = journal
    await service.append(command())
    wrong_account = await service.append(command(account="b"))
    wrong_metadata = await service.append(command(source="f" * 64, metadata="e" * 64))
    assert wrong_account.status == wrong_metadata.status == "conflict"
    assert await counts(manager) == (1, 1, 1, 3)


@pytest.mark.asyncio
async def test_request_identity_change_does_not_replace_original_receipt(journal):
    manager, service, _ = journal
    request = command()
    original = await service.append(request)
    with pytest.raises(ValueError, match="statement_request_identity_conflict"):
        await service.append(command(numbers=(4,), request_id=request.request_id))
    assert await service.get_receipt(request.request_id) == original
    assert await counts(manager) == (1, 1, 1, 1)


@pytest.mark.asyncio
async def test_scope_isolation_applies_to_accounts_facts_and_receipts(journal):
    manager, service, clock = journal
    request = command()
    result = await service.append(request)
    outsider = StatementJournalService(
        manager, "other", actor_id="v", cursor_key=KEY, clock=lambda: clock[0]
    )
    with pytest.raises(ValueError, match="ledger_account_unavailable"):
        await service.append(command(account="foreign"))
    with pytest.raises(ValueError, match="statement_observation_unavailable"):
        await outsider.get_observation(result.fact_ids[0])
    with pytest.raises(ValueError, match="statement_receipt_unavailable"):
        await outsider.get_receipt(request.request_id)
    assert (await outsider.page("foreign")).items == ()
    other = await outsider.append(command(account="foreign"))
    assert other.fact_ids != result.fact_ids


@pytest.mark.asyncio
async def test_concurrent_retries_share_writer_gate_and_do_not_duplicate_rows(journal):
    manager, service, _ = journal
    results = await asyncio.gather(*(service.append(command(numbers=(3, 4))) for _ in range(8)))
    assert sum(result.created_count for result in results) == 2
    assert sum(result.duplicate_count for result in results) == 14
    assert await counts(manager) == (1, 1, 2, 8)


@pytest.mark.asyncio
async def test_operational_error_rolls_back_documents_rows_and_receipt_and_allows_retry(
    journal, caplog
):
    manager, service, _ = journal
    request = command(numbers=(3, 4))

    def fail_receipt(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO execution_statement_imports"):
            raise OperationalError(statement, parameters, Exception("injected failure"))

    event.listen(manager.engine.sync_engine, "before_cursor_execute", fail_receipt)
    caplog.set_level("INFO", logger="app.services.execution_statement")
    try:
        with pytest.raises(OperationalError):
            await service.append(request)
    finally:
        event.remove(manager.engine.sync_engine, "before_cursor_execute", fail_receipt)
    assert await counts(manager) == (0, 0, 0, 0)
    assert not any("statement batch published" in record.message for record in caplog.records)
    assert (await service.append(request)).created_count == 2


@pytest.mark.asyncio
async def test_declared_future_and_regressed_ingestion_clocks_are_rejected(journal):
    manager, service, clock = journal
    with pytest.raises(ValueError, match="declared_knowledge_in_future"):
        await service.append(command(known_at=clock[0] + timedelta(seconds=1)))
    first = await service.append(command())
    clock[0] -= timedelta(minutes=1)
    with pytest.raises(ValueError, match="ingestion_clock_regressed"):
        await service.append(command(numbers=(4,)))
    assert await counts(manager) == (1, 1, 1, 1)
    assert (await service.get_observation(first.fact_ids[0])).known_at == first.accepted_at


@pytest.mark.asyncio
async def test_frozen_cursor_excludes_later_rows_even_at_identical_knowledge_time(journal):
    _, service, _ = journal
    await service.append(command(numbers=(3, 4)))
    first = await service.page("a", limit=1)
    assert first.next_cursor
    await service.append(command(numbers=(5,)))
    second = await service.page("a", limit=1, cursor=first.next_cursor)
    assert [row.row.source_record_number for row in second.items] == [4]
    assert second.next_cursor is None
    assert len((await service.page("a")).items) == 3
    with pytest.raises(ValueError, match="cursor_scope_mismatch"):
        await service.page("b", cursor=first.next_cursor)
    body, signature = first.next_cursor.split(".")
    forged = json.loads(base64.urlsafe_b64decode(body))
    forged["fence_sequence"] += 1000
    bad = base64.urlsafe_b64encode(json.dumps(forged).encode()).decode() + "." + signature
    with pytest.raises(ValueError, match="cursor_invalid"):
        await service.page("a", cursor=bad)


@pytest.mark.asyncio
async def test_report_and_knowledge_cutoffs_are_independent(journal):
    _, service, clock = journal
    request = command()
    await service.append(request)
    assert not (
        await service.page("a", as_of=request.rows[0].observed_at - timedelta(seconds=1))
    ).items
    assert not (await service.page("a", known_as_of=clock[0] - timedelta(seconds=1))).items
    page = await service.page("a", as_of=request.rows[0].observed_at, known_as_of=clock[0])
    assert len(page.items) == 1 and page.as_of != page.known_as_of


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [0, 1001, True, 1.0])
async def test_invalid_page_limits_are_rejected(journal, limit):
    with pytest.raises(ValueError, match="page_limit_invalid"):
        await journal[1].page("a", limit=limit)


@pytest.mark.asyncio
async def test_non_utc_or_future_cutoffs_cannot_be_hidden_by_a_cursor(journal):
    _, service, clock = journal
    await service.append(command(numbers=(3, 4)))
    first = await service.page("a", limit=1)
    with pytest.raises(ValueError):
        await service.page(
            "a", cursor=first.next_cursor, as_of=clock[0].astimezone(timezone(timedelta(hours=1)))
        )
    with pytest.raises(ValueError, match="future_cutoff"):
        await service.page("a", known_as_of=clock[0] + timedelta(seconds=1))


@pytest.mark.asyncio
@pytest.mark.parametrize("table", [model.__tablename__ for model in TABLES])
@pytest.mark.parametrize("operation", ["UPDATE", "DELETE"])
async def test_all_statement_tables_reject_update_and_delete(journal, table, operation):
    manager, service, _ = journal
    await service.append(command())
    sql = (
        f"UPDATE {table} SET recorded_by='changed'"
        if operation == "UPDATE"
        else f"DELETE FROM {table}"
    )
    with pytest.raises(IntegrityError, match="execution_statements_append_only"):
        async with manager.writer_session() as session:
            await session.execute(text(sql))
    assert await counts(manager) == (1, 1, 1, 1)


def test_statement_tables_do_not_extend_the_automatic_application_schema():
    assert set(StatementBase.metadata.tables).isdisjoint(Base.metadata.tables)


@pytest.mark.asyncio
async def test_schema_drift_blocks_both_reads_and_writes_without_repair(journal):
    manager, service, _ = journal
    async with manager.writer_session() as session:
        await session.execute(text("DROP TRIGGER execution_statement_observations_no_update"))
    with pytest.raises(ValueError, match="statement_schema_drift"):
        await service.append(command())
    with pytest.raises(ValueError, match="statement_schema_drift"):
        await service.page("a")
    assert await counts(manager) == (0, 0, 0, 0)


@pytest.mark.asyncio
async def test_missing_statement_schema_is_not_an_empty_account(tmp_path, monkeypatch):
    path = tmp_path / "not-migrated.db"
    sqlite_migrations.migrate(path, initialize=True, apply=True)
    execution_schema.migrate(path, apply=True)
    monkeypatch.setattr(settings, "database_url", f"sqlite+aiosqlite:///{path}")
    manager = DatabaseManager()
    await manager.connect()
    service = StatementJournalService(manager, "t", actor_id="u", cursor_key=KEY)
    try:
        with pytest.raises(ValueError, match="statement_schema_uninitialized"):
            await service.page("a")
        with pytest.raises(ValueError, match="statement_schema_uninitialized"):
            await service.append(command())
    finally:
        await manager.disconnect()
