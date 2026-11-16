"""Real synthetic journals -> complete read -> exact account period result."""

from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import event
from test_execution_basis_contracts import command as basis_command
from test_execution_equity import (
    END,
    EVIDENCE,
    START,
    cash,
    coverage,
    declaration,
    number,
    period_inputs,
    quote,
    wallet,
)
from test_execution_report_journal import basis_journal as basis_journal_fixture
from test_execution_report_journal import journal as report_journal_fixture

from app.schemas.execution_cash import CashImport
from app.schemas.execution_equity import ReportedEquityPeriodSelection
from app.schemas.execution_report_inputs import ReportInputImport
from app.services import execution_equity_reader as reader_module
from app.services.execution_cash import CashJournalService
from app.services.execution_equity import equity_result_values
from app.services.execution_equity_reader import ReportedEquityReader

basis_journal = basis_journal_fixture
journal = report_journal_fixture
pytestmark = pytest.mark.asyncio


async def seed(journal, *, claim_count=1, usd=True):
    manager, inputs, clock, bases = journal
    currency = "USD" if usd else "USDT"
    points = []
    for ref, at, amount in (("start", START, "1000"), ("end", END, "1500")):
        receipt = await bases.append(basis_command(wallet(ref, at, {currency: amount}).fact))
        point = await bases.get(receipt.fact_id)
        decl = declaration(point)
        receipt = await inputs.append(
            ReportInputImport(
                request_id=uuid4(),
                fact=decl.fact,
                evidence=EVIDENCE,
            )
        )
        points.append((point, await inputs.get(receipt.fact_id)))
    claims = []
    for index in range(claim_count):
        fact = coverage(currency).fact.model_copy(update=dict(coverage_id=f"coverage-{index}"))
        receipt = await bases.append(basis_command(fact))
        claims.append(await bases.get(receipt.fact_id))
    ledger = CashJournalService(
        manager, "t", actor_id="actor", cursor_key=b"x" * 32, clock=lambda: clock[0]
    )
    receipt = await ledger.append(
        CashImport(
            request_id=uuid4(), event=cash(amount="500", currency=currency).event, evidence=EVIDENCE
        )
    )
    external = await ledger.get(receipt.fact_id)
    fx = []
    if not usd:
        for ref, at in (
            ("start-fx", START),
            ("end-fx", END),
            ("flow-fx", external.event.effective_at),
        ):
            receipt = await inputs.append(
                ReportInputImport(
                    request_id=uuid4(), fact=quote(ref, at=at, rate="1").fact, evidence=EVIDENCE
                )
            )
            fx.append(await inputs.get(receipt.fact_id))
    selection, _ = period_inputs(
        start=points[0][0],
        start_decl=points[0][1],
        end=points[1][0],
        end_decl=points[1][1],
        claims=claims,
        sources=[dict(currency=currency, sources=["synthetic"])],
        start_fx=fx[:1],
        end_fx=fx[1:2],
        flow_fx={external.fact_id: fx[2:]} if fx else {},
    )
    selection = ReportedEquityPeriodSelection.model_validate(
        {**selection.model_dump(), "known_as_of": clock[0]}
    )
    return ReportedEquityReader(manager, "t", clock=lambda: clock[0]), selection, ledger, external


async def test_actual_journals_produce_equity_and_zero_deposit_profit_without_any_write(journal):
    manager, _, _, _ = journal
    reader, selection, _, external = await seed(journal)
    writes = []

    def observe(_connection, _cursor, statement, *_):
        if statement.lstrip().split()[0].upper() in {
            "INSERT",
            "UPDATE",
            "DELETE",
            "CREATE",
            "ALTER",
            "DROP",
        }:
            writes.append(statement)

    event.listen(manager._engine.sync_engine, "before_cursor_execute", observe)
    try:
        result = await reader.evaluate(selection)
    finally:
        event.remove(manager._engine.sync_engine, "before_cursor_execute", observe)
    assert number(result.equity) == 1500
    assert number(result.external_net_flow) == 500 and number(result.period_pnl) == 0
    assert result.cash_fact_ids == (external.fact_id,)
    assert result.start.wallet_fact_id == selection.start.wallet_fact_id
    assert result.start.declaration_known_at == selection.known_as_of
    assert not writes and result.issues == ()


async def test_fx_comes_from_retained_facts_with_original_ids_and_first_server_knowledge(journal):
    reader, selection, _, external = await seed(journal, usd=False)
    result = await reader.evaluate(selection)
    assert number(result.period_pnl) == 0
    assert result.start.conversion.items[0].quote_id == selection.start.fx_fact_ids[0]
    assert result.external_flows[0].cash_fact_id == external.fact_id
    assert result.external_flows[0].conversion.items[0].quote_known_at == selection.known_as_of


