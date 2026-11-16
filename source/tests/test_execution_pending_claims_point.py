"""Historical close accrual/payment checks using actual immutable SQL facts."""

from dataclasses import asdict
from datetime import timedelta
from decimal import Decimal, Inexact, localcontext
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import execution_close_settlements_v2_oracle as oracle
import pytest
from test_execution_basis_contracts import command as basis_command
from test_execution_basis_contracts import position
from test_execution_boundary_journal import boundary_data
from test_execution_close_claims import END as LEGACY_END
from test_execution_close_claims import KNOWN, context, fill
from test_execution_close_settlements import realized
from test_execution_opening_claims import cash as old_cash
from test_execution_opening_claims_point import (
    add_money,
    amount,
    capture,
    opening,
    payment,
    selected,
)
from test_execution_report_contracts import EVIDENCE, NOW, command
from test_execution_report_journal import basis_journal as basis_journal
from test_execution_report_journal import journal as journal
from test_execution_settlement import allocation, component, group

from app.schemas.execution_import import FillImport
from app.services.execution_close_settlements import match_source_close_settlements
from app.services.execution_journal import FillJournalService
from app.services.execution_pending_claims_point import project_pending_claims_at

pytestmark = pytest.mark.asyncio
END = NOW + timedelta(hours=1)


async def execution(
    journal, decl, name="close", *, quantity="-3", price="84000", minute=10, **changes
):
    manager, _, clock, basis = journal
    position = await basis.get(
        decl.fact.declarations.economic_conventions[0].position_basis_fact_id
    )
    service = FillJournalService(manager, "t", actor_id="actor", clock=lambda: clock[0])
    request = FillImport(
        request_id=uuid4(),
        evidence=EVIDENCE,
        specification=position.fact.specification,
        fill=dict(
            source="synthetic",
            account_id="a",
            fill_id=name,
            executed_at=NOW + timedelta(minutes=minute),
            signed_quantity=quantity,
            price=price,
        )
        | changes,
    )
    return await service.get((await service.append(request)).fact_id)


async def paid_close(journal, decl, cash, close_ids, *, name="selection", value=None):
    spec_id = decl.fact.declarations.universe.spec_ids[0]
    groups = [
        group(
            [
                allocation(
                    str(cash.event.wallet_delta) if value is None else value,
                    purpose="DERIVATIVE_REALIZED",
                    spec_id=spec_id,
                    fill_fact_ids=close_ids,
                ),
            ],
            name=cash.fact_id,
        )
    ]
    return await selected(journal, decl, [cash], name=name, groups=groups, mappings=[])


@pytest.mark.parametrize("paid,pending", [("0", 100), ("40", 60), ("100", 0)])
async def test_only_actual_cash_before_point_pays_new_close_and_never_pays_opening_claim(
    journal, paid, pending
):
    decl = await opening(journal)
    close = await execution(journal, decl)
    choices = []
    if paid != "0":
        cash = await payment(journal, value=paid)
        choices = [await paid_close(journal, decl, cash, [close.fact_id])]
    actual = await capture(journal, decl, choices)
    first = project_pending_claims_at(actual, valuation_at=NOW)
    mid = project_pending_claims_at(actual, valuation_at=NOW + timedelta(minutes=20))
    last = project_pending_claims_at(actual, valuation_at=END)
    assert (
        first.selected_payments_valid
        and mid.selected_payments_valid
        and last.selected_payments_valid
    )
    assert first.close_pools == () and amount(first.native_totals[0].pending_net) == 100
    assert amount(mid.native_totals[0].pending_net) == 200
    assert amount(last.close_pools[0].remaining_selected_close_amount) == pending
    assert amount(last.native_totals[0].pending_net) == 100 + pending
    assert amount(last.opening.claims[0].validated_selected_payments) == 0
    assert last.all_new_close_pools_settled is (pending == 0)
    assert last.opening.original_selection_fact_ids == tuple(row.fact_id for row in choices)
    assert first.input_hash != last.input_hash
    assert not {"equity", "period_pnl", "new_cash"} & asdict(last).keys()


async def test_opening_payment_and_new_close_payment_are_independent_pools(journal):
    decl = await opening(journal)
    close = await execution(journal, decl)
    old = await payment(journal, "old", "100", minute=20)
    new = await payment(journal, "new", "100", minute=50)
    choices = [
        await selected(journal, decl, [old], name="old"),
        await paid_close(journal, decl, new, [close.fact_id], name="new"),
    ]
    actual = await capture(journal, decl, choices)
    mid = project_pending_claims_at(actual, valuation_at=NOW + timedelta(minutes=30))
    last = project_pending_claims_at(actual, valuation_at=END)
    assert mid.selected_payments_valid and last.selected_payments_valid
    assert amount(mid.opening.native_totals[0].residual_net) == 0
    assert amount(mid.native_totals[0].pending_net) == 100
    assert amount(last.native_totals[0].pending_net) == 0
    assert amount(last.native_totals[0].pending_gross_magnitude) == 0


