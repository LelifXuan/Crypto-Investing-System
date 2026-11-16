"""Actual capture reader on owned empty SQL fixtures, never a copied main database."""

import asyncio
from dataclasses import asdict
from datetime import timedelta
from decimal import Inexact, localcontext
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import event, text
from test_execution_boundary_journal import append_settlement, boundary_data
from test_execution_report_contracts import EVIDENCE, NOW, command, fx
from test_execution_report_journal import basis_journal as basis_journal
from test_execution_report_journal import journal as journal

from app.schemas.execution_capture import (
    CaptureHeader,
    CaptureReadBudgetExceeded,
    CaptureSeal,
    FactChunk,
    ReconstructionReadPlan,
)
from app.schemas.execution_cash import CashImport
from app.schemas.execution_import import FillImport, body_hash
from app.services.execution_capture_reader import ReconstructionCaptureReader
from app.services.execution_cash import CashJournalService
from app.services.execution_journal import FillJournalService


async def setup(journal, *, page_size=2, **changes):
    manager, inputs, clock, _ = journal
    data, position = await boundary_data(journal)
    d = await inputs.get((await inputs.append(command(data))).fact_id)
    plan = ReconstructionReadPlan(
        account_id="a",
        period_start=NOW,
        period_end=d.fact.declarations.universe.through_inclusive,
        known_as_of=clock[0],
        declaration_fact_id=d.fact_id,
        selection_fact_ids=[],
    )
    reader = ReconstructionCaptureReader(
        manager, "t", clock=lambda: clock[0], page_size=page_size, **changes
    )
    return reader, plan, position


async def add_fill(journal, position, name, *, qty="1", at=None, spec=None, **changes):
    manager, _, clock, _ = journal
    service = FillJournalService(manager, "t", actor_id="actor", clock=lambda: clock[0])
    command = FillImport(
        request_id=uuid4(),
        evidence=EVIDENCE,
        specification=spec or position.fact.specification,
        fill=dict(
            account_id="a",
            source="synthetic",
            fill_id=str(name),
            executed_at=at or NOW + timedelta(minutes=5),
            signed_quantity=qty,
            price="100",
            **changes,
        ),
    )
    return await service.get((await service.append(command)).fact_id)


async def add_money(journal, name, *, kind="FUNDING", at=None, **changes):
    manager, _, clock, _ = journal
    service = CashJournalService(
        manager, "t", actor_id="actor", cursor_key=b"x" * 32, clock=lambda: clock[0]
    )
    command = CashImport(
        request_id=uuid4(),
        evidence=EVIDENCE,
        event=dict(
            account_id="a",
            source="synthetic",
            event_id=name,
            kind=kind,
            currency="USDT",
            wallet_delta="0.000000000000000001",
            effective_at=at or NOW + timedelta(minutes=30),
            **changes,
        ),
    )
    return await service.get((await service.append(command)).fact_id)


async def read(reader, plan):
    return [item async for item in reader.stream(plan)]


def verify(parts):
    header, seal = parts[0], parts[-1]
    assert isinstance(header, CaptureHeader) and isinstance(seal, CaptureSeal)
    data = asdict(header)
    data["header_hash"] = ""
    assert body_hash(data) == header.header_hash == seal.header_hash
    digest = header.header_hash
    counts = {"FILLS": 0, "CASH": 0}
    for chunk in parts[1:-1]:
        assert isinstance(chunk, FactChunk) and chunk.digest_before == digest
        for fact in chunk.facts:
            digest = body_hash((digest, chunk.kind, fact))
            counts[chunk.kind] += 1
        assert chunk.digest_after == digest
    assert (
        seal.facts_digest == digest
        and seal.fill_count == counts["FILLS"]
        and seal.cash_count == counts["CASH"]
    )
    assert not seal.source_coverage_verified
    return counts


