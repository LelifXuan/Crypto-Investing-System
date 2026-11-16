"""Economic close pools, opening claims, source rounding and real SQL facts."""

from dataclasses import asdict
from fractions import Fraction

import pytest
from test_execution_close_claims import END, KNOWN, amount, context, fill
from test_execution_opening_claims import cash, opening, selection
from test_execution_report_journal import basis_journal as basis_journal
from test_execution_report_journal import journal as journal
from test_execution_settlement import allocation, component, group

from app.services.execution_close_settlements import match_source_close_settlements


def evaluate(d, p, fills=(), choices=(), cash_events=(), **changes):
    return match_source_close_settlements(
        d,
        choices,
        **(
            dict(
                positions=[p],
                specifications=[p.fact.specification],
                fills=fills,
                cash_events=cash_events,
                as_of=END,
                known_as_of=KNOWN,
            )
            | changes
        ),
    )


def realized(d, amount="50", *, ids=("fill-2",), name="selection", cash_id="cash"):
    return selection(
        d,
        [
            group(
                [
                    allocation(
                        amount,
                        purpose="DERIVATIVE_REALIZED",
                        spec_id="btc",
                        fill_fact_ids=list(ids),
                    )
                ],
                name=cash_id,
            )
        ],
        mappings=[],
        name=name,
    )


@pytest.mark.parametrize("method,value", [("AVG_COST", "100"), ("FIFO", "150")])
def test_source_method_not_accounting_method_controls_which_payment_is_complete(method, value):
    d, p = context(
        method=method,
        lots=[
            dict(lot_id="one", signed_quantity="1", entry_price="100"),
            dict(lot_id="two", signed_quantity="1", entry_price="200"),
        ],
    )
    close = fill(p, 1, "-1", "250")
    chosen = realized(d, value, ids=[close.fact_id])
    result = evaluate(d, p, [close], [chosen], [cash(value=value)])
    assert (
        result.selected_allocations_within_economic_budgets
        and result.all_scoped_new_close_pools_settled
    )
    assert amount(result.pools[0].expected_economic) == Fraction(value)
    assert amount(result.pools[0].remaining_selected_close_amount) == 0
    if method == "AVG_COST":
        wrong = evaluate(
            d, p, [close], [realized(d, "150", ids=[close.fact_id])], [cash(value="150")]
        )
        assert not wrong.selected_allocations_within_economic_budgets
        assert "source_close_economic_budget_exceeded:btc" in wrong.issues
        assert wrong.pools[0].remaining_selected_close_amount is None


def test_inverse_quantized_payment_is_fully_settled_without_tail_claim():
    d, p = context(
        payoff="INVERSE",
        rounding="PER_CLOSE_QUANTUM",
        quantum="0.00000001",
        rounding_mode="TOWARD_ZERO",
    )
    fills = [fill(p, 1, "1", "2"), fill(p, 2, "-1", "6")]
    chosen = realized(d, "0.33333333")
    result = evaluate(d, p, fills, [chosen], [cash(value="0.33333333", currency="BTC")])
    assert result.all_scoped_new_close_pools_settled
    assert amount(result.derived_closes[0].claims[0].amount.theoretical_gross) == Fraction(1, 3)
    assert amount(result.pools[0].remaining_selected_close_amount) == 0


def test_partial_fragments_share_one_economic_pool_across_selection_documents():
    d, p = context()
    fills = [fill(p, 1, "1", "100"), fill(p, 2, "-1", "150")]
    first, second = realized(d, "20"), realized(d, "30", name="second", cash_id="cash-two")
    partial = evaluate(d, p, fills, [first], [cash(value="20")])
    assert (
        partial.selected_allocations_within_economic_budgets
        and not partial.all_scoped_new_close_pools_settled
    )
    assert amount(partial.pools[0].remaining_selected_close_amount) == 30
    complete = evaluate(d, p, fills, [first, second], [cash(value="20"), cash("cash-two", "30")])
    assert complete.all_scoped_new_close_pools_settled and len(complete.pools) == 1
    assert len(complete.pools[0].allocation_keys) == 2
    assert complete == evaluate(
        d, p, fills, [second, first], [cash("cash-two", "30"), cash(value="20")]
    )
    assert complete == evaluate(
        d, p, list(reversed(fills)), [first, second], [cash(value="20"), cash("cash-two", "30")]
    )


