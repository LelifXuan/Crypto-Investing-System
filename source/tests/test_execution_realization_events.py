"""Close-only attribution with independent prefix deltas and legacy output parity."""

from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, Inexact, localcontext
from fractions import Fraction
from random import Random

import pytest
from execution_positions_v2_oracle import replay_position as original_replay

from app.domain.execution.contracts import Execution, InstrumentTerms, OpeningBasis, OpeningLot
from app.domain.execution.positions import replay_position, replay_realizations

T = datetime(2026, 10, 26, tzinfo=UTC)


def terms(payoff="LINEAR", multiplier="1"):
    return InstrumentTerms(
        "spec",
        "instrument",
        payoff,
        "BTC",
        "USDT",
        "BTC" if payoff == "INVERSE" else "USDT",
        Decimal(multiplier),
    )


def opening(lots=()):
    return OpeningBasis("opening", "account", "spec", T, T, tuple(lots))


def fill(i, qty, price="100", **changes):
    clock = T + timedelta(seconds=i)
    data = dict(
        source="source",
        account_id="account",
        fill_id=str(i),
        spec_id="spec",
        executed_at=clock,
        known_at=clock,
        signed_quantity=Decimal(str(qty)),
        price=Decimal(price),
    )
    data.update(changes)
    return Execution(**data)


def value(amount):
    return Fraction(amount.numerator, amount.denominator)


def trace(fills, method="FIFO", basis=None, specification=None, at=100):
    return replay_realizations(
        specification or terms(),
        basis or opening(),
        tuple(fills),
        as_of=T + timedelta(seconds=at),
        method=method,
    )


@pytest.mark.parametrize("method", ["FIFO", "AVG_COST"])
@pytest.mark.parametrize("payoff", ["SPOT", "LINEAR", "INVERSE"])
def test_original_output_and_per_close_prefix_delta_match_exactly(method, payoff):
    instrument = terms(payoff, "100" if payoff == "INVERSE" else "1")
    executions = (fill(1, 1), fill(2, 2, "130"), fill(3, -2, "150"), fill(4, -1, "90"))
    before = tuple(asdict(f) for f in executions)
    kwargs = dict(as_of=T + timedelta(seconds=5), method=method)
    actual = replay_position(instrument, opening(), executions, **kwargs)
    original = original_replay(instrument, opening(), executions, **kwargs)
    assert asdict(actual) == asdict(original)
    result = trace(executions, method, specification=instrument)
    assert [step.fill_key for step in result.steps] == [executions[2].key, executions[3].key]
    previous = Fraction(0)
    for index in range(1, len(executions) + 1):
        position = original_replay(instrument, opening(), executions[:index], **kwargs)
        matching = [step for step in result.steps if step.fill_key == executions[index - 1].key]
        delta = value(position.realized_gross) - previous
        assert (value(matching[0].realized_gross) if matching else Fraction(0)) == delta
        previous = value(position.realized_gross)
    assert sum((value(step.realized_gross) for step in result.steps), Fraction(0)) == previous
    assert value(result.realized_gross) == previous
    assert tuple(asdict(f) for f in executions) == before


@pytest.mark.parametrize("method", ["FIFO", "AVG_COST"])
def test_zero_pnl_close_is_a_close_but_an_open_is_not(method):
    result = trace((fill(1, 1), fill(2, -1)), method)
    assert len(result.steps) == 1 and result.steps[0].fill_key[2] == "2"
    assert value(result.steps[0].closed_quantity) == 1
    assert value(result.steps[0].realized_gross) == 0


@pytest.mark.parametrize("method", ["FIFO", "AVG_COST"])
def test_reversal_only_attributes_closed_part_to_realization(method):
    result = trace((fill(1, 2), fill(2, -3, "150")), method)
    assert len(result.steps) == 1
    assert value(result.steps[0].closed_quantity) == 2
    assert value(result.steps[0].realized_gross) == 100
    assert (
        value(
            replay_position(
                terms(),
                opening(),
                (fill(1, 2), fill(2, -3, "150")),
                as_of=T + timedelta(seconds=10),
                method=method,
            ).signed_quantity
        )
        == -1
    )


def test_carried_fifo_layers_keep_declared_order_and_known_clock():
    basis = opening(
        (
            OpeningLot("first", Decimal(1), Decimal(80)),
            OpeningLot("second", Decimal(2), Decimal(100)),
        )
    )
    result = trace((fill(1, -2, "120"),), basis=basis)
    assert value(result.steps[0].closed_quantity) == 2
    assert value(result.steps[0].realized_gross) == 60
    assert result.basis_known_at == basis.known_at


def test_late_execution_does_not_backfill_an_earlier_knowledge_cutoff():
    executions = (fill(1, 1), fill(2, -1, "150", known_at=T + timedelta(seconds=50)))
    early = trace(executions, at=10)
    assert early.steps == () and value(early.realized_gross) == 0
    later = replay_realizations(
        terms(),
        opening(),
        executions,
        as_of=T + timedelta(seconds=10),
        known_as_of=T + timedelta(seconds=50),
        method="FIFO",
    )
    assert len(later.steps) == 1
    assert later.steps[0].known_at == executions[1].known_at


def test_exact_same_time_order_and_identity_contracts_are_preserved():
    first = fill(1, 1, order_at_timestamp=1)
    close = fill(1, -1, "150", order_at_timestamp=2, fill_id="close")
    assert len(trace((close, first, first)).steps) == 1
    with pytest.raises(ValueError, match="same_time_order_unknown"):
        trace((replace(first, order_at_timestamp=None), close))
    with pytest.raises(ValueError, match="identity_conflict"):
        trace((first, replace(first, price=Decimal(101))))


@pytest.mark.parametrize("payoff", ["LINEAR", "INVERSE"])
@pytest.mark.parametrize("method", ["FIFO", "AVG_COST"])
@pytest.mark.parametrize("seed", range(5))
def test_deterministic_adversarial_trade_paths_preserve_old_projection(payoff, method, seed):
    rng = Random(seed)
    executions = tuple(
        fill(i, rng.choice([-3, -2, -1, 1, 2, 3]), str(rng.randint(80, 200))) for i in range(1, 61)
    )
    instrument = terms(payoff)
    kwargs = dict(as_of=T + timedelta(seconds=100), method=method)
    expected = original_replay(instrument, opening(), executions, **kwargs)
    actual = replay_position(instrument, opening(), executions, **kwargs)
    assert asdict(actual) == asdict(expected)
    result = trace(executions, method, specification=instrument)
    assert sum((value(step.realized_gross) for step in result.steps), Fraction(0)) == value(
        expected.realized_gross
    )


def test_low_decimal_context_does_not_round_inverse_realization_steps():
    executions = (fill(1, 3, "3.123456789012345678"), fill(2, -2, "7.234567890123456789"))
    expected = trace(executions, specification=terms("INVERSE"))
    with localcontext() as context:
        context.prec = 3
        context.traps[Inexact] = True
        actual = trace(executions, specification=terms("INVERSE"))
    assert asdict(actual) == asdict(expected)


def test_fifo_many_scale_ins_and_one_close_use_exact_quantity_without_short_borrow():
    executions = tuple(fill(i, 1) for i in range(1, 10001)) + (fill(10001, -10000, "101"),)
    result = trace(executions, at=10002)
    assert len(result.steps) == 1 and value(result.steps[0].closed_quantity) == 10000
    assert value(result.realized_gross) == 10000