@pytest.mark.asyncio
async def test_seek_pages_include_every_native_cash_kind_and_fill_without_client_omission(journal):
    reader, plan, position = await setup(journal)
    fills = [
        await add_fill(journal, position, str(i), qty="-1" if i % 2 else "1") for i in range(5)
    ]
    cash = [
        await add_money(journal, "funding"),
        await add_money(journal, "fee", kind="FEE"),
        await add_money(journal, "transfer", kind="TRANSFER", transfer_scope="EXTERNAL"),
        await append_settlement(journal),
    ]
    parts = await read(reader, plan)
    assert verify(parts) == {"FILLS": 5, "CASH": 4}
    assert {
        row.fact_id
        for item in parts
        if isinstance(item, FactChunk) and item.kind == "FILLS"
        for row in item.facts
    } == {r.fact_id for r in fills}
    assert {
        row.fact_id
        for item in parts
        if isinstance(item, FactChunk) and item.kind == "CASH"
        for row in item.facts
    } == {r.fact_id for r in cash}
    assert not parts[0].source_coverage_verified and parts[0].read_completeness_only


@pytest.mark.asyncio
async def test_one_read_snapshot_header_and_fences_exclude_same_clock_late_appends(journal):
    reader, plan, p = await setup(journal)
    first = await add_fill(journal, p, "first")
    original_cash = await add_money(journal, "original")
    stream = reader.stream(plan)
    header = await anext(stream)
    assert reader.manager._engine.sync_engine.pool.checkedout() == 0
    later = await add_fill(journal, p, "late")
    late_cash = await add_money(journal, "late")
    assert first.known_at == later.known_at and original_cash.known_at == late_cash.known_at
    remaining = [part async for part in stream]
    assert verify([header, *remaining]) == {"FILLS": 1, "CASH": 1}
    fresh = await read(reader, plan)
    assert verify(fresh) == {"FILLS": 2, "CASH": 2}
    assert fresh[0].fences.fills > header.fences.fills and fresh[0].fences.cash > header.fences.cash


@pytest.mark.asyncio
async def test_read_digest_and_accounted_bytes_independent_of_page_size(journal):
    reader, plan, p = await setup(journal, page_size=1)
    for i in range(7):
        await add_fill(journal, p, str(i))
    for i in range(3):
        await add_money(journal, str(i))
    one = await read(reader, plan)
    reader.page_size = 4
    two = await read(reader, plan)
    assert verify(one) == verify(two)
    assert one[-1] == two[-1] and one[0] == two[0]


@pytest.mark.asyncio
async def test_unlisted_spec_and_future_observation_not_silently_used_as_account_scope(journal):
    reader, plan, p = await setup(journal)
    spec = p.fact.specification.model_dump()
    spec["spec_id"] = "undeclared-but-actual"
    actual = await add_fill(journal, p, "unlisted", spec=spec)
    await add_fill(journal, p, "after-period", at=plan.period_end + timedelta(hours=1))
    later = await add_money(journal, "late-known")
    # Same time append stays readable, but a newly imported row after the
    # knowledge cutoff cannot be pulled back into the older plan.
    journal[2][0] += timedelta(hours=1)
    invisible = await add_money(journal, "not-yet-known")
    parts = await read(reader, plan)
    facts = [row for chunk in parts if isinstance(chunk, FactChunk) for row in chunk.facts]
    assert actual.fact_id in {r.fact_id for r in facts}
    assert later.fact_id in {r.fact_id for r in facts} and invisible.fact_id not in {
        r.fact_id for r in facts
    }
    assert verify(parts) == {"FILLS": 1, "CASH": 1}


@pytest.mark.asyncio
async def test_budget_overflow_has_remaining_fence_and_never_yields_complete_seal(journal):
    reader, plan, p = await setup(journal, page_size=2, max_facts=3)
    for i in range(5):
        await add_fill(journal, p, str(i))
    parts = []
    with pytest.raises(CaptureReadBudgetExceeded) as caught:
        async for item in reader.stream(plan):
            parts.append(item)
    error = caught.value
    assert not error.read_complete and error.counts == {"FILLS": 2, "CASH": 0}
    assert error.after_sequence < error.fence and error.kind == "FILLS"
    assert not any(isinstance(part, CaptureSeal) for part in parts)
    assert reader.manager._engine.sync_engine.pool.checkedout() == 0


