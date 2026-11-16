"""Owned candidate databases; never writes actual statement or user databases."""

import asyncio
import logging
from datetime import timedelta
from decimal import Decimal, Inexact, localcontext
from fractions import Fraction
from uuid import uuid4

import pytest
import pytest_asyncio
from pydantic import ValidationError
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from test_execution_journal import command as fill_command
from test_execution_statement_journal import journal as source_journal
from test_okx_strategy_statement import KNOWN

from app.core import execution_cash_schema as schema
from app.db.models.execution_cash import CashEvidence, CashFact, CashImportRecord
from app.db.models.instrument import Instrument
from app.domain.execution.cash import project_cash
from app.domain.execution.positions import ExactAmount
from app.schemas.execution_cash import CashImport
from app.services.execution_cash import CashJournalService
from app.services.execution_journal import FillJournalService

journal = source_journal
KEY = b"candidate-only-native-cash-cursor-key"


def command(**changes):
    values = dict(
        request_id=str(uuid4()),
        event=dict(
            source="explicit-ledger",
            account_id="a",
            event_id="native-1",
            kind="FEE",
            currency="USDT",
            wallet_delta="-0.123456789012345678",
            effective_at=KNOWN.isoformat(),
        ),
        evidence=dict(document_sha256="a" * 64, row_reference="3"),
    )
    values["event"].update(changes)
    return CashImport.model_validate(values)


@pytest_asyncio.fixture
async def cash(journal):
    manager, _, clock = journal
    path = manager._engine.url.database
    await manager.disconnect()
    assert schema.migrate(path, apply=True)["status"] == "ready"
    await manager.connect()
    service = CashJournalService(manager, "t", actor_id="u", cursor_key=KEY, clock=lambda: clock[0])
    return manager, service, clock


async def counts(manager):
    async with manager.session() as session:
        return tuple(
            [
                await session.scalar(select(func.count()).select_from(model))
                for model in (CashFact, CashEvidence, CashImportRecord)
            ]
        )


@pytest.mark.asyncio
async def test_signed_native_event_roundtrip_and_original_receipt(cash):
    manager, service, clock = cash
    request = command()
    with localcontext() as context:
        context.prec = 4
        context.traps[Inexact] = True
        receipt = await service.append(request)
        stored = await service.get(receipt.fact_id)
        assert stored.event == request.event
        assert stored.known_at == receipt.accepted_at
        assert stored.event.wallet_delta == Decimal("-0.123456789012345678")
    clock[0] += timedelta(hours=1)
    second = CashJournalService(
        manager, "t", actor_id="second", cursor_key=KEY, clock=lambda: clock[0]
    )
    assert await second.append(request) == receipt
    assert await second.receipt(request.request_id) == receipt
    assert receipt.recorded_by == "u"
    assert await counts(manager) == (1, 1, 1)
    async with manager.session() as session:
        assert (
            await session.scalar(text("SELECT typeof(wallet_delta) FROM execution_cash_facts"))
            == "text"
        )


@pytest.mark.asyncio
async def test_new_evidence_deduplicates_economics_and_retains_knowledge(cash):
    manager, service, clock = cash
    first = await service.append(command())
    clock[0] += timedelta(hours=1)
    request = command().model_dump(mode="json")
    request["evidence"] = dict(document_sha256="b" * 64, row_reference="91")
    duplicate = await service.append(CashImport.model_validate(request))
    assert duplicate.status == "duplicate" and duplicate.fact_known_at == first.fact_known_at
    assert duplicate.accepted_at > duplicate.fact_known_at
    assert (await service.get(first.fact_id)).known_at == first.fact_known_at
    assert await counts(manager) == (1, 2, 2)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change", [dict(wallet_delta="-1"), dict(kind="FUNDING"), dict(currency="BTC")]
)
async def test_economic_conflict_does_not_add_evidence_or_change_first_fact(cash, change):
    manager, service, _ = cash
    original = command()
    first = await service.append(original)
    changed = command(**change).model_dump(mode="json")
    changed["evidence"]["document_sha256"] = "c" * 64
    result = await service.append(CashImport.model_validate(changed))
    assert result.status == "conflict"
    assert await service.receipt(result.request_id) == result
    assert (await service.get(first.fact_id)).event == original.event
    assert await counts(manager) == (1, 1, 2)


@pytest.mark.asyncio
async def test_request_identity_cannot_be_reused_for_different_event(cash):
    manager, service, _ = cash
    first = command()
    await service.append(first)
    changed = command(event_id="other").model_dump(mode="json")
    changed["request_id"] = str(first.request_id)
    with pytest.raises(ValueError, match="cash_request_identity_conflict"):
        await service.append(CashImport.model_validate(changed))
    assert await counts(manager) == (1, 1, 1)


@pytest.mark.asyncio
async def test_concurrent_new_requests_publish_one_fact(cash):
    manager, service, _ = cash
    results = await asyncio.gather(*[service.append(command()) for _ in range(8)])
    assert sum(result.status == "created" for result in results) == 1
    assert sum(result.status == "duplicate" for result in results) == 7
    assert len({result.fact_id for result in results}) == 1
    assert await counts(manager) == (1, 1, 8)


