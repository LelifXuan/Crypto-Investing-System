"""Opening claims, gross component budgets and classification-version conflicts."""

from dataclasses import asdict
from datetime import timedelta
from decimal import Inexact, localcontext
from fractions import Fraction

import pytest
from test_execution_close_claims import END, KNOWN, amount, context, retained
from test_execution_report_contracts import EVIDENCE, NOW
from test_execution_report_journal import basis_journal as basis_journal
from test_execution_report_journal import journal as journal
from test_execution_settlement import allocation, component, group

from app.schemas.execution_cash import CashEventInput, StoredCashEvent
from app.schemas.execution_import import body_hash
from app.services.execution_opening_claims import reconcile_opening_claims


def opening(*amounts, complete=True):
    d, p = context()
    data = d.fact.model_dump()
    data["declarations"]["claims_opening"]["complete_account_claim_set"] = complete
    data["declarations"]["claims_opening"]["claims"] = [
        dict(
            claim_id="claim-" + str(i),
            source="synthetic",
            source_claim_id="source-" + str(i),
            spec_id=p.fact.specification.spec_id,
            currency="USDT",
            signed_amount=value,
            evidence=EVIDENCE,
        )
        for i, value in enumerate(amounts)
    ]
    return retained(data), p


def cash(name="cash", value="40", **changes):
    event = CashEventInput.model_validate(
        dict(
            kind="SETTLEMENT",
            source="synthetic",
            account_id="a",
            event_id=name,
            currency="USDT",
            wallet_delta=value,
            effective_at=NOW + timedelta(minutes=30),
        )
        | changes
    )
    return StoredCashEvent(
        sequence=1,
        fact_id=name,
        event=event,
        known_at=END,
        recorded_by="actor",
        economic_hash=body_hash(event),
    )


def selection(d, groups=None, *, mappings=None, name="selection", **changes):
    groups = groups if groups is not None else [group([allocation("40", purpose="OTHER")])]
    data = (
        dict(
            selection_id=name,
            account_id="a",
            source="classification",
            from_exclusive=NOW,
            through_inclusive=END,
            version="settlement-selection-v2",
            groups=groups,
            claim_mappings=[
                dict(
                    allocation_id="alloc",
                    opening_declaration_fact_id=d.fact_id,
                    opening_claim_id="claim-0",
                )
            ]
            if mappings is None
            else mappings,
        )
        | changes
    )
    return retained(
        dict(
            kind="SETTLEMENT_SELECTION",
            account_id="a",
            source=data["source"],
            input_id=name,
            selection=data,
        )
    )


def evaluate(d, p, selections=(), events=(), **changes):
    return reconcile_opening_claims(
        d,
        selections,
        **(
            dict(
                cash_events=events,
                specifications=[p.fact.specification],
                as_of=END,
                known_as_of=KNOWN,
            )
            | changes
        ),
    )


@pytest.mark.parametrize(
    "initial,payment,residual",
    [("100", "40", 60), ("100", "100", 0), ("-100", "-40", -60), ("-100", "-100", 0)],
)
def test_opening_paid_not_new_pnl_and_original_cash_unchanged(initial, payment, residual):
    d, p = opening(initial)
    event = cash(value=payment)
    chosen = selection(d, [group([allocation(payment, purpose="OTHER")])])
    original = chosen.model_dump_json(), event.model_dump_json()
    result = evaluate(d, p, [chosen], [event])
    assert result.selected_source_amounts_reconciled and not result.issues
    assert amount(result.claims[0].selected_settlement) == Fraction(payment)
    assert amount(result.claims[0].remaining_opening_claim) == residual
    assert amount(result.subtotals[0].remaining_net) == residual
    assert result.events[0].original_source_budget.issues == ("settlement_purpose_unresolved",)
    assert result.events[0].remaining_issues == ()
    assert not {"period_pnl", "realized_pnl", "equity", "new_cash"} & asdict(result).keys()
    assert original == (chosen.model_dump_json(), event.model_dump_json())


def test_gross_payable_is_not_erased_by_zero_net_opening():
    d, p = opening("100", "-100")
    result = evaluate(
        d, p, [selection(d, [group([allocation("100", purpose="OTHER")])])], [cash(value="100")]
    )
    total = result.subtotals[0]
    assert amount(total.opening_net) == 0
    assert amount(total.remaining_net) == -100
    assert amount(total.remaining_gross_magnitude) == 100
    untouched = evaluate(d, p).subtotals[0]
    assert (
        amount(untouched.remaining_net) == 0 and amount(untouched.remaining_gross_magnitude) == 200
    )