def test_opening_receivable_payment_and_new_close_payment_remain_separate():
    d, p = opening("100")
    fills = [fill(p, 1, "1", "100"), fill(p, 2, "-1", "150")]
    opening_payment = selection(d, [group([allocation("100", purpose="OTHER")])])
    new_payment = realized(d, "50", name="new-payment", cash_id="cash-two")
    result = evaluate(
        d, p, fills, [opening_payment, new_payment], [cash(value="100"), cash("cash-two", "50")]
    )
    assert result.all_scoped_new_close_pools_settled
    assert amount(result.opening_claims.claims[0].remaining_opening_claim) == 0
    assert amount(result.opening_claims.claims[0].selected_settlement) == 100
    assert amount(result.pools[0].expected_economic) == 50
    assert not {"period_pnl", "equity", "fees", "wallet_balance"} & asdict(result).keys()


def test_multiple_same_sign_closes_can_share_one_explicit_payment_pool():
    d, p = context()
    fills = [fill(p, 1, "2", "100"), fill(p, 2, "-1", "120"), fill(p, 3, "-1", "130")]
    result = evaluate(
        d, p, fills, [realized(d, "50", ids=["fill-2", "fill-3"])], [cash(value="50")]
    )
    assert (
        result.all_scoped_new_close_pools_settled
        and amount(result.pools[0].expected_economic) == 50
    )


def test_overlapping_pool_sets_cannot_claim_the_same_close_twice():
    d, p = context()
    fills = [fill(p, 1, "2", "100"), fill(p, 2, "-1", "120"), fill(p, 3, "-1", "130")]
    first = realized(d, "50", ids=["fill-2", "fill-3"])
    second = realized(d, "20", ids=["fill-2"], name="second", cash_id="cash-two")
    result = evaluate(d, p, fills, [first, second], [cash(value="50"), cash("cash-two", "20")])
    assert not result.all_scoped_new_close_pools_settled
    assert all(not pool.valid for pool in result.pools)
    assert "source_close_overlapping_pools:btc" in result.issues


def test_opposite_sign_close_claims_cannot_be_erased_by_one_zero_net_allocation():
    d, p = context()
    fills = [fill(p, 1, "2", "100"), fill(p, 2, "-1", "150"), fill(p, 3, "-1", "50")]
    bad = evaluate(d, p, fills, [realized(d, "0", ids=["fill-2", "fill-3"])], [cash(value="0")])
    assert not bad.all_scoped_new_close_pools_settled
    assert "source_close_mixed_sign_pool_requires_gross_components:btc" in bad.issues
    chosen = selection(
        d,
        [
            group(
                [
                    allocation(
                        "50",
                        name="profit",
                        purpose="DERIVATIVE_REALIZED",
                        spec_id="btc",
                        fill_fact_ids=["fill-2"],
                        component_id="profit",
                    ),
                    allocation(
                        "-50",
                        name="loss",
                        purpose="DERIVATIVE_REALIZED",
                        spec_id="btc",
                        fill_fact_ids=["fill-3"],
                        component_id="loss",
                    ),
                ],
                components=[component("profit", "50"), component("loss", "-50")],
            )
        ],
        mappings=[],
    )
    good = evaluate(d, p, fills, [chosen], [cash(value="0")])
    assert good.all_scoped_new_close_pools_settled and len(good.pools) == 2


def test_opposite_sign_payment_fragments_cannot_cancel_to_fake_a_zero_close_budget():
    d, p = context()
    fills = [fill(p, 1, "1", "100"), fill(p, 2, "-1", "100")]
    positive = realized(d, "50")
    negative = realized(d, "-50", name="negative", cash_id="cash-two")
    result = evaluate(
        d, p, fills, [positive, negative], [cash(value="50"), cash("cash-two", "-50")]
    )
    assert "source_close_economic_budget_exceeded:btc" in result.issues
    assert not result.all_scoped_new_close_pools_settled


def test_negative_payment_is_not_a_fragment_of_a_positive_profit_claim():
    d, p = context()
    fills = [fill(p, 1, "1", "100"), fill(p, 2, "-1", "150")]
    result = evaluate(d, p, fills, [realized(d, "-10")], [cash(value="-10")])
    assert "source_close_payment_sign_mismatch:btc" in result.issues
    assert not result.pools[0].valid