async def test_net_payment_with_fee_is_counted_once_and_legacy_output_is_preserved(journal):
    decl = await opening(journal, [])
    close = await execution(journal, decl)
    cash = await payment(journal, value="99")
    spec_id = decl.fact.declarations.universe.spec_ids[0]
    groups = [
        group(
            [
                allocation(
                    "100",
                    purpose="DERIVATIVE_REALIZED",
                    spec_id=spec_id,
                    fill_fact_ids=[close.fact_id],
                    component_id="gross",
                ),
                allocation("-1", name="fee", purpose="FEE_COMPONENT", component_id="fee"),
            ],
            name=cash.fact_id,
            components=[component("gross", "100"), component("fee", "-1")],
        )
    ]
    choice = await selected(journal, decl, [cash], groups=groups, mappings=[])
    actual = await capture(journal, decl, [choice])
    point = project_pending_claims_at(actual, valuation_at=END)
    assert point.selected_payments_valid and point.all_new_close_pools_settled
    assert amount(point.native_totals[0].pending_net) == 0
    assert amount(point.close_pools[0].expected_economic) == 100
    assert amount(point.close_pools[0].selected_settlement) == 100
    assert amount(point.opening.source_events[0].original_source_budget.selected_source_delta) == 99
    kwargs = dict(
        cash_events=actual.cash_events,
        specifications=actual.header.specifications,
        fills=actual.fills,
        positions=actual.header.positions,
        as_of=END,
        known_as_of=actual.header.plan.known_as_of,
    )
    old = oracle.match_source_close_settlements(decl, [choice], **kwargs)
    current = match_source_close_settlements(decl, [choice], **kwargs)
    assert asdict(old) == asdict(current)
    assert asdict(current.pools[0]) == asdict(point.close_pools[0])


async def test_later_shared_pool_overpayment_cannot_erase_earlier_valid_pending(journal):
    decl = await opening(journal, [])
    close = await execution(journal, decl, price="90000")  # 280 USDT source profit.
    rows = [
        await payment(journal, "first", "200", minute=20),
        await payment(journal, "second", "200", minute=50),
    ]
    choices = [
        await paid_close(journal, decl, row, [close.fact_id], name=str(i))
        for i, row in enumerate(rows)
    ]
    actual = await capture(journal, decl, choices)
    mid = project_pending_claims_at(actual, valuation_at=NOW + timedelta(minutes=30))
    last = project_pending_claims_at(actual, valuation_at=END)
    assert mid.selected_payments_valid and amount(mid.native_totals[0].pending_net) == 80
    assert not last.selected_payments_valid and last.native_totals is None
    assert "source_close_economic_budget_exceeded:" + close.specification.spec_id in last.issues


async def test_opposite_sign_new_closes_retain_gross_pending_and_reject_a_mixed_net_payment(
    journal,
):
    decl = await opening(journal, [])
    gain = await execution(journal, decl, price="90000")
    await execution(journal, decl, "reopen", quantity="1", price="90000", minute=20)
    loss = await execution(journal, decl, "loss", quantity="-1", price="80000", minute=40)
    no_payment = await capture(journal, decl)
    before = project_pending_claims_at(no_payment, valuation_at=END)
    assert before.selected_payments_valid
    assert amount(before.native_totals[0].pending_net) == 180
    assert amount(before.native_totals[0].pending_gross_magnitude) == 380
    cash = await payment(journal, "net", "180", minute=50)
    chosen = await paid_close(journal, decl, cash, [gain.fact_id, loss.fact_id])
    actual = await capture(journal, decl, [chosen])
    mid = project_pending_claims_at(actual, valuation_at=NOW + timedelta(minutes=30))
    last = project_pending_claims_at(actual, valuation_at=END)
    assert mid.selected_payments_valid and amount(mid.native_totals[0].pending_net) == 280
    assert last.native_totals is None
    assert any("mixed_sign_pool_requires_gross_components" in issue for issue in last.issues)