@pytest.mark.asyncio
async def test_context_budget_fails_before_any_header_or_fact_can_be_promoted(journal):
    reader, plan, _ = await setup(journal, max_bytes=10)
    stream = reader.stream(plan)
    with pytest.raises(CaptureReadBudgetExceeded) as caught:
        await anext(stream)
    assert caught.value.kind == "CONTEXT" and not caught.value.read_complete


@pytest.mark.asyncio
async def test_close_or_cancel_after_page_has_no_sql_transaction_or_complete_seal(journal):
    reader, plan, p = await setup(journal, page_size=1)
    for i in range(3):
        await add_fill(journal, p, str(i))
    stream = reader.stream(plan)
    await anext(stream)
    chunk = await anext(stream)
    assert isinstance(chunk, FactChunk)
    assert reader.manager._engine.sync_engine.pool.checkedout() == 0
    await stream.aclose()
    assert reader.manager._engine.sync_engine.pool.checkedout() == 0
    # A writer and a new complete read still work after cancellation.
    await add_money(journal, "after-cancel")
    assert verify(await read(reader, plan)) == {"FILLS": 3, "CASH": 1}


@pytest.mark.asyncio
async def test_actual_read_is_select_only_and_empty_read_does_not_claim_source_coverage(journal):
    reader, plan, _ = await setup(journal)
    sql = []

    def observed(_, __, statement, *args):
        sql.append(statement.lstrip().split()[0].upper())

    event.listen(reader.manager._engine.sync_engine, "before_cursor_execute", observed)
    try:
        parts = await read(reader, plan)
    finally:
        event.remove(reader.manager._engine.sync_engine, "before_cursor_execute", observed)
    assert set(sql) <= {"BEGIN", "SELECT", "PRAGMA"} and "BEGIN" in sql
    assert verify(parts) == {"FILLS": 0, "CASH": 0}
    assert not parts[-1].source_coverage_verified


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mutation,error",
    [
        ("account", "selected_fact_unavailable"),
        ("tenant", "account_unavailable"),
        ("missing", "selected_fact_unavailable"),
        ("kind", "v2_declaration"),
        ("period", "period_uncovered"),
        ("future", "future_knowledge_cutoff"),
    ],
)
async def test_tenant_references_kinds_and_clocks_are_mandatory(journal, mutation, error):
    reader, plan, _ = await setup(journal)
    data = plan.model_dump()
    if mutation == "account":
        data["account_id"] = "b"
    elif mutation == "tenant":
        reader.tenant_id = "other"
    elif mutation == "missing":
        data["declaration_fact_id"] = "missing"
    elif mutation == "kind":
        data["declaration_fact_id"] = (await journal[1].append(command(fx()))).fact_id
    elif mutation == "period":
        data["period_start"] += timedelta(seconds=1)
    else:
        data["known_as_of"] += timedelta(hours=1)
    with pytest.raises(ValueError, match=error):
        await read(reader, ReconstructionReadPlan.model_validate(data))


@pytest.mark.parametrize(
    "field,value",
    [
        ("cash_fact_ids", ["picked"]),
        ("fill_fact_ids", []),
        ("fences", {}),
        ("known_by", "client"),
        ("equity", "1000000"),
        ("read_complete", True),
    ],
)
def test_plan_cannot_upload_a_prefix_fence_profit_or_completeness(field, value):
    with pytest.raises(ValidationError):
        ReconstructionReadPlan.model_validate(
            dict(
                account_id="a",
                period_start=NOW,
                period_end=NOW,
                known_as_of=NOW,
                declaration_fact_id="d",
                selection_fact_ids=[],
                **{field: value},
            )
        )


@pytest.mark.parametrize("page_size", [0, 201, True, 1.5])
def test_unbounded_or_noninteger_page_sizes_rejected(page_size):
    with pytest.raises(ValueError, match="page_size_invalid"):
        ReconstructionCaptureReader(None, "t", page_size=page_size)