@pytest.mark.asyncio
async def test_failed_receipt_rolls_back_fact_and_evidence_then_retry_succeeds(cash, caplog):
    manager, service, _ = cash
    request = command()

    def fail(_connection, _cursor, statement, parameters, _context, _many):
        if statement.startswith("INSERT INTO execution_cash_imports"):
            raise OperationalError(statement, parameters, Exception("injected"))

    event.listen(manager._engine.sync_engine, "before_cursor_execute", fail)
    with caplog.at_level(logging.INFO, logger="app.services.execution_cash"):
        try:
            with pytest.raises(OperationalError):
                await service.append(request)
        finally:
            event.remove(manager._engine.sync_engine, "before_cursor_execute", fail)
        assert not any("cash event published" in record.message for record in caplog.records)
        assert await counts(manager) == (0, 0, 0)
        assert (await service.append(request)).status == "created"
    assert await counts(manager) == (1, 1, 1)


@pytest.mark.asyncio
async def test_tenant_isolation_and_missing_reference(cash):
    manager, service, clock = cash
    receipt = await service.append(command())
    other = CashJournalService(
        manager, "other", actor_id="v", cursor_key=KEY, clock=lambda: clock[0]
    )
    with pytest.raises(ValueError, match="cash_fact_unavailable"):
        await other.get(receipt.fact_id)
    with pytest.raises(ValueError, match="cash_receipt_unavailable"):
        await other.receipt(receipt.request_id)
    with pytest.raises(ValueError, match="ledger_account_unavailable"):
        await other.append(command())
    with pytest.raises(ValueError, match="cash_fill_reference_unavailable"):
        await service.append(command(event_id="second", fill_fact_id="not-a-fill"))
    assert await counts(manager) == (1, 1, 1)


@pytest.mark.asyncio
async def test_future_and_regressed_server_clock_are_not_published(cash):
    manager, service, clock = cash
    with pytest.raises(ValueError, match="cash_event_in_future"):
        await service.append(command(effective_at=clock[0] + timedelta(hours=1)))
    await service.append(command())
    clock[0] -= timedelta(seconds=1)
    with pytest.raises(ValueError, match="cash_ingestion_clock_regressed"):
        await service.append(command(event_id="second"))
    assert await counts(manager) == (1, 1, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "table", ["execution_cash_facts", "execution_cash_evidence", "execution_cash_imports"]
)
@pytest.mark.parametrize("operation", ["UPDATE", "DELETE"])
async def test_all_cash_tables_are_append_only(cash, table, operation):
    manager, service, _ = cash
    await service.append(command())
    statement = (
        f"DELETE FROM {table}" if operation == "DELETE" else f"UPDATE {table} SET known_at=known_at"
    )
    with pytest.raises(IntegrityError, match="execution_cash_append_only"):
        async with manager.writer_session() as session:
            await session.execute(text(statement))
    assert await counts(manager) == (1, 1, 1)


@pytest.mark.asyncio
async def test_projection_keeps_native_fees_rebates_and_funding_distinct(cash):
    _, service, clock = cash
    inputs = [
        command(wallet_delta="-1"),
        command(event_id="rebate", wallet_delta="0.2"),
        command(event_id="funding", kind="FUNDING", wallet_delta="0.3"),
    ]
    stored = [await service.get((await service.append(item)).fact_id) for item in inputs]
    projected = project_cash(
        "a", [item.event.domain(item.known_at) for item in stored], as_of=clock[0]
    )
    native = projected.native[0]
    assert native.fee_expense == ExactAmount.of(Fraction("0.8"))
    assert native.funding_income == ExactAmount.of(Fraction("0.3"))
    assert native.known_wallet_change == ExactAmount.of(Fraction("-0.5"))
    assert native.balance_from_known_events is None and not native.balance_is_complete
    assert "native_wallet_only_no_account_equity_or_pnl" in projected.issues


@pytest.mark.parametrize(
    "bad", [dict(wallet_delta=0.1), dict(kind="TRANSFER"), dict(transfer_scope="EXTERNAL")]
)
def test_contract_rejects_ambiguous_or_inapplicable_inputs(bad):
    with pytest.raises(ValidationError):
        command(**bad)


@pytest.mark.asyncio
@pytest.mark.parametrize("association", ["valid", "other_account", "other_instrument"])
async def test_actual_fill_association_checks_account_and_instrument(cash, association):
    manager, service, clock = cash
    async with manager.writer_session() as session:
        for code, currency in (("btc", "BTC"), ("eth", "ETH")):
            session.add(
                Instrument(
                    instrument_id=code,
                    venue="test",
                    symbol=currency + "USDT",
                    asset_class="PERP",
                    base_ccy=currency,
                    quote_ccy="USDT",
                    settle_ccy="USDT",
                    tick_size=Decimal("0.1"),
                    lot_size=Decimal("0.001"),
                    contract_multiplier=Decimal("1"),
                )
            )
    fills = FillJournalService(manager, "t", actor_id="u", clock=lambda: clock[0])
    fill = await fills.append(
        fill_command(fill={"account_id": "b" if association == "other_account" else "a"})
    )
    request = command(
        fill_fact_id=fill.fact_id,
        instrument_id="eth" if association == "other_instrument" else "btc",
    )
    if association == "valid":
        receipt = await service.append(request)
        assert (await service.get(receipt.fact_id)).event.fill_fact_id == fill.fact_id
        assert await counts(manager) == (1, 1, 1)
    else:
        code = (
            "cash_fill_reference_unavailable"
            if association == "other_account"
            else "cash_fill_reference_mismatch"
        )
        with pytest.raises(ValueError, match=code):
            await service.append(request)
        assert await counts(manager) == (0, 0, 0)