async def test_close_before_claim_opening_is_not_accrued_again(journal):
    decl = await opening(journal)
    await execution(journal, decl, quantity="-1", minute=-10)
    actual = await capture(journal, decl)
    point = project_pending_claims_at(actual, valuation_at=NOW)
    assert len(actual.fills) == 1
    assert point.selected_payments_valid and point.close_pools == ()
    assert amount(point.native_totals[0].pending_net) == 100


async def test_recurring_close_amount_and_low_decimal_context_are_exact(journal):
    decl = await opening(journal, [])
    await execution(journal, decl, quantity="-1", price="81000")
    # AVG_COST of 1@80000 + 2@81000; (81000 - 242000/3)*.01 = 10/3.
    actual = await capture(journal, decl)
    expected = project_pending_claims_at(actual, valuation_at=END)
    with localcontext() as context:
        context.prec = 2
        context.traps[Inexact] = True
        point = project_pending_claims_at(actual, valuation_at=END)
    assert point == expected and amount(point.native_totals[0].pending_net) == Fraction(10, 3)
    assert not point.all_new_close_pools_settled


async def test_zero_net_closes_do_not_erase_opposite_gross_pending(journal):
    decl = await opening(journal, [])
    # Close all opening lots with two fills at their corresponding entry prices.
    await execution(journal, decl, "first", quantity="-1", price="80000")
    await execution(journal, decl, "second", quantity="-2", price="81000", minute=20)
    actual = await capture(journal, decl)
    point = project_pending_claims_at(actual, valuation_at=END)
    assert point.selected_payments_valid and len(point.close_pools) == 2
    # AVG_COST produces opposite amounts whose net is zero; gross must survive.
    assert amount(point.native_totals[0].pending_net) == 0
    assert amount(point.native_totals[0].pending_gross_magnitude) == Fraction(40, 3)
    assert not point.all_new_close_pools_settled


async def test_known_zero_fifo_close_is_present_and_requires_no_cash_payment(journal):
    decl = await opening(journal, [])
    data = decl.fact.model_dump()
    data["input_id"] = data["declarations"]["universe"]["declaration_id"] = "fifo"
    data["declarations"]["economic_conventions"][0]["economic_entry_method"] = "FIFO"
    _, inputs, _, _ = journal
    decl = await inputs.get((await inputs.append(command(data))).fact_id)
    await execution(journal, decl, quantity="-1", price="80000")
    point = project_pending_claims_at(await capture(journal, decl), valuation_at=END)
    assert point.selected_payments_valid and len(point.close_pools) == 1
    assert amount(point.close_pools[0].expected_economic) == 0
    assert amount(point.native_totals[0].pending_net) == 0 and point.all_new_close_pools_settled


async def test_actual_quantized_inverse_settlement_removes_claim_without_rounding_tail(journal):
    manager, inputs, clock, basis = journal
    data, original_position = await boundary_data(journal)
    inverse = dict(
        original_position.fact.specification.model_dump(),
        spec_id="inverse-point",
        payoff="INVERSE",
        settlement_currency="BTC",
        multiplier="1",
    )
    receipt = await basis.append(
        basis_command(position(specification=inverse, lots=[], basis_id="inverse"))
    )
    declared = data["declarations"]
    declared["universe"]["spec_ids"] = [inverse["spec_id"]]
    declared["valuation_policies"][0]["spec_id"] = inverse["spec_id"]
    declared["claims_opening"]["claims"] = []
    declared["economic_conventions"][0].update(
        spec_id=inverse["spec_id"],
        position_basis_fact_id=receipt.fact_id,
        settlement_rounding="PER_CLOSE_QUANTUM",
        settlement_quantum="0.00000001",
        rounding_mode="TOWARD_ZERO",
    )
    decl = await inputs.get((await inputs.append(command(data))).fact_id)
    await execution(journal, decl, "open", quantity="1", price="2", minute=5)
    close = await execution(journal, decl, quantity="-1", price="6")
    cash = await payment(journal, value="0.33333333", currency="BTC")
    choice = await paid_close(journal, decl, cash, [close.fact_id])
    actual = await capture(journal, decl, [choice])
    mid = project_pending_claims_at(actual, valuation_at=NOW + timedelta(minutes=20))
    last = project_pending_claims_at(actual, valuation_at=END)
    assert mid.selected_payments_valid and last.selected_payments_valid
    assert amount(mid.derived_closes[0].claims[0].amount.theoretical_gross) == Fraction(1, 3)
    assert amount(mid.native_totals[0].pending_net) == Fraction(33333333, 10**8)
    assert amount(last.native_totals[0].pending_net) == 0 and last.all_new_close_pools_settled
    assert manager._engine.sync_engine.pool.checkedout() == 0
    assert last.known_as_of == clock[0]