async def test_missing_flow_fx_keeps_end_equity_but_never_invents_a_profit(journal):
    reader, selection, _, _ = await seed(journal, usd=False)
    selection = selection.model_copy(update=dict(flow_quotes=()))
    result = await reader.evaluate(selection)
    assert number(result.equity) == 1500
    assert result.period_pnl is result.external_net_flow is None
    assert "fx_quote_missing" in result.external_flows[0].conversion.items[0].issue


async def test_reader_includes_all_cash_events_not_only_events_named_in_flow_quotes(journal):
    reader, selection, ledger, _ = await seed(journal)
    receipt = await ledger.append(
        CashImport(
            request_id=uuid4(),
            event=cash("omitted-withdrawal", amount="-100").event,
            evidence=EVIDENCE,
        )
    )
    result = await reader.evaluate(selection)
    assert receipt.fact_id in result.cash_fact_ids
    assert len(result.cash_fact_ids) == 2
    assert number(result.external_net_flow) == 400 and number(result.period_pnl) == 100


async def test_extra_unknown_currency_or_source_cannot_hide_outside_selected_coverage(journal):
    reader, selection, ledger, _ = await seed(journal)
    receipt = await ledger.append(
        CashImport(
            request_id=uuid4(),
            event=cash("outside", currency="EUR", amount="1").event,
            evidence=EVIDENCE,
        )
    )
    result = await reader.evaluate(selection)
    assert result.period_pnl is None
    assert "equity_cash_event_outside_source_scope:" + receipt.fact_id in result.issues


async def test_budget_exhaustion_is_a_full_failure_never_a_successful_prefix(journal, monkeypatch):
    reader, selection, ledger, _ = await seed(journal)
    for index in range(2):
        await ledger.append(
            CashImport(request_id=uuid4(), event=cash(f"extra-{index}").event, evidence=EVIDENCE)
        )
    monkeypatch.setattr(reader_module, "MAX_CASH_FACTS", 2)
    with pytest.raises(ValueError, match="cash_read_budget_exceeded"):
        await reader.evaluate(selection)


async def test_late_acceptance_preserves_old_knowledge_result_and_changes_new_result(journal):
    _, _, clock, _ = journal
    reader, selection, ledger, _ = await seed(journal)
    first = equity_result_values(await reader.evaluate(selection))
    clock[0] += timedelta(hours=1)
    await ledger.append(
        CashImport(
            request_id=uuid4(), event=cash("late-cash", amount="100").event, evidence=EVIDENCE
        )
    )
    assert equity_result_values(await reader.evaluate(selection)) == first
    newer = await reader.evaluate(selection.model_copy(update=dict(known_as_of=clock[0])))
    assert number(newer.external_net_flow) == 600 and number(newer.period_pnl) == -100
    assert newer.selection_hash != first["selection_hash"]


async def test_half_open_cash_interval_and_other_accounts_are_filtered_at_the_database(journal):
    reader, selection, ledger, _ = await seed(journal)
    for name, at, account in (
        ("at-start", START, "a"),
        ("after-end", END + timedelta(seconds=1), "a"),
        ("other-account", END, "b"),
    ):
        event = cash(name, at=at).event.model_copy(update=dict(account_id=account))
        await ledger.append(CashImport(request_id=uuid4(), event=event, evidence=EVIDENCE))
    result = await reader.evaluate(selection)
    assert len(result.cash_fact_ids) == 1 and number(result.period_pnl) == 0


async def test_cross_tenant_and_missing_selection_never_leak_data(journal):
    manager, _, clock, _ = journal
    reader, selection, _, _ = await seed(journal)
    foreign = ReportedEquityReader(manager, "other", clock=lambda: clock[0])
    with pytest.raises(ValueError, match="account_unavailable"):
        await foreign.evaluate(selection)
    changed = selection.start.model_copy(update=dict(wallet_fact_id="foreign-wallet"))
    with pytest.raises(ValueError, match="selected_fact_unavailable"):
        await reader.evaluate(selection.model_copy(update=dict(start=changed)))
    with pytest.raises(ValueError, match="future_knowledge_cutoff"):
        await reader.evaluate(
            selection.model_copy(update=dict(known_as_of=clock[0] + timedelta(seconds=1)))
        )


async def test_more_than_200_selected_coverage_records_keep_the_tail_and_origin_checks(journal):
    reader, selection, _, _ = await seed(journal, claim_count=205)
    result = await reader.evaluate(selection)
    assert len(result.coverage[0].sources[0].selected_visible_fact_ids) == 205
    assert number(result.period_pnl) == 0
    refs = (*selection.coverage_fact_ids[:-1], "missing-tail")
    with pytest.raises(ValueError, match="selected_fact_unavailable"):
        await reader.evaluate(selection.model_copy(update=dict(coverage_fact_ids=refs)))