def test_net_cash_99_can_settle_gross_claim_100_and_fee_minus_one_once():
    d, p = opening("100")
    chosen = selection(
        d,
        [
            group(
                [
                    allocation("100", purpose="OTHER", component_id="gross"),
                    allocation("-1", purpose="FEE_COMPONENT", name="fee", component_id="fee"),
                ],
                components=[component("gross", "100"), component("fee", "-1")],
            )
        ],
    )
    result = evaluate(d, p, [chosen], [cash(value="99")])
    assert result.selected_source_amounts_reconciled
    assert amount(result.claims[0].selected_settlement) == 100
    assert amount(result.events[0].original_source_budget.selected_source_delta) == 99
    assert amount(result.events[0].original_source_budget.allocated_net) == 99


@pytest.mark.parametrize(
    "mutation,error",
    [
        ("overcash", "allocation_budget_exceeded"),
        ("wrongnet", "component_net_mismatch"),
        ("wrongsign", "aggregate_budget_exceeded"),
    ],
)
def test_cash_and_claim_budgets_both_recomputed_not_trusted_from_import(mutation, error):
    d, p = opening("100")
    event = cash(value="-40" if mutation == "wrongsign" else "40")
    if mutation == "wrongnet":
        chosen = selection(
            d,
            [
                group(
                    [allocation("40", purpose="OTHER", component_id="gross")],
                    components=[component("gross", "41")],
                )
            ],
        )
    else:
        chosen = selection(
            d, [group([allocation("50" if mutation == "overcash" else "-40", purpose="OTHER")])]
        )
    with pytest.raises(ValueError, match=error):
        evaluate(d, p, [chosen], [event])


def test_incomplete_component_set_cannot_reduce_the_opening_claim():
    d, p = opening("100")
    chosen = selection(
        d,
        [
            group(
                [allocation("40", purpose="OTHER", component_id="partial")],
                components=[component("partial", "40")],
                complete=False,
            )
        ],
    )
    result = evaluate(d, p, [chosen], [cash()])
    assert not result.selected_source_amounts_reconciled
    assert amount(result.claims[0].selected_settlement) == 0
    assert amount(result.claims[0].remaining_opening_claim) == 100
    assert "settlement_component_set_incomplete:cash" in result.issues


def test_unmapped_other_and_unclassified_cash_are_retained_as_issues():
    d, p = opening("100")
    selected = selection(d, mappings=[])
    result = evaluate(d, p, [selected], [cash(), cash("unclassified", "60")])
    assert "settlement_purpose_unresolved:cash" in result.issues
    assert "opening_claim_cash_classification_missing:unclassified" in result.issues
    assert amount(result.claims[0].remaining_opening_claim) == 100


def test_partial_known_mapping_does_not_hide_an_unresolved_other_allocation():
    d, p = opening("100")
    chosen = selection(
        d,
        [
            group(
                [
                    allocation("30", purpose="OTHER"),
                    allocation("10", purpose="OTHER", name="unknown"),
                ]
            )
        ],
    )
    result = evaluate(d, p, [chosen], [cash()])
    assert amount(result.claims[0].remaining_opening_claim) == 70
    assert "settlement_purpose_unresolved:cash" in result.issues
    assert not result.selected_source_amounts_reconciled


def test_fragment_budget_is_shared_across_independent_selection_facts():
    d, p = opening("100")
    first = selection(d, [group([allocation("60", purpose="OTHER")])])
    second = selection(
        d, [group([allocation("40", purpose="OTHER")], name="cash-two")], name="second"
    )
    result = evaluate(d, p, [second, first], [cash(value="60"), cash("cash-two", "40")])
    assert result.selected_source_amounts_reconciled
    assert amount(result.claims[0].remaining_opening_claim) == 0
    third = selection(
        d, [group([allocation("1", purpose="OTHER")], name="cash-three")], name="third"
    )
    with pytest.raises(ValueError, match="aggregate_budget_exceeded"):
        evaluate(
            d,
            p,
            [first, second, third],
            [cash(value="60"), cash("cash-two", "40"), cash("cash-three", "1")],
        )


def test_two_classification_versions_cannot_both_consume_the_same_cash():
    d, p = opening("100")
    with pytest.raises(ValueError, match="cash_classified_twice"):
        evaluate(d, p, [selection(d), selection(d, name="version-two")], [cash()])
    chosen = selection(d)
    with pytest.raises(ValueError, match="duplicate_selection"):
        evaluate(d, p, [chosen, chosen], [cash()])


def test_source_overlap_is_checked_across_selection_documents():
    d, p = opening("100", "100")
    raw = d.fact.model_dump()
    raw["declarations"]["claims_opening"]["claims"][1]["source"] = "second-source"
    d = retained(raw)
    first = selection(d)
    link = dict(
        allocation_id="alloc", opening_declaration_fact_id=d.fact_id, opening_claim_id="claim-1"
    )
    second = selection(
        d,
        [group([allocation("40", purpose="OTHER")], name="cash-two")],
        name="second",
        mappings=[link],
    )
    result = evaluate(d, p, [first, second], [cash(), cash("cash-two", source="second-source")])
    assert "opening_claim_source_overlap_unresolved:USDT" in result.issues
    assert not result.selected_source_amounts_reconciled