async def test_related_spot_principal_legs_share_one_point_budget_and_do_not_pay_derivative_claims(
    journal,
):
    decl = await opening(journal)
    _, inputs, _, basis = journal
    original = await basis.get(
        decl.fact.declarations.economic_conventions[0].position_basis_fact_id
    )
    spot = dict(
        original.fact.specification.model_dump(),
        spec_id="spot-point",
        payoff="SPOT",
        multiplier="1",
    )
    spot_position = await basis.append(
        basis_command(position(specification=spot, lots=[], basis_id="spot"))
    )
    data = decl.fact.model_dump()
    data["input_id"] = data["declarations"]["universe"]["declaration_id"] = "with-spot"
    data["declarations"]["universe"]["spec_ids"] += (spot["spec_id"],)
    data["declarations"]["valuation_policies"] += (
        dict(
            spec_id=spot["spec_id"],
            settlement_mode="UNKNOWN",
            evidence=EVIDENCE,
        ),
    )
    decl = await inputs.get((await inputs.append(command(data))).fact_id)
    manager, _, clock, _ = journal
    service = FillJournalService(manager, "t", actor_id="actor", clock=lambda: clock[0])
    fill_receipt = await service.append(
        FillImport(
            request_id=uuid4(),
            evidence=EVIDENCE,
            specification=spot,
            fill=dict(
                source="synthetic",
                account_id="a",
                fill_id="spot-buy",
                signed_quantity="1",
                price="100",
                executed_at=NOW + timedelta(minutes=10),
            ),
        )
    )
    base = await add_money(journal, "base", currency="BTC", wallet_delta="1")
    quote = await add_money(journal, "quote", currency="USDT", wallet_delta="-100")
    groups = [
        group(
            [
                allocation(
                    value,
                    name=name,
                    purpose=purpose,
                    spec_id=spot["spec_id"],
                    fill_fact_ids=[fill_receipt.fact_id],
                )
            ],
            name=cash.fact_id,
        )
        for name, value, purpose, cash in [
            ("base", "1", "SPOT_BASE_PRINCIPAL", base),
            ("quote", "-100", "SPOT_QUOTE_PRINCIPAL", quote),
        ]
    ]
    choice = await selected(journal, decl, [base, quote], groups=groups, mappings=[])
    actual = await capture(journal, decl, [choice], additional_positions=[spot_position.fact_id])
    point = project_pending_claims_at(actual, valuation_at=END)
    assert point.selected_payments_valid and len(point.opening.source_events) == 2
    assert point.close_pools == () and amount(point.native_totals[0].pending_net) == 100
    assert all(not row.remaining_issues for row in point.opening.source_events)


async def test_future_fill_from_an_unresolved_source_only_invalidates_later_replay(journal):
    decl = await opening(journal, [])
    await execution(journal, decl, source="unresolved")
    actual = await capture(journal, decl)
    assert project_pending_claims_at(actual, valuation_at=NOW).selected_payments_valid
    with pytest.raises(ValueError, match="close_claim_fill_scope_invalid"):
        project_pending_claims_at(actual, valuation_at=END)


async def test_negative_new_close_is_a_payable_until_the_actual_debit(journal):
    decl = await opening(journal, [])
    close = await execution(journal, decl, price="80000")  # 2400 - 2420 = -20.
    cash = await payment(journal, value="-20")
    chosen = await paid_close(journal, decl, cash, [close.fact_id])
    actual = await capture(journal, decl, [chosen])
    mid = project_pending_claims_at(actual, valuation_at=NOW + timedelta(minutes=20))
    last = project_pending_claims_at(actual, valuation_at=END)
    assert mid.selected_payments_valid and amount(mid.native_totals[0].pending_net) == -20
    assert amount(mid.native_totals[0].pending_gross_magnitude) == 20
    assert last.all_new_close_pools_settled and amount(last.native_totals[0].pending_net) == 0


async def test_unknown_economic_convention_is_not_a_flat_zero_result(journal):
    decl = await opening(journal, [])
    data = decl.fact.model_dump()
    data["input_id"] = data["declarations"]["universe"]["declaration_id"] = "unknown"
    data["declarations"]["economic_conventions"][0]["economic_entry_method"] = "UNKNOWN"
    _, inputs, _, _ = journal
    unknown = await inputs.get((await inputs.append(command(data))).fact_id)
    point = project_pending_claims_at(await capture(journal, unknown), valuation_at=END)
    assert point.native_totals is None and not point.selected_payments_valid
    assert any("convention_unsupported_or_missing" in issue for issue in point.issues)


