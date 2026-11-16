"""A netted cash fee changes inventory without creating a second cash fact."""

from dataclasses import asdict, replace
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction

import pytest
from test_execution_settlement import (
    END,
    KNOWN,
    NOW,
    SPOT,
    allocation,
    cash,
    component,
    fill,
    group,
    selection,
)

from app.domain.execution.cash import project_cash
from app.domain.execution.contracts import Execution, InstrumentTerms, OpeningBasis, Valuation
from app.domain.execution.inventory import AllocatedSettlementFee, replay_spot_inventory
from app.services.execution_inventory import settlement_inventory_fees


def case():
    f = fill(spec=SPOT)
    g = group(
        [
            allocation(
                "1",
                name="principal",
                component_id="p",
                purpose="SPOT_BASE_PRINCIPAL",
                spec_id="btc-spot",
            ),
            allocation(
                "-0.01", name="fee", component_id="f", purpose="FEE_COMPONENT", spec_id="btc-spot"
            ),
        ],
        name="base",
        components=[component("p", "1"), component("f", "-0.01")],
    )
    quote = group(
        [allocation("-100", name="quote", purpose="SPOT_QUOTE_PRINCIPAL", spec_id="btc-spot")],
        name="quote",
    )
    s = selection([g, quote])
    events = (cash("base", "0.99", "BTC"), cash("quote", "-100"))
    terms = InstrumentTerms(**f.specification.model_dump())
    value = Valuation(
        "fee-mark", terms.spec_id, events[0].event.effective_at, events[0].known_at, Decimal(120)
    )
    return s, events, f, terms, value


def build(s, events, f, terms, value, **changes):
    kwargs = dict(
        accepted_at=KNOWN,
        recorded_by="server",
        known_as_of=KNOWN,
        cash_events=events,
        fills=(f,),
        valuations={"fee": value},
    )
    kwargs.update(changes)
    return settlement_inventory_fees(terms, s, **kwargs)


def rational(value):
    return Fraction(value.numerator, value.denominator)


@pytest.mark.parametrize("method", ["FIFO", "AVG_COST"])
def test_netted_base_fee_preserves_source_and_updates_inventory_once(method):
    s, events, f, terms, value = case()
    original = tuple(row.model_dump_json() for row in events)
    fees = build(s, events, f, terms, value)
    assert len(fees) == 1 and isinstance(fees[0], AllocatedSettlementFee)
    assert fees[0].event.kind == "SETTLEMENT"
    assert fees[0].event.wallet_delta == Decimal("0.99")
    assert fees[0].signed_base_delta == Decimal("-0.01")
    opening = OpeningBasis("opening", "a", terms.spec_id, NOW, NOW, ())
    execution = Execution(**f.fill.model_dump(), spec_id=terms.spec_id, known_at=f.known_at)
    result = replay_spot_inventory(
        terms, opening, (execution,), fees, as_of=END, known_as_of=KNOWN, method=method
    )
    assert rational(result.inventory_quantity) == Fraction(99, 100)
    step = result.fee_steps[0]
    assert (step.source_event_kind, step.cash_fact_id, step.selection_id, step.allocation_id) == (
        "SETTLEMENT",
        "base",
        s.selection_id,
        "fee",
    )
    assert rational(step.fee_expense_quote) == Fraction(6, 5)
    wallet = project_cash(
        "a", tuple(row.event.domain(row.known_at) for row in events), as_of=END, known_as_of=KNOWN
    )
    assert {row.currency: rational(row.known_wallet_change) for row in wallet.native} == {
        "BTC": Fraction(99, 100),
        "USDT": -100,
    }
    assert tuple(row.model_dump_json() for row in events) == original
    assert execution.key == (f.fill.source, f.fill.account_id, f.fill.fill_id)


def test_unscoped_fee_cannot_be_assigned_to_an_arbitrary_spot_cost_book():
    s, events, f, terms, value = case()
    g = s.groups[0]
    unscoped = g.allocations[1].model_copy(update={"spec_id": None})
    s = s.model_copy(
        update={
            "groups": (
                g.model_copy(update={"allocations": (g.allocations[0], unscoped)}),
                s.groups[1],
            )
        }
    )
    with pytest.raises(ValueError, match="fee_scope_required"):
        build(s, events, f, terms, value)