@pytest.mark.parametrize(
    "mutation,error",
    [
        ("source", "mapping_dimension"),
        ("currency", "mapping_dimension"),
        ("instrument", "mapping_dimension"),
        ("claim", "reference_missing"),
        ("declaration", "declaration_reference"),
        ("corrupt_cash", "cash_corrupt"),
        ("cash_not_known", "cash_scope"),
        ("cash_before_opening", "cash_scope"),
        ("selection_before_cash", "precedes_cash_knowledge"),
        ("selection_not_known", "selection_knowledge"),
    ],
)
def test_retained_reference_and_dimension_failures_do_not_pay_claims(mutation, error):
    d, p = opening("100")
    event, chosen = cash(), selection(d)
    if mutation in {"source", "currency", "instrument"}:
        event = cash(
            **{
                dict(source="source", currency="currency", instrument="instrument_id")[
                    mutation
                ]: "other"
            }
        )
    elif mutation in {"claim", "declaration"}:
        raw = chosen.fact.model_dump()
        raw["selection"]["claim_mappings"][0][
            "opening_claim_id" if mutation == "claim" else "opening_declaration_fact_id"
        ] = "missing"
        chosen = retained(raw)
    elif mutation == "corrupt_cash":
        event = event.model_copy(update={"economic_hash": "b" * 64})
    elif mutation == "cash_not_known":
        event = event.model_copy(update={"known_at": KNOWN + timedelta(seconds=1)})
    elif mutation == "cash_before_opening":
        event = cash(effective_at=NOW)
    elif mutation == "selection_before_cash":
        event = event.model_copy(update={"known_at": END + timedelta(seconds=1)})
    else:
        chosen = chosen.model_copy(update={"known_at": KNOWN + timedelta(seconds=1)})
    with pytest.raises(ValueError, match=error):
        evaluate(d, p, [chosen], [event])


def test_missing_cash_and_incomplete_opening_do_not_become_zero_risk_success():
    d, p = opening("100", complete=False)
    result = evaluate(d, p, [selection(d)])
    assert "settlement_cash_fact_missing:cash" in result.issues
    assert "opening_claim_set_declared_incomplete" in result.issues
    assert amount(result.claims[0].remaining_opening_claim) == 100


def test_exact_low_context_and_deterministic_ordered_capture():
    d, p = opening("0.000000000000000003")
    event = cash(value="0.000000000000000001")
    chosen = selection(d, [group([allocation("0.000000000000000001", purpose="OTHER")])])
    expected = evaluate(d, p, [chosen], [event])
    with localcontext() as ctx:
        ctx.prec = 2
        ctx.traps[Inexact] = True
        actual = evaluate(d, p, [chosen], [event])
    assert actual == expected
    assert amount(actual.claims[0].remaining_opening_claim) == Fraction(2, 10**18)


@pytest.mark.parametrize(
    "mutation,error",
    [
        ("cash", "duplicate_cash"),
        ("raw_cash", "retained_cash"),
        ("spec", "specification_scope"),
        ("v1", "v2_selection"),
    ],
)
def test_input_boundaries_require_actual_versions_and_dimensions(mutation, error):
    d, p = opening("100")
    chosen, events, kwargs = selection(d), [cash()], {}
    if mutation == "cash":
        events *= 2
    elif mutation == "raw_cash":
        events = [events[0].model_dump()]
    elif mutation == "spec":
        kwargs["specifications"] = []
    else:
        raw = chosen.fact.model_dump()
        del raw["selection"]["version"]
        del raw["selection"]["claim_mappings"]
        chosen = retained(raw)
    with pytest.raises(ValueError, match=error):
        evaluate(d, p, [chosen], events, **kwargs)


@pytest.mark.asyncio
async def test_real_journal_inputs_drive_source_budget_and_partial_claim_balance(journal):
    from test_execution_boundary_journal import append_settlement, boundary_data, linked_selection
    from test_execution_report_contracts import command

    _, service, clock, _ = journal
    data, position = await boundary_data(journal)
    receipt = await service.append(command(data))
    d = await service.get(receipt.fact_id)
    event = await append_settlement(journal)
    fact = linked_selection(d.fact_id, event.fact_id)
    # The v2 selection can cover a longer cash journal than the current report;
    # keep this actual selection exactly inside the declared account scope.
    fact["selection"]["through_inclusive"] = d.fact.declarations.universe.through_inclusive
    selected_receipt = await service.append(command(fact))
    chosen = await service.get(selected_receipt.fact_id)
    before = event.model_dump_json(), chosen.model_dump_json()
    result = evaluate(
        d,
        position,
        [chosen],
        [event],
        as_of=d.fact.declarations.universe.through_inclusive,
        known_as_of=clock[0],
    )
    assert result.selected_source_amounts_reconciled
    assert amount(result.claims[0].remaining_opening_claim) == 60
    assert before == (event.model_dump_json(), chosen.model_dump_json())