@pytest.mark.asyncio
async def test_many_context_references_are_all_read_and_missing_last_is_not_a_prefix(journal):
    from test_execution_basis_contracts import command as basis_command
    from test_execution_basis_contracts import coverage

    reader, plan, _ = await setup(journal)
    refs = []
    for i in range(205):
        value = coverage(coverage_id="coverage-" + str(i))
        refs.append((await journal[3].append(basis_command(value))).fact_id)
    full_plan = plan.model_copy(update={"coverage_fact_ids": tuple(refs)})
    parts = await read(reader, full_plan)
    assert len(parts[0].coverage) == 205 and verify(parts) == {"FILLS": 0, "CASH": 0}
    broken = plan.model_copy(update={"coverage_fact_ids": (*refs[:-1], "missing-last")})
    with pytest.raises(ValueError, match="selected_fact_unavailable"):
        await read(reader, broken)


@pytest.mark.asyncio
async def test_real_sqlite_snapshot_protects_context_without_sequence_columns(journal, monkeypatch):
    import app.services.execution_capture_reader as module
    from app.db.models.execution_basis import BasisFact

    manager, inputs, clock, _ = journal
    data, p = await boundary_data(journal)
    data["declarations"]["universe"]["spec_ids"].append("late-specification")
    d = await inputs.get((await inputs.append(command(data))).fact_id)
    plan = ReconstructionReadPlan(
        account_id="a",
        period_start=NOW,
        period_end=d.fact.declarations.universe.through_inclusive,
        known_as_of=clock[0],
        declaration_fact_id=d.fact_id,
        selection_fact_ids=[],
    )
    capture = ReconstructionCaptureReader(manager, "t", clock=lambda: clock[0])
    original = module.selected
    ready, resume = asyncio.Event(), asyncio.Event()

    async def interleave(repo, model, *args, **kwargs):
        result = await original(repo, model, *args, **kwargs)
        if model is BasisFact:
            ready.set()
            await resume.wait()
        return result

    monkeypatch.setattr(module, "selected", interleave)
    task = asyncio.create_task(capture.header(plan))
    await asyncio.wait_for(ready.wait(), 5)
    try:
        spec = p.fact.specification.model_dump()
        spec["spec_id"] = "late-specification"
        await add_fill(journal, p, "insert-during-read", spec=spec)
    finally:
        resume.set()
    with pytest.raises(ValueError, match="specification_unavailable"):
        await task
    # After the original transaction has ended, a new header sees it. This is
    # read completeness only: the new spec still has no complete basis protocol.
    monkeypatch.setattr(module, "selected", original)
    fresh = await read(capture, plan)
    assert len(fresh[0].specifications) == 2 and verify(fresh) == {"FILLS": 1, "CASH": 0}


