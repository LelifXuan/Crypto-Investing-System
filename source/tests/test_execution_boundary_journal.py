"""Versioned boundaries through actual journal transactions and frozen receipt reads."""

from copy import deepcopy
from datetime import timedelta
from decimal import Decimal, Inexact, localcontext
from uuid import uuid4

import pytest
from sqlalchemy import event, text
from test_execution_account_boundaries import v2_declaration, v2_selection
from test_execution_basis_contracts import command as basis_command
from test_execution_basis_contracts import position, wallet
from test_execution_report_contracts import EVIDENCE, NOW, command, declaration, fx
from test_execution_report_journal import basis_journal as basis_journal
from test_execution_report_journal import counts
from test_execution_report_journal import journal as journal_fixture

from app.core.execution_report_schema import RESOURCE_SHA256
from app.schemas.execution_cash import CashImport
from app.services.execution_cash import CashJournalService

journal = journal_fixture
pytestmark = pytest.mark.asyncio


async def boundary_data(journal, *, amount="100", method="AVG_COST", currency="USDT"):
    _, inputs, _, basis = journal
    wallet_receipt = await basis.append(
        basis_command(wallet(balances=[dict(currency="USDT", amount="1000")]))
    )
    position_receipt = await basis.append(basis_command(position()))
    published_position = await basis.get(position_receipt.fact_id)
    data = v2_declaration()
    declared = data["declarations"]
    declared["wallet_semantics"]["wallet_fact_id"] = wallet_receipt.fact_id
    actual_spec_id = published_position.fact.specification.spec_id
    declared["universe"]["spec_ids"] = [actual_spec_id]
    declared["valuation_policies"][0]["spec_id"] = actual_spec_id
    claim = declared["claims_opening"]["claims"][0]
    claim.update(spec_id=actual_spec_id, signed_amount=amount, currency=currency)
    convention = declared["economic_conventions"][0]
    convention.update(
        spec_id=actual_spec_id,
        position_basis_fact_id=position_receipt.fact_id,
        from_inclusive=published_position.fact.effective_at,
        economic_entry_method=method,
    )
    return data, published_position


async def append_settlement(
    journal, amount="40", *, source="synthetic", currency="USDT", kind="SETTLEMENT"
):
    manager, _, clock, _ = journal
    cash = CashJournalService(
        manager, "t", actor_id="cash-actor", cursor_key=b"x" * 32, clock=lambda: clock[0]
    )
    receipt = await cash.append(
        CashImport(
            request_id=uuid4(),
            evidence=EVIDENCE,
            event=dict(
                source=source,
                account_id="a",
                event_id=str(uuid4()),
                kind=kind,
                currency=currency,
                wallet_delta=amount,
                effective_at=NOW + timedelta(minutes=30),
            ),
        )
    )
    return await cash.get(receipt.fact_id)


def linked_selection(opening_id, cash_id, amount="40"):
    selected = v2_selection()
    selected["groups"][0]["cash_fact_id"] = cash_id
    selected["groups"][0]["allocations"][0]["wallet_delta"] = amount
    selected["claim_mappings"][0]["opening_declaration_fact_id"] = opening_id
    return dict(
        kind="SETTLEMENT_SELECTION",
        source=selected["source"],
        account_id="a",
        input_id=selected["selection_id"],
        selection=selected,
    )


