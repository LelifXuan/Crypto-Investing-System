"""Actual inventory vs a gross cost book, without synthetic trade facts."""

from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, Inexact, localcontext
from fractions import Fraction

import pytest

from app.domain.execution.cash_contracts import MoneyEvent
from app.domain.execution.contracts import (
    Execution,
    InstrumentTerms,
    OpeningBasis,
    OpeningLot,
    Valuation,
)
from app.domain.execution.inventory import InventoryFee, replay_spot_inventory
from app.domain.execution.positions import replay_position

T = datetime(2026, 10, 26, tzinfo=UTC)
TERMS = InstrumentTerms("spot", "btc-usdt", "SPOT", "BTC", "USDT", "USDT", Decimal(1))
OPENING = OpeningBasis("basis", "a", "spot", T, T, ())
END = T + timedelta(hours=4)


def amount(value):
    return Fraction(value.numerator, value.denominator)


def trade(name="buy", q="1", price="100", hour=1, order=None):
    clock = T + timedelta(hours=hour)
    return Execution("venue", "a", name, "spot", clock, clock, Decimal(q), Decimal(price), order)


def mark(name="mark", price="120", hour=2):
    clock = T + timedelta(hours=hour)
    return Valuation(name, "spot", clock, clock, Decimal(price))


def fee(q="-0.01", price="120", hour=2, name="fee", order=None):
    clock = T + timedelta(hours=hour)
    event = MoneyEvent("venue", "a", name, "FEE", "BTC", Decimal(q), clock, clock)
    return InventoryFee(event, mark(name + "-mark", price, hour), order)


def replay(fills=(), fees=(), **kwargs):
    return replay_spot_inventory(TERMS, OPENING, fills, fees, as_of=END, method="FIFO", **kwargs)


@pytest.mark.parametrize("method", ["FIFO", "AVG_COST"])
def test_buy_fee_then_sell_actual_inventory_closes_without_fake_trade(method):
    fills = (trade(), trade("sell", "-0.99", "150", 3))
    result = replay_spot_inventory(TERMS, OPENING, fills, (fee(),), as_of=END, method=method)
    assert amount(result.inventory_quantity) == 0
    assert amount(result.trade_realized_quote) == Fraction(495, 10)
    assert amount(result.fee_disposal_gain_quote) == Fraction(2, 10)
    assert amount(result.fee_expense_quote) == Fraction(12, 10)
    assert amount(result.net_inventory_pnl_quote) == Fraction(485, 10)
    assert result.fill_keys == tuple(fill.key for fill in fills)
    assert len(result.fee_steps) == 1 and not result.lots
    gross = replay_position(TERMS, OPENING, fills, as_of=END, method=method)
    assert amount(gross.signed_quantity) == Fraction(1, 100)
    assert not {"equity", "wallet_balance", "cash_delta"} & asdict(result).keys()


@pytest.mark.parametrize("method,disposed", [("FIFO", 10), ("AVG_COST", 15)])
def test_fee_disposal_consumes_actual_method_cost_layers(method, disposed):
    result = replay_spot_inventory(
        TERMS,
        OPENING,
        (trade(), trade("b2", "1", "200", 2)),
        (fee("-0.1", "250", 3),),
        as_of=END,
        method=method,
        mark=mark("end", "300", 4),
    )
    assert amount(result.fee_steps[0].disposed_cost_quote) == disposed
    assert amount(result.fee_disposal_gain_quote) == 25 - disposed
    assert amount(result.inventory_quantity) == Fraction(19, 10)
    assert amount(result.inventory_cost_quote) == 300 - disposed
    # 1.9*300 wallet value -300 acquisition cash, independent of fee fair value.
    assert amount(result.net_inventory_pnl_quote) == 270


def test_rebate_adds_fair_value_cost_and_preserves_negative_fee_expense():
    result = replay((trade(),), (fee("0.1", "120"),), mark=mark("end", "150", 4))
    assert amount(result.inventory_quantity) == Fraction(11, 10)
    assert amount(result.inventory_cost_quote) == 112
    assert amount(result.fee_expense_quote) == -12
    assert amount(result.fee_disposal_gain_quote) == 0
    assert amount(result.net_inventory_pnl_quote) == 65