def test_source_net_fee_is_not_added_to_the_gross_close_expected_amount():
    d, p = context()
    fills = [fill(p, 1, "1", "100"), fill(p, 2, "-1", "150")]
    chosen = selection(
        d,
        [
            group(
                [
                    allocation(
                        "50",
                        purpose="DERIVATIVE_REALIZED",
                        spec_id="btc",
                        fill_fact_ids=["fill-2"],
                        component_id="gross",
                    ),
                    allocation("-1", purpose="FEE_COMPONENT", name="fee", component_id="fee"),
                ],
                components=[component("gross", "50"), component("fee", "-1")],
            )
        ],
        mappings=[],
    )
    result = evaluate(d, p, fills, [chosen], [cash(value="49")])
    assert result.all_scoped_new_close_pools_settled
    assert amount(result.pools[0].expected_economic) == 50
    assert (
        amount(result.opening_claims.events[0].original_source_budget.selected_source_delta) == 49
    )


@pytest.mark.parametrize(
    "mutation,issue",
    [
        ("open_fill", "reference_not_a_scoped_economic_close"),
        ("cash_source", "cash_source_mismatch"),
        ("unallocated", "source_event_unreconciled"),
        ("missing_position", "position_missing"),
        ("unknown", "convention_unsupported_or_missing"),
    ],
)
def test_incomplete_or_unsupported_paths_keep_known_data_without_claiming_settlement(
    mutation, issue
):
    d, p = context(method="UNKNOWN" if mutation == "unknown" else "AVG_COST")
    fills = [fill(p, 1, "1", "100"), fill(p, 2, "-1", "150")]
    chosen = realized(d, "50", ids=["fill-1"] if mutation == "open_fill" else ["fill-2"])
    event = cash(
        value="60" if mutation == "unallocated" else "50",
        source="other" if mutation == "cash_source" else "synthetic",
    )
    changes = dict(positions=[]) if mutation == "missing_position" else {}
    result = evaluate(d, p, fills, [chosen], [event], **changes)
    assert not result.all_scoped_new_close_pools_settled
    assert any(issue in text for text in result.issues)


def test_unpaid_closes_remain_visible_and_zero_profit_close_is_not_missing():
    d, p = context()
    fills = [fill(p, 1, "2", "100"), fill(p, 2, "-1", "150"), fill(p, 3, "-1", "100")]
    result = evaluate(d, p, fills)
    assert (
        result.selected_allocations_within_economic_budgets
        and not result.all_scoped_new_close_pools_settled
    )
    assert [amount(pool.remaining_selected_close_amount) for pool in result.pools] == [50, 0]


@pytest.mark.asyncio
async def test_real_registered_fills_and_v2_selection_replay_to_exact_economic_match(journal):
    from uuid import uuid4

    from test_execution_boundary_journal import append_settlement, boundary_data
    from test_execution_report_contracts import EVIDENCE, command

    from app.schemas.execution_import import FillImport
    from app.services.execution_journal import FillJournalService

    manager, service, clock, _ = journal
    data, position = await boundary_data(journal)
    # Existing fixture has an initial nonzero position. Use an explicit source
    # convention and calculate its actual close rather than injecting a profit.
    data["declarations"]["claims_opening"]["claims"] = []
    convention = data["declarations"]["economic_conventions"][0]
    convention.update(
        source="synthetic",
        settlement_rounding="PER_CLOSE_QUANTUM",
        settlement_quantum="0.00000001",
        rounding_mode="TOWARD_ZERO",
    )
    d = await service.get((await service.append(command(data))).fact_id)
    ledger = FillJournalService(manager, "t", actor_id="actor", clock=lambda: clock[0])
    close = fill(position, 1, "-1", "110")
    close_request = FillImport(
        request_id=uuid4(),
        fill=close.fill,
        specification=position.fact.specification,
        evidence=EVIDENCE,
    )
    receipt = await ledger.append(close_request)
    stored = await ledger.get(receipt.fact_id)
    from app.services.execution_close_claims import derive_economic_close_claims

    trace = derive_economic_close_claims(d, position, [stored], as_of=END, known_as_of=clock[0])
    expected = trace.claims[0].amount.economic_amount.decimal
    event = await append_settlement(journal, expected)
    spec_id = position.fact.specification.spec_id
    chosen = selection(
        d,
        [
            group(
                [
                    allocation(
                        expected,
                        purpose="DERIVATIVE_REALIZED",
                        spec_id=spec_id,
                        fill_fact_ids=[stored.fact_id],
                    )
                ],
                name=event.fact_id,
            )
        ],
        mappings=[],
    )
    imported = await service.get((await service.append(command(chosen.fact.model_dump()))).fact_id)
    result = evaluate(d, position, [stored], [imported], [event], known_as_of=clock[0])
    assert result.all_scoped_new_close_pools_settled
    assert amount(result.pools[0].remaining_selected_close_amount) == 0
    assert result.derived_closes[0].replay_fill_fact_ids == (stored.fact_id,)
