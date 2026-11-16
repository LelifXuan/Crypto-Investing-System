"""Independent cash-flow and rational oracles for the staged position kernel."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, Inexact, localcontext
from fractions import Fraction
from itertools import permutations
from random import Random

import pytest

from app.domain.execution.contracts import (
    Execution,
    InstrumentTerms,
    OpeningBasis,
    OpeningLot,
    Valuation,
    exact,
)
from app.domain.execution.positions import replay_position

D = Decimal
T = datetime(2026, 10, 24, tzinfo=UTC)


def terms(payoff="LINEAR", multiplier="1"):
    return InstrumentTerms(
        "spec:1",
        "BTC",
        payoff,
        "BTC",
        "USDT",
        "BTC" if payoff == "INVERSE" else "USDT",
        D(multiplier),
    )


def opening(lots=()):
    return OpeningBasis("basis:1", "account:1", "spec:1", T, T, tuple(lots))


def fill(i, quantity, price, **kwargs):
    time = T + timedelta(seconds=i)
    return Execution(
        "venue", "account:1", str(i), "spec:1", time, time, D(quantity), D(price), **kwargs
    )


def mark(price="150", at=10):
    time = T + timedelta(seconds=at)
    return Valuation("mark:1", "spec:1", time, time, D(price))


def replay(fills=(), *, method="AVG_COST", basis=None, instrument=None, valuation=None, at=20):
    return replay_position(
        instrument or terms(),
        basis or opening(),
        tuple(fills),
        as_of=T + timedelta(seconds=at),
        method=method,
        mark=valuation,
    )


def fraction(value):
    return Fraction(value.numerator, value.denominator)


@pytest.mark.parametrize("method", ["AVG_COST", "FIFO"])
def test_scale_in_partial_close_distinguishes_cost_methods(method):
    # Buy 1 @100, buy 2 @130, buy 1 @160 => 4 @130 average.
    # Sell 3 @150 => AVG realized60, remaining130; FIFO90, remaining160.
    executions = (
        fill(1, "1", "100"),
        fill(2, "2", "130"),
        fill(3, "1", "160"),
        fill(4, "-3", "150"),
    )
    result = replay(executions, method=method, valuation=mark("170"))
    expected = {"AVG_COST": (60, 40, 130), "FIFO": (90, 10, 160)}[method]
    assert fraction(result.realized_gross) == expected[0]
    assert fraction(result.unrealized_gross) == expected[1]
    assert fraction(result.entry_price) == expected[2]
    assert fraction(result.signed_quantity) == 1
    # Portfolio gross PnL is independent of cost allocation: proceeds + mark - purchases.
    assert fraction(result.realized_gross) + fraction(result.unrealized_gross) == 100


@pytest.mark.parametrize("method", ["AVG_COST", "FIFO"])
@pytest.mark.parametrize("side", [1, -1])
def test_reversal_realizes_old_position_and_opens_new_side(method, side):
    result = replay(
        (fill(1, str(2 * side), "100"), fill(2, str(-3 * side), "120")),
        method=method,
        valuation=mark("110"),
    )
    assert fraction(result.realized_gross) == 40 * side
    assert fraction(result.signed_quantity) == -side
    assert fraction(result.entry_price) == 120
    assert fraction(result.unrealized_gross) == 10 * side


@pytest.mark.parametrize("method", ["AVG_COST", "FIFO"])
@pytest.mark.parametrize("side", [1, -1])
def test_inverse_contract_uses_reciprocal_payoff_in_native_currency(method, side):
    result = replay(
        (fill(1, str(100 * side), "20000"), fill(2, str(-40 * side), "25000")),
        instrument=terms("INVERSE", "100"),
        method=method,
        valuation=mark("40000"),
    )
    assert result.settlement_currency == "BTC"
    assert fraction(result.realized_gross) == side * Fraction(1, 25)
    assert fraction(result.unrealized_gross) == side * Fraction(3, 20)


@pytest.mark.parametrize("method", ["AVG_COST", "FIFO"])
def test_repeating_average_keeps_authoritative_exact_basis(method):
    result = replay((fill(1, "1", "1"), fill(2, "2", "2")), method=method)
    assert fraction(result.entry_price) == Fraction(5, 3)
    assert result.unrealized_gross is None
    assert "valuation_missing" in result.coverage
    # Closing all units must recover the exact cash-flow result with no residue.
    closed = replay((fill(1, "1", "1"), fill(2, "2", "2"), fill(3, "-3", "2")), method=method)
    assert fraction(closed.realized_gross) == 1
    assert fraction(closed.signed_quantity) == 0
    assert fraction(closed.unrealized_gross) == 0
    assert closed.entry_price is None and closed.lots == ()


def test_inverse_average_entry_is_harmonic_not_arithmetic():
    result = replay((fill(1, "1", "100"), fill(2, "1", "200")), instrument=terms("INVERSE"))
    assert fraction(result.entry_price) == Fraction(400, 3)


def test_explicit_opening_inventory_is_carried_and_fifo_order_preserved():
    basis = opening((OpeningLot("old", D("1"), D("100")), OpeningLot("new", D("1"), D("200"))))
    result = replay((fill(1, "-1", "150"),), basis=basis, method="FIFO")
    assert fraction(result.realized_gross) == 50
    assert fraction(result.entry_price) == 200
    assert result.basis_id == "basis:1" and result.lots[0].lot_id == "new"
    assert "costs_and_wallet_not_evaluated" in result.coverage


def test_missing_opening_cannot_be_inferred_to_be_flat():
    with pytest.raises(ValueError, match="opening_basis_required"):
        replay_position(terms(), None, (), as_of=T, method="FIFO")


def test_replay_is_order_invariant_for_different_execution_times():
    executions = (fill(1, "1", "100"), fill(2, "2", "110"), fill(3, "-2", "130"))
    expected = replay(executions, method="FIFO", valuation=mark())
    for shuffled in permutations(executions):
        assert replay(shuffled, method="FIFO", valuation=mark()) == expected


def test_fill_identity_deduplication_and_conflicts():
    first = fill(1, "1", "100")
    assert replay((first, first)) == replay((first,))
    with pytest.raises(ValueError, match="fill_identity_conflict"):
        replay((first, replace(first, price=D("101"))))


def test_same_timestamp_needs_explicit_unique_execution_order():
    a = fill(1, "1", "100")
    b = replace(fill(2, "-1", "150"), executed_at=a.executed_at)
    with pytest.raises(ValueError, match="same_time_order_unknown"):
        replay((b, a))
    a, b = replace(a, order_at_timestamp=2), replace(b, order_at_timestamp=1)
    result = replay((a, b))
    assert fraction(result.realized_gross) == 50
    with pytest.raises(ValueError, match="same_time_order_unknown"):
        replay((a, replace(b, order_at_timestamp=2)))


def test_future_knowledge_does_not_backfill_an_earlier_as_of():
    late = replace(fill(1, "1", "100"), known_at=T + timedelta(seconds=30))
    assert replay((late,), at=20).fill_keys == ()
    assert len(replay((late,), at=30).fill_keys) == 1
    with pytest.raises(ValueError, match="opening_basis_unavailable"):
        replay((), basis=replace(opening(), known_at=T + timedelta(seconds=30)))


@pytest.mark.parametrize("payoff", ["LINEAR", "INVERSE"])
@pytest.mark.parametrize("method", ["AVG_COST", "FIFO"])
def test_flat_cash_flow_oracle_for_long_short_and_reversal_stream(payoff, method):
    stream = (("3", "91"), ("1", "113"), ("-2", "127"), ("-4", "137"), ("3", "97"), ("-1", "101"))
    executions = tuple(fill(i, q, p) for i, (q, p) in enumerate(stream, 1))
    result = replay(executions, instrument=terms(payoff, "7"), method=method)
    # Flat linear cash flow = -sum(q*p)*multiplier. Inverse cash flow
    # = sum(q/p)*multiplier, denominated in base currency.
    expected = (
        sum(
            (
                Fraction(q) / Fraction(p) if payoff == "INVERSE" else -Fraction(q) * Fraction(p)
                for q, p in stream
            ),
            Fraction(0),
        )
        * 7
    )
    assert fraction(result.signed_quantity) == 0
    assert fraction(result.realized_gross) == expected


def test_precision_does_not_depend_on_callers_decimal_context_or_traps():
    executions = (fill(1, "1", "1"), fill(2, "2", "2"))
    normal = replay(executions)
    with localcontext() as context:
        context.prec = 2
        context.traps[Inexact] = True
        assert replay(executions) == normal


@pytest.mark.parametrize(
    "value", [1, 1.25, True, "1", D("NaN"), D("Infinity"), D("1e20"), D("1e-19")]
)
def test_rejects_non_decimal_and_unstorable_inputs(value):
    with pytest.raises(ValueError):
        exact(value)


@pytest.mark.parametrize(
    "change,code",
    [
        ({"price": D("0")}, "positive_required"),
        ({"signed_quantity": D("0")}, "zero_quantity"),
        ({"executed_at": T.replace(tzinfo=None)}, "utc_required"),
        ({"known_at": T - timedelta(seconds=1)}, "knowledge_before_execution"),
        ({"order_at_timestamp": True}, "execution_order_invalid"),
        ({"order_at_timestamp": -1}, "execution_order_invalid"),
    ],
)
def test_execution_contract_boundaries(change, code):
    with pytest.raises(ValueError, match=code):
        replace(fill(1, "1", "100"), **change)


@pytest.mark.parametrize("change", [{"spec_id": "other"}, {"account_id": "other"}])
def test_execution_scope_cannot_mix_accounts_or_instrument_specifications(change):
    with pytest.raises(ValueError, match="execution_scope_mismatch"):
        replay((replace(fill(1, "1", "100"), **change),))


def test_opening_overlap_and_mark_boundaries():
    with pytest.raises(ValueError, match="overlaps_opening_basis"):
        replay((replace(fill(1, "1", "100"), executed_at=T),))
    with pytest.raises(ValueError, match="mark_precedes_position"):
        replay((fill(2, "1", "100"),), valuation=mark(at=1))
    with pytest.raises(ValueError, match="mark_not_yet_known"):
        replay(valuation=mark(at=21))
    with pytest.raises(ValueError, match="mark_scope_mismatch"):
        replay(valuation=replace(mark(), spec_id="other"))


def test_spot_never_creates_an_unfunded_short_borrow_position():
    with pytest.raises(ValueError, match="spot_borrow_basis_required"):
        replay((fill(1, "-1", "100"),), instrument=terms("SPOT"))
    valid = replay(
        (fill(1, "2", "100"), fill(2, "-1", "130")), instrument=terms("SPOT"), valuation=mark("140")
    )
    assert fraction(valid.realized_gross) == 30
    assert fraction(valid.unrealized_gross) == 40


def test_invalid_net_opening_and_settlement_conventions():
    with pytest.raises(ValueError, match="opening_net_lots_invalid"):
        opening((OpeningLot("a", D("1"), D("100")), OpeningLot("b", D("-1"), D("100"))))
    with pytest.raises(ValueError, match="settlement_convention_mismatch"):
        replace(terms("INVERSE"), settlement_currency="USDT")
    with pytest.raises(ValueError, match="payoff_or_position_mode_unsupported"):
        replace(terms(), position_mode="HEDGE")


@pytest.mark.parametrize("payoff", ["LINEAR", "INVERSE"])
@pytest.mark.parametrize("method", ["AVG_COST", "FIFO"])
def test_extreme_valid_decimals_follow_independent_marked_cash_flow(payoff, method):
    stream = (
        ("1.123456789012345678", "99999999999999999999.999999999999999999"),
        ("2.000000000000000001", "0.000000000000000001"),
        ("-2.123456789012345679", "333.333333333333333333"),
    )
    executions = tuple(fill(i, q, p) for i, (q, p) in enumerate(stream, 1))
    result = replay(
        executions,
        instrument=terms(payoff, "1.000000000000000001"),
        method=method,
        valuation=mark("777.777777777777777777"),
    )
    quantity = sum((Fraction(q) for q, _ in stream), Fraction(0))
    current = Fraction("777.777777777777777777")
    if payoff == "INVERSE":
        expected = sum((Fraction(q) / Fraction(p) for q, p in stream), Fraction(0))
        expected -= quantity / current
    else:
        expected = quantity * current
        expected -= sum((Fraction(q) * Fraction(p) for q, p in stream), Fraction(0))
    expected *= Fraction("1.000000000000000001")
    assert fraction(result.realized_gross) + fraction(result.unrealized_gross) == expected


def test_output_preserves_basis_and_valuation_clocks_and_formula_scope():
    result = replay((fill(1, "1", "100"),), valuation=mark())
    assert result.formula_version == "gross-net-position-v2-candidate"
    assert result.period_start == T and result.basis_known_at == T
    assert result.mark_at == T + timedelta(seconds=10)
    assert result.mark_known_at == result.mark_at
    assert result.account_id == "account:1" and result.instrument_id == "BTC"
    assert result.instrument_spec_id == "spec:1" and result.payoff == "LINEAR"
    assert fraction(result.multiplier) == 1


@pytest.mark.parametrize("seed", range(20))
@pytest.mark.parametrize("payoff", ["SPOT", "LINEAR", "INVERSE"])
@pytest.mark.parametrize("method", ["AVG_COST", "FIFO"])
def test_generated_flat_books_match_independent_cash_settlement(seed, payoff, method):
    # Deterministic integer generation, not Monte Carlo or a strategy return.
    generator = Random(seed)
    stream, position = [], 0
    for _ in range(40):
        units = generator.choice((-7, -3, -1, 1, 2, 5))
        if payoff == "SPOT" and position + units < 0:
            units = abs(units)
        position += units
        stream.append((units, generator.randrange(1, 10000)))
    if position:
        stream.append((-position, generator.randrange(1, 10000)))
    executions = tuple(fill(i, str(q), str(p)) for i, (q, p) in enumerate(stream, 1))
    multiplier = "1" if payoff == "SPOT" else "100"
    result = replay(executions, method=method, instrument=terms(payoff, multiplier), at=100)
    expected = sum(
        (Fraction(q, p) if payoff == "INVERSE" else Fraction(-q * p) for q, p in stream),
        Fraction(0),
    ) * Fraction(multiplier)
    assert fraction(result.realized_gross) == expected
    assert fraction(result.signed_quantity) == 0 and result.lots == ()
    assert fraction(result.unrealized_gross) == 0


def test_lot_provenance_has_unambiguous_composite_fill_identity():
    a = replace(fill(1, "1", "100"), source="s/a", account_id="a", fill_id="g")
    b = replace(fill(2, "1", "200"), source="s", account_id="a", fill_id="a/g")
    result = replay((a, b), method="FIFO", basis=replace(opening(), account_id="a"))
    assert len({lot.lot_id for lot in result.lots}) == 2


def test_later_known_reconciliation_has_a_distinct_clock_and_no_future_period_fills():
    late = replace(fill(1, "1", "100"), known_at=T + timedelta(seconds=30))
    valuation = replace(mark(at=1), known_at=late.known_at)
    result = replay_position(
        terms(),
        opening(),
        (late, fill(2, "5", "999")),
        as_of=late.executed_at,
        known_as_of=late.known_at,
        method="FIFO",
        mark=valuation,
    )
    assert result.known_as_of == late.known_at and result.as_of == late.executed_at
    assert fraction(result.signed_quantity) == 1
    assert fraction(result.unrealized_gross) == 50
    assert result.fill_keys == (late.key,)
    assert replay((late,), at=1).fill_keys == ()  # default still point-in-time
    assert result.mark_known_at == late.known_at  # no first-known clock rewrite


def test_reconciliation_cannot_use_future_marks_or_knowledge_before_valuation():
    with pytest.raises(ValueError, match="knowledge_cutoff_precedes_valuation"):
        replay_position(
            terms(), opening(), (), as_of=T + timedelta(seconds=1), known_as_of=T, method="FIFO"
        )
    with pytest.raises(ValueError, match="mark_after_valuation"):
        replay_position(
            terms(),
            opening(),
            (),
            as_of=T + timedelta(seconds=1),
            known_as_of=T + timedelta(seconds=30),
            method="FIFO",
            mark=mark(at=2),
        )