def test_mark_missing_keeps_nonflat_unrealized_and_net_unknown():
    result = replay((trade(),), (fee(),))
    assert result.unrealized_quote is None and result.net_inventory_pnl_quote is None
    assert amount(result.inventory_quantity) == Fraction(99, 100)
    assert amount(result.fee_steps[0].disposed_cost_quote) == 1


def test_empty_known_flat_inventory_does_not_require_a_mark():
    result = replay()
    assert amount(result.inventory_quantity) == amount(result.net_inventory_pnl_quote) == 0
    assert "coverage" in result.required_next_checks


def test_same_time_fill_and_fee_require_explicit_combined_order():
    with pytest.raises(ValueError, match="same_time_order_unknown"):
        replay((trade(),), (fee(hour=1),))
    result = replay((trade(order=1),), (fee(hour=1, order=2),))
    assert amount(result.inventory_quantity) == Fraction(99, 100)
    with pytest.raises(ValueError, match="insufficient_unborrowed"):
        replay((trade(order=2),), (fee(hour=1, order=1),))
    with pytest.raises(ValueError, match="same_time_order_unknown"):
        replay((trade(order=1),), (fee(hour=1, order=1),))


def test_fee_duplicate_identity_is_idempotent_but_conflict_is_rejected():
    value = fee()
    one = replay((trade(),), (value,))
    assert replay((trade(),), (value, value)) == one
    with pytest.raises(ValueError, match="fee_identity_conflict"):
        replay((trade(),), (value, fee("-0.02")))


def test_inventory_does_not_allow_spending_missing_or_already_sold_units():
    with pytest.raises(ValueError, match="insufficient_unborrowed"):
        replay((), (fee(),))
    with pytest.raises(ValueError, match="insufficient_unborrowed"):
        replay((trade(), trade("sell", "-1", "150", 3)), (fee(),))


@pytest.mark.parametrize("delta,error", [(1, "after_event"), (-301, "stale")])
def test_fee_mark_has_an_explicit_event_time_age_policy(delta, error):
    value = fee()
    clock = value.valuation.price_at + timedelta(seconds=delta)
    changed = replace(
        value,
        valuation=replace(
            value.valuation, price_at=clock, known_at=max(clock, T + timedelta(hours=2))
        ),
    )
    with pytest.raises(ValueError, match=error):
        replay((trade(),), (changed,))


def test_fee_mark_exact_age_boundary_and_late_knowledge():
    value = fee()
    valid = replace(
        value,
        valuation=replace(
            value.valuation, price_at=value.event.effective_at - timedelta(seconds=300)
        ),
    )
    assert replay((trade(),), (valid,)).fee_steps
    late = replace(value, valuation=replace(value.valuation, known_at=END + timedelta(seconds=1)))
    with pytest.raises(ValueError, match="not_yet_known"):
        replay((trade(),), (late,))


def test_future_or_late_known_fee_is_excluded_without_rewriting_history():
    late = replace(fee(), event=replace(fee().event, known_at=END + timedelta(seconds=1)))
    result = replay((trade(),), (late, fee(hour=5, name="future")))
    assert amount(result.inventory_quantity) == 1 and result.fee_steps == ()


@pytest.mark.parametrize("kind", ["FUNDING", "SETTLEMENT"])
def test_other_money_events_are_not_silently_reinterpreted_as_fees(kind):
    with pytest.raises(ValueError, match="actual_fee_event_required"):
        InventoryFee(replace(fee().event, kind=kind), fee().valuation)


@pytest.mark.parametrize("field,value", [("account_id", "b"), ("currency", "USDT")])
def test_fee_account_and_base_currency_must_match_inventory(field, value):
    with pytest.raises(ValueError, match="fee_scope_mismatch"):
        replay((trade(),), (replace(fee(), event=replace(fee().event, **{field: value})),))


def test_fee_before_opening_cannot_be_applied_again():
    with pytest.raises(ValueError, match="overlaps_opening"):
        replay((trade(),), (fee(hour=0),))


def test_derivative_terms_and_negative_spot_opening_require_other_protocols():
    derivative = replace(TERMS, payoff="LINEAR")
    with pytest.raises(ValueError, match="spot_terms_required"):
        replay_spot_inventory(derivative, OPENING, (), (), as_of=END, method="FIFO")
    borrowed = replace(OPENING, lots=(OpeningLot("borrow", Decimal(-1), Decimal(100)),))
    with pytest.raises(ValueError, match="borrow_protocol_required"):
        replay_spot_inventory(TERMS, borrowed, (), (), as_of=END, method="FIFO")


