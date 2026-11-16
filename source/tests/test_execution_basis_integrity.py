"""Deliberate corruption affects synthetic owned rows, never retained facts."""

import json

import pytest
from sqlalchemy import text
from test_execution_basis_contracts import command, position, wallet
from test_execution_basis_journal import journal as journal_fixture

from app.core import execution_basis_schema as schema
from app.core import execution_schema
from app.core.execution_basis_readiness import basis_state
from app.db.models.execution import SpecificationFact

journal = journal_fixture
pytestmark = pytest.mark.asyncio


async def corrupt(manager, table, column, value):
    definitions = {**execution_schema.resource()["triggers"], **schema.resource()["triggers"]}
    matches = [
        (name, ddl) for name, ddl in definitions.items() if f"BEFORE UPDATE ON {table}" in ddl
    ]
    assert len(matches) == 1, (table, matches)
    name, ddl = matches[0]
    async with manager.writer_session() as session:
        await session.execute(text(f"DROP TRIGGER {name}"))
        await session.execute(text(f"UPDATE {table} SET {column}=:value"), {"value": value})
        await session.execute(text(ddl))
    # This fault must reach row validation, not pass merely because readiness
    # notices the deliberately removed trigger. Definitions are restored.
    async with manager.session() as session:
        assert await basis_state(session) == "ready"


@pytest.mark.parametrize(
    "column,value,error",
    [
        ("known_at", "2026-10-26 00:00:00.000000", "origin_provenance_corrupt"),
        ("recorded_by", "tampered-actor", "origin_provenance_corrupt"),
        ("source", "another-source", "persisted_fact_corrupt"),
        ("economic_hash", "0" * 64, "persisted_fact_corrupt"),
        ("origin_request_id", "missing-original-receipt", "origin_receipt_missing"),
    ],
)
async def test_parent_identity_actor_and_first_knowledge_are_checked_against_origin(
    journal, column, value, error
):
    manager, service, _ = journal
    result = await service.append(command(wallet()))
    await corrupt(manager, "execution_basis_facts", column, value)
    with pytest.raises(ValueError, match=error):
        await service.get(result.fact_id)


async def test_wallet_child_drift_does_not_change_reported_balance(journal):
    manager, service, _ = journal
    result = await service.append(command(wallet(balances=[dict(currency="USDT", amount="1")])))
    await corrupt(manager, "execution_basis_wallet_balances", "amount", "99")
    with pytest.raises(ValueError, match="children_corrupt"):
        await service.get(result.fact_id)


async def test_fifo_lot_price_drift_is_not_replayed(journal):
    manager, service, _ = journal
    result = await service.append(command(position()))
    await corrupt(manager, "execution_basis_position_lots", "entry_price", "1")
    with pytest.raises(ValueError, match="children_corrupt"):
        await service.get(result.fact_id)


@pytest.mark.parametrize(
    "column,value", [("known_at", "2026-10-26 00:00:00.000000"), ("recorded_by", "changed")]
)
async def test_original_source_evidence_clock_and_actor_are_checked(journal, column, value):
    manager, service, _ = journal
    result = await service.append(command(wallet()))
    await corrupt(manager, "execution_basis_evidence", column, value)
    with pytest.raises(ValueError, match="origin_provenance_corrupt"):
        await service.get(result.fact_id)


@pytest.mark.parametrize(
    "column,value",
    [("request_hash", "0" * 64), ("result_hash", "0" * 64), ("recorded_by", "changed")],
)
async def test_original_receipt_cannot_be_changed_independently(journal, column, value):
    manager, service, _ = journal
    result = await service.append(command(wallet()))
    await corrupt(manager, "execution_basis_imports", column, value)
    with pytest.raises(ValueError, match="persisted_receipt_corrupt"):
        await service.get(result.fact_id)
    with pytest.raises(ValueError, match="persisted_receipt_corrupt"):
        await service.receipt(result.request_id)


async def test_shared_spec_content_and_hash_are_both_checked(journal):
    manager, service, _ = journal
    result = await service.append(command(position()))
    await corrupt(manager, SpecificationFact.__tablename__, "body_hash", "0" * 64)
    with pytest.raises(ValueError, match="persisted_spec_corrupt"):
        await service.get(result.fact_id)


async def test_parent_payload_is_checked_even_when_other_columns_are_unchanged(journal):
    manager, service, _ = journal
    request = command(wallet(balances=[dict(currency="USDT", amount="1")]))
    result = await service.append(request)
    data = request.fact.model_dump(mode="json")
    data["balances"][0]["amount"] = "2"
    await corrupt(manager, "execution_basis_facts", "payload", json.dumps(data))
    with pytest.raises(ValueError, match="persisted_fact_corrupt"):
        await service.get(result.fact_id)


@pytest.mark.parametrize("operation", ["get", "receipt", "page", "retry", "append"])
async def test_every_entry_point_rejects_schema_drift_without_repair(journal, operation):
    manager, service, _ = journal
    request = command(wallet())
    first = await service.append(request)
    async with manager.writer_session() as session:
        await session.execute(text("DROP TRIGGER execution_basis_facts_no_update"))
    calls = dict(
        get=lambda: service.get(first.fact_id),
        receipt=lambda: service.receipt(request.request_id),
        page=lambda: service.page("a"),
        retry=lambda: service.append(request),
        append=lambda: service.append(command(wallet(basis_id="new"))),
    )
    with pytest.raises(ValueError, match="basis_schema_drift"):
        await calls[operation]()
    async with manager.session() as session:
        assert not (
            await session.execute(
                text("SELECT 1 FROM sqlite_master WHERE name='execution_basis_facts_no_update'")
            )
        ).all()