@pytest.mark.asyncio
async def test_captured_real_facts_drive_the_canonical_source_economic_consumer(journal):
    from test_execution_opening_claims import selection as chosen_selection
    from test_execution_settlement import allocation, group

    from app.services.execution_close_claims import derive_economic_close_claims
    from app.services.execution_close_settlements import match_source_close_settlements

    manager, inputs, clock, _ = journal
    data, position = await boundary_data(journal)
    data["declarations"]["claims_opening"]["claims"] = []
    data["declarations"]["economic_conventions"][0].update(
        settlement_rounding="PER_CLOSE_QUANTUM",
        settlement_quantum="0.00000001",
        rounding_mode="TOWARD_ZERO",
    )
    d = await inputs.get((await inputs.append(command(data))).fact_id)
    close = await add_fill(journal, position, "real-close", qty="-1")
    end = d.fact.declarations.universe.through_inclusive
    derived = derive_economic_close_claims(d, position, [close], as_of=end, known_as_of=clock[0])
    event = await append_settlement(journal, derived.claims[0].amount.economic_amount.decimal)
    chosen = chosen_selection(
        d,
        [
            group(
                [
                    allocation(
                        str(event.event.wallet_delta),
                        purpose="DERIVATIVE_REALIZED",
                        spec_id=position.fact.specification.spec_id,
                        fill_fact_ids=[close.fact_id],
                    )
                ],
                name=event.fact_id,
            )
        ],
        mappings=[],
    )
    selection = await inputs.get((await inputs.append(command(chosen.fact.model_dump()))).fact_id)
    plan = ReconstructionReadPlan(
        account_id="a",
        period_start=NOW,
        period_end=end,
        known_as_of=clock[0],
        declaration_fact_id=d.fact_id,
        selection_fact_ids=[selection.fact_id],
    )
    capture = ReconstructionCaptureReader(manager, "t", clock=lambda: clock[0], page_size=1)
    parts = await read(capture, plan)
    assert verify(parts) == {"FILLS": 1, "CASH": 1}
    header = parts[0]
    fills = [
        r
        for item in parts
        if isinstance(item, FactChunk) and item.kind == "FILLS"
        for r in item.facts
    ]
    cash = [
        r
        for item in parts
        if isinstance(item, FactChunk) and item.kind == "CASH"
        for r in item.facts
    ]
    match = match_source_close_settlements(
        header.declaration,
        header.selections,
        positions=header.positions,
        specifications=header.specifications,
        fills=fills,
        cash_events=cash,
        as_of=end,
        known_as_of=clock[0],
    )
    assert (
        match.all_scoped_new_close_pools_settled
        and match.pools[0].remaining_selected_close_amount.numerator == 0
    )
    assert not parts[-1].source_coverage_verified


@pytest.mark.asyncio
async def test_opening_prefix_is_read_but_basis_boundary_is_not_double_counted(journal):
    reader, plan, position = await setup(journal)
    assert position.fact.effective_at < plan.period_start
    prefix_time = position.fact.effective_at + timedelta(hours=12)
    prefix_fill = await add_fill(journal, position, "prefix", at=prefix_time)
    await add_fill(journal, position, "already-in-basis", at=position.fact.effective_at)
    prefix_money = await add_money(journal, "prefix", at=prefix_time)
    await add_money(journal, "already-in-wallet", at=position.fact.effective_at)
    parts = await read(reader, plan)
    facts = [r for chunk in parts if isinstance(chunk, FactChunk) for r in chunk.facts]
    assert {r.fact_id for r in facts} == {prefix_fill.fact_id, prefix_money.fact_id}
    assert verify(parts) == {"FILLS": 1, "CASH": 1}
    assert parts[0].fills_after == position.fact.effective_at


@pytest.mark.asyncio
async def test_cash_row_corruption_raises_without_issuing_a_complete_seal(journal):
    from app.db.models.execution_cash import CashFact

    reader, plan, _ = await setup(journal)
    row = await add_money(journal, "will-be-corrupt")
    stream = reader.stream(plan)
    header = await anext(stream)
    # Deliberately corrupt only this test's disposable empty-fixture database,
    # after the header check. No production process or database is involved.
    async with reader.manager.writer_session() as session:
        names = list(
            await session.scalars(
                text("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name=:table"),
                {"table": CashFact.__tablename__},
            )
        )
        for name in names:
            await session.execute(text('DROP TRIGGER "' + name.replace('"', '""') + '"'))
        await session.execute(
            text("UPDATE execution_cash_facts SET wallet_delta='100' WHERE fact_id=:fact"),
            {"fact": row.fact_id},
        )
    with pytest.raises(ValueError, match="cash_persisted_fact_corrupt"):
        async for _ in stream:
            pass
    assert (
        isinstance(header, CaptureHeader)
        and reader.manager._engine.sync_engine.pool.checkedout() == 0
    )


@pytest.mark.asyncio
async def test_exact_capture_is_independent_of_decimal_context_and_traps(journal):
    reader, plan, p = await setup(journal)
    await add_fill(journal, p, "exact", qty="0.000000000000000001")
    await add_money(journal, "exact")
    expected = await read(reader, plan)
    with localcontext() as ctx:
        ctx.prec = 2
        ctx.traps[Inexact] = True
        actual = await read(reader, plan)
    assert actual == expected