async def test_v2_roundtrip_original_receipt_exact_children_and_no_ddl(journal):
    manager, service, clock, _ = journal
    data, _ = await boundary_data(journal, amount="0.000000000000000001")
    convention = data["declarations"]["economic_conventions"][0]
    convention.update(
        settlement_rounding="PER_CLOSE_QUANTUM",
        settlement_quantum="0.00000001",
        rounding_mode="TOWARD_ZERO",
    )
    request = command(data)
    ddl = []

    def observe(_conn, _cursor, statement, *_):
        if statement.lstrip().split()[0].upper() in {"CREATE", "ALTER", "DROP"}:
            ddl.append(statement)

    event.listen(manager._engine.sync_engine, "before_cursor_execute", observe)
    try:
        with localcontext() as context:
            context.prec = 2
            context.traps[Inexact] = True
            receipt = await service.append(request)
            saved = await service.get(receipt.fact_id)
    finally:
        event.remove(manager._engine.sync_engine, "before_cursor_execute", observe)
    assert saved.fact.declarations.version == "account-declarations-v2"
    assert saved.fact.declarations.claims_opening.claims[0].signed_amount == Decimal(
        "0.000000000000000001"
    )
    assert saved.known_at == clock[0] and saved.recorded_by == "actor"
    assert (
        not ddl
        and RESOURCE_SHA256 == "6ca5c882f943c864786e99df677cdab4be35b434c4d3ac473fa3f37f915ebf93"
    )
    clock[0] += timedelta(seconds=1)
    assert await service.append(request) == receipt
    assert await service.receipt(request.request_id) == receipt
    page = await service.page("a", as_of=clock[0], known_as_of=clock[0])
    assert page.items[0] == saved
    async with manager.session() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT amount_path,amount,typeof(amount) FROM execution_report_input_amounts "
                    "WHERE fact_id=:fact_id ORDER BY amount_path"
                ),
                dict(fact_id=saved.fact_id),
            )
        ).all()
    amounts = {path: (amount, storage) for path, amount, storage in rows}
    assert amounts["/declarations/claims_opening/claims/0/signed_amount"] == (
        "0.000000000000000001",
        "text",
    )
    assert amounts["/declarations/economic_conventions/0/settlement_quantum"] == (
        "0.00000001",
        "text",
    )


@pytest.mark.parametrize(
    "mutation,code",
    [
        ("missing_basis", "reference_unavailable"),
        ("wallet_as_position", "scope_invalid"),
        ("uncovered_prefix", "scope_invalid"),
        ("wrong_currency", "scope_invalid"),
        ("wrong_spec", "scope_invalid"),
    ],
)
async def test_invalid_boundary_reference_rejects_the_entire_import(journal, mutation, code):
    _, service, _, _ = journal
    data, _ = await boundary_data(journal)
    convention = data["declarations"]["economic_conventions"][0]
    if mutation == "missing_basis":
        convention["position_basis_fact_id"] = "missing"
    elif mutation == "wallet_as_position":
        convention["position_basis_fact_id"] = data["declarations"]["wallet_semantics"][
            "wallet_fact_id"
        ]
    elif mutation == "uncovered_prefix":
        convention["from_inclusive"] = NOW
    elif mutation == "wrong_currency":
        data["declarations"]["claims_opening"]["claims"][0]["currency"] = "BTC"
    else:
        data["declarations"]["universe"]["spec_ids"].append("other")
        data["declarations"]["valuation_policies"].append(
            dict(spec_id="other", settlement_mode="REALIZED_ON_CLOSE", evidence=EVIDENCE)
        )
        convention["spec_id"] = "other"
    before = await counts(journal[0])
    with pytest.raises(ValueError, match=code):
        await service.append(command(data))
    assert await counts(journal[0]) == before


async def test_other_accounts_position_basis_is_not_visible(journal):
    _, service, _, basis = journal
    data, _ = await boundary_data(journal)
    other = await basis.append(basis_command(position(account_id="b", basis_id="other")))
    data["declarations"]["economic_conventions"][0]["position_basis_fact_id"] = other.fact_id
    with pytest.raises(ValueError, match="reference_unavailable"):
        await service.append(command(data))


async def test_reference_known_in_the_future_is_a_server_clock_error_not_a_market_value(journal):
    _, service, clock, basis = journal
    data, _ = await boundary_data(journal)
    clock[0] += timedelta(days=1)
    future = await basis.append(basis_command(position(basis_id="future")))
    clock[0] -= timedelta(days=1)
    data["declarations"]["economic_conventions"][0]["position_basis_fact_id"] = future.fact_id
    with pytest.raises(ValueError, match="ingestion_clock_regressed"):
        await service.append(command(data))


@pytest.mark.parametrize("opening_amount,payment", [("100", "40"), ("-100", "-40")])
async def test_actual_cash_mapping_preserves_original_amounts_and_kind(
    journal, opening_amount, payment
):
    _, service, _, _ = journal
    data, _ = await boundary_data(journal, amount=opening_amount)
    opened = await service.append(command(data))
    cash = await append_settlement(journal, payment)
    request = command(linked_selection(opened.fact_id, cash.fact_id, payment))
    receipt = await service.append(request)
    saved = await service.get(receipt.fact_id)
    assert saved.fact.kind == "SETTLEMENT_SELECTION"
    assert saved.fact.selection.version == "settlement-selection-v2"
    assert saved.fact.selection.groups[0].allocations[0].purpose == "OTHER"
    assert saved.fact.selection.groups[0].allocations[0].wallet_delta == Decimal(payment)
    assert saved.fact.selection.claim_mappings[0].opening_claim_id == "old-close"
    assert not {"equity", "period_pnl", "claims_reconciled"} & saved.model_dump().keys()