def test_incomplete_or_unseen_settlement_must_not_create_inventory_instructions():
    s, events, f, terms, value = case()
    late = events[0].model_copy(update={"known_at": KNOWN + timedelta(seconds=1)})
    with pytest.raises(ValueError, match="selection_unreconciled"):
        build(s, (late, events[1]), f, terms, value)
    partial = s.groups[0].model_copy(update={"components_complete": False})
    with pytest.raises(ValueError, match="selection_unreconciled"):
        build(s.model_copy(update={"groups": (partial, s.groups[1])}), events, f, terms, value)


@pytest.mark.parametrize("values", [{}, {"extra": "not-a-valuation"}])
def test_fee_valuation_must_cover_exact_selected_allocation_ids(values):
    s, events, f, terms, value = case()
    with pytest.raises(ValueError, match="valuation_selection_mismatch"):
        build(s, events, f, terms, value, valuations=values)


def test_duplicate_reference_is_idempotent_but_inconsistent_provenance_conflicts():
    s, events, f, terms, value = case()
    (fee,) = build(s, events, f, terms, value)
    opening = OpeningBasis("opening", "a", terms.spec_id, NOW, NOW, ())
    execution = Execution(**f.fill.model_dump(), spec_id=terms.spec_id, known_at=f.known_at)
    args = dict(as_of=END, known_as_of=KNOWN, method="FIFO")
    one = replay_spot_inventory(terms, opening, (execution,), (fee,), **args)
    assert replay_spot_inventory(terms, opening, (execution,), (fee, fee), **args) == one
    with pytest.raises(ValueError, match="fee_identity_conflict"):
        replay_spot_inventory(
            terms, opening, (execution,), (fee, replace(fee, selection_id="other")), **args
        )


def test_bridge_rejects_matching_spec_id_with_changed_terms():
    s, events, f, terms, value = case()
    with pytest.raises(ValueError, match="specification_mismatch"):
        build(s, events, f, replace(terms, instrument_id="other-instrument"), value)


def test_malformed_instruction_cannot_claim_an_independent_fee_is_settlement():
    s, events, f, terms, value = case()
    (fee,) = build(s, events, f, terms, value)
    with pytest.raises(ValueError, match="actual_settlement_event_required"):
        replace(fee, event=replace(fee.event, kind="FEE"))
    with pytest.raises(ValueError, match="decimal_required"):
        replace(fee, signed_base_delta=0.01)
    assert "equity" not in asdict(fee)


def test_split_fee_allocations_share_budget_but_keep_distinct_ordered_references():
    s, events, f, terms, value = case()
    g = s.groups[0]
    first = g.allocations[1].model_copy(
        update={"allocation_id": "fee1", "wallet_delta": Decimal("-0.004")}
    )
    second = g.allocations[1].model_copy(
        update={"allocation_id": "fee2", "wallet_delta": Decimal("-0.006")}
    )
    s = s.model_copy(
        update={
            "groups": (
                g.model_copy(update={"allocations": (g.allocations[0], first, second)}),
                s.groups[1],
            )
        }
    )
    fees = build(
        s,
        events,
        f,
        terms,
        value,
        valuations={"fee1": value, "fee2": value},
        orders={"fee1": 1, "fee2": 2},
    )
    opening = OpeningBasis("opening", "a", terms.spec_id, NOW, NOW, ())
    execution = Execution(**f.fill.model_dump(), spec_id=terms.spec_id, known_at=f.known_at)
    result = replay_spot_inventory(
        terms, opening, (execution,), fees, as_of=END, known_as_of=KNOWN, method="FIFO"
    )
    assert rational(result.inventory_quantity) == Fraction(99, 100)
    assert [row.allocation_id for row in result.fee_steps] == ["fee1", "fee2"]


def test_bridge_revalidates_forged_selection_instead_of_using_unchecked_original():
    from pydantic import ValidationError

    s, events, f, terms, value = case()
    g = s.groups[0].model_copy(update={"components_complete": "true"})
    with pytest.raises(ValidationError):
        build(s.model_copy(update={"groups": (g, s.groups[1])}), events, f, terms, value)


def test_orders_cannot_refer_to_unselected_allocation():
    s, events, f, terms, value = case()
    with pytest.raises(ValueError, match="valuation_selection_mismatch"):
        build(s, events, f, terms, value, orders={"unknown": 1})