@pytest.mark.parametrize("method", ["AVG_COST", "FIFO"])
@pytest.mark.parametrize("payoff", ["LINEAR", "INVERSE"])
@pytest.mark.parametrize("price", ["1", "2", "6"])
@pytest.mark.parametrize("rounding", ["EXACT", "PER_CLOSE_QUANTUM"])
async def test_shared_pool_extraction_preserves_independent_original_v2_outputs(
    method, payoff, price, rounding
):
    path = Path(oracle.__file__)
    assert (
        sha256(path.read_bytes()).hexdigest()
        == "e5cfdf415f6dc4b7e02d475bd4b05a447679324b790e94339c1474ab52d379ae"
    )
    d, p = context(
        method=method,
        payoff=payoff,
        rounding=rounding,
        quantum="0.00000001" if rounding == "PER_CLOSE_QUANTUM" else None,
        rounding_mode="TOWARD_ZERO" if rounding == "PER_CLOSE_QUANTUM" else None,
    )
    fills = [fill(p, 1, "1", "2"), fill(p, 2, "-1", price)]
    # Independent expected source payoff and explicit source precision.
    exact = (
        Fraction(1, 2) - Fraction(1, int(price))
        if payoff == "INVERSE"
        else Fraction(int(price) - 2)
    )
    paid = Fraction(int(exact * 10**8), 10**8) if rounding == "PER_CLOSE_QUANTUM" else exact
    # Exact inverse thirds remain unpaid to avoid inventing a finite Decimal receipt.
    denominator = paid.denominator
    for factor in (2, 5):
        while denominator % factor == 0:
            denominator //= factor
    has_payment = denominator == 1
    with localcontext() as ctx:
        ctx.prec = 50
        value = str(Decimal(paid.numerator) / Decimal(paid.denominator)) if has_payment else None
    choices = [realized(d, value)] if has_payment else []
    events = (
        [old_cash(value=value, currency=p.fact.specification.settlement_currency)]
        if has_payment
        else []
    )
    kwargs = dict(
        cash_events=events,
        specifications=[p.fact.specification],
        fills=fills,
        positions=[p],
        as_of=LEGACY_END,
        known_as_of=KNOWN,
    )
    old = oracle.match_source_close_settlements(d, choices, **kwargs)
    new = match_source_close_settlements(d, choices, **kwargs)
    assert asdict(new) == asdict(old)
    assert amount(new.derived_closes[0].claims[0].amount.economic_amount) == paid
    assert new.all_scoped_new_close_pools_settled is (has_payment or paid == 0)


@pytest.mark.parametrize("method,value", [("AVG_COST", "100"), ("FIFO", "150")])
async def test_legacy_oracle_preserves_actual_cost_method_difference(method, value):
    d, p = context(
        method=method,
        lots=[
            dict(lot_id="first", signed_quantity="1", entry_price="100"),
            dict(lot_id="second", signed_quantity="1", entry_price="200"),
        ],
    )
    close = fill(p, 1, "-1", "250")
    choice = realized(d, value, ids=[close.fact_id])
    kwargs = dict(
        cash_events=[old_cash(value=value)],
        specifications=[p.fact.specification],
        fills=[close],
        positions=[p],
        as_of=LEGACY_END,
        known_as_of=KNOWN,
    )
    expected = oracle.match_source_close_settlements(d, [choice], **kwargs)
    actual = match_source_close_settlements(d, [choice], **kwargs)
    assert asdict(expected) == asdict(actual)
    assert amount(actual.pools[0].expected_economic) == Fraction(value)
    assert actual.all_scoped_new_close_pools_settled


@pytest.mark.parametrize("paid,valid", [("20", True), ("60", False), ("-1", False)])
async def test_legacy_oracle_preserves_partial_and_rejected_pool_outputs(paid, valid):
    d, p = context()
    fills = [fill(p, 1, "1", "100"), fill(p, 2, "-1", "150")]
    choice = realized(d, paid)
    kwargs = dict(
        cash_events=[old_cash(value=paid)],
        specifications=[p.fact.specification],
        fills=fills,
        positions=[p],
        as_of=LEGACY_END,
        known_as_of=KNOWN,
    )
    expected = oracle.match_source_close_settlements(d, [choice], **kwargs)
    actual = match_source_close_settlements(d, [choice], **kwargs)
    assert asdict(expected) == asdict(actual)
    assert actual.selected_allocations_within_economic_budgets is valid
    assert not actual.all_scoped_new_close_pools_settled