@pytest.mark.parametrize(
    "mutation,code",
    [
        ("missing_parent", "reference_unavailable"),
        ("parent_is_fx", "scope_invalid"),
        ("parent_is_v1", "scope_invalid"),
        ("missing_claim", "scope_invalid"),
        ("currency", "scope_invalid"),
        ("source", "scope_invalid"),
        ("wrong_sign", "claim_mapping_budget_exceeded"),
        ("overallocated", "claim_mapping_budget_exceeded"),
        ("kind", "scope_invalid"),
    ],
)
async def test_invalid_claim_mapping_never_creates_an_accepted_prefix(journal, mutation, code):
    _, service, _, _ = journal
    data, _ = await boundary_data(journal)
    opened = await service.append(command(data))
    cash = await append_settlement(
        journal,
        "-40" if mutation == "wrong_sign" else "101" if mutation == "overallocated" else "40",
        source="other" if mutation == "source" else "synthetic",
        currency="BTC" if mutation == "currency" else "USDT",
        kind="FEE" if mutation == "kind" else "SETTLEMENT",
    )
    fact = linked_selection(opened.fact_id, cash.fact_id, str(cash.event.wallet_delta))
    link = fact["selection"]["claim_mappings"][0]
    if mutation == "missing_parent":
        link["opening_declaration_fact_id"] = "missing"
    elif mutation == "parent_is_fx":
        link["opening_declaration_fact_id"] = (await service.append(command(fx()))).fact_id
    elif mutation == "parent_is_v1":
        old = declaration(wallet_fact_id=data["declarations"]["wallet_semantics"]["wallet_fact_id"])
        old["input_id"] = old["declarations"]["universe"]["declaration_id"] = "old-declaration"
        link["opening_declaration_fact_id"] = (await service.append(command(old))).fact_id
    elif mutation == "missing_claim":
        link["opening_claim_id"] = "missing"
    before = await counts(journal[0])
    with pytest.raises(ValueError, match=code):
        await service.append(command(fact))
    assert await counts(journal[0]) == before


async def test_claim_budget_is_shared_across_fragments_in_one_selection(journal):
    _, service, _, _ = journal
    data, _ = await boundary_data(journal)
    opened = await service.append(command(data))
    cash = await append_settlement(journal, "101")
    fact = linked_selection(opened.fact_id, cash.fact_id, "40")
    group = fact["selection"]["groups"][0]
    other = deepcopy(group["allocations"][0])
    other.update(allocation_id="fragment", wallet_delta="61")
    group["allocations"].append(other)
    link = deepcopy(fact["selection"]["claim_mappings"][0])
    link["allocation_id"] = "fragment"
    fact["selection"]["claim_mappings"].append(link)
    with pytest.raises(ValueError, match="claim_mapping_budget_exceeded"):
        await service.append(command(fact))


async def test_gross_claim_100_and_fee_minus_one_can_reference_one_net_cash_99(journal):
    _, service, _, _ = journal
    data, _ = await boundary_data(journal)
    opened = await service.append(command(data))
    cash = await append_settlement(journal, "99")
    fact = linked_selection(opened.fact_id, cash.fact_id, "100")
    group = fact["selection"]["groups"][0]
    group.update(
        mode="NETTED_COMPONENTS",
        components=[
            dict(component_id="gross", wallet_delta="100", evidence=EVIDENCE),
            dict(component_id="fee", wallet_delta="-1", evidence=EVIDENCE),
        ],
    )
    group["allocations"][0]["component_id"] = "gross"
    group["allocations"].append(
        dict(
            allocation_id="fee",
            component_id="fee",
            purpose="FEE_COMPONENT",
            wallet_delta="-1",
            evidence=EVIDENCE,
        )
    )
    receipt = await service.append(command(fact))
    saved = await service.get(receipt.fact_id)
    assert [item.wallet_delta for item in saved.fact.selection.groups[0].allocations] == [
        Decimal(100),
        Decimal(-1),
    ]
    assert cash.event.wallet_delta == Decimal(99)