@pytest.mark.parametrize("policy", [True, -1, 604801, 0.5])
def test_mark_age_policy_is_bounded_exact_integer(policy):
    with pytest.raises(ValueError, match="age_policy_invalid"):
        replay(maximum_mark_age_seconds=policy)


def test_low_decimal_context_cannot_round_inventory_or_fee_cost():
    values = (trade(q="1.000000000000000001"),)
    costs = (fee("-0.000000000000000001", "123.456789"),)
    with localcontext() as context:
        context.prec = 3
        context.traps[Inexact] = True
        result = replay(values, costs, mark=mark("end", "150", 4))
    assert amount(result.inventory_quantity) == 1
    assert amount(result.fee_steps[0].disposed_cost_quote) == Fraction(100, 10**18)
    assert result.formula_version == "spot-base-fee-inventory-v2-candidate"


def test_reordered_input_uses_market_time_without_mutating_original_facts():
    buy, sell, value = trade(), trade("sell", "-0.99", "150", 3), fee()
    before = asdict(value)
    assert replay((sell, buy), (value,)) == replay((buy, sell), (value,))
    assert asdict(value) == before


@pytest.mark.parametrize("target", ["fee", "end"])
def test_wrong_spec_valuation_is_rejected_for_each_valuation_stage(target):
    bad = replace(mark(), spec_id="other")
    args = {"mark": bad} if target == "end" else {}
    fees = () if target == "end" else (replace(fee(), valuation=bad),)
    with pytest.raises(ValueError, match="mark_scope_mismatch"):
        replay((trade(),), fees, **args)


def test_rebate_inventory_can_be_sold_without_prior_buy():
    value = fee("0.1", "120", 1)
    result = replay((trade("sell", "-0.1", "150", 3),), (value,))
    assert amount(result.inventory_quantity) == 0
    assert amount(result.trade_realized_quote) == 3
    assert amount(result.fee_expense_quote) == -12
    assert amount(result.net_inventory_pnl_quote) == 15


def test_opening_fifo_layers_are_consumed_in_declared_order():
    opening = replace(
        OPENING,
        lots=(
            OpeningLot("older", Decimal("0.1"), Decimal("50")),
            OpeningLot("newer", Decimal("0.9"), Decimal("100")),
        ),
    )
    result = replay_spot_inventory(
        TERMS,
        opening,
        (),
        (fee("-0.2"),),
        as_of=END,
        method="FIFO",
    )
    assert [lot.lot_id for lot in result.fee_steps[0].consumed_lots] == ["older", "newer"]
    assert amount(result.fee_steps[0].disposed_cost_quote) == 15
    assert amount(result.inventory_quantity) == Fraction(4, 5)
    assert result.pnl_scope == "selected_cost_basis_to_as_of_not_period_pnl"


def test_output_preserves_selected_final_valuation_and_policy_identity():
    selected = mark("chosen-final", "150", 4)
    result = replay((trade(),), (fee(),), mark=selected, maximum_mark_age_seconds=60)
    assert result.valuation_id == selected.mark_id
    assert result.valuation_at == selected.price_at
    assert result.valuation_known_at == selected.known_at
    assert result.maximum_mark_age_seconds == 60
    assert result.fee_steps[0].valuation_id == "fee-mark"


@pytest.mark.parametrize("method", ["FIFO", "AVG_COST"])
def test_fee_valuation_reclassification_does_not_change_total_economic_pnl(method):
    fills = (trade(), trade("sell", "-0.99", "150", 3))
    values = [
        replay_spot_inventory(TERMS, OPENING, fills, (fee(price=price),), as_of=END, method=method)
        for price in ("80", "120", "500")
    ]
    assert all(amount(row.net_inventory_pnl_quote) == Fraction(97, 2) for row in values)
    assert len({amount(row.fee_expense_quote) for row in values}) == 3
    assert len({amount(row.fee_disposal_gain_quote) for row in values}) == 3


def test_late_final_mark_is_unavailable_even_when_inventory_is_flat():
    future_known = replace(mark("final", "150", 4), known_at=END + timedelta(seconds=1))
    with pytest.raises(ValueError, match="not_yet_known"):
        replay(mark=future_known)
