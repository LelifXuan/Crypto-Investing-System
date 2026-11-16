"""Source cash precision does not create fictitious sub-quantum receivables."""

from dataclasses import asdict
from decimal import Inexact, localcontext
from fractions import Fraction

import pytest
from test_execution_account_boundaries import v2_declaration

from app.domain.execution.positions import ExactAmount
from app.schemas.execution_account_boundaries import EconomicConventionInput
from app.services.execution_source_rounding import quantize_source_close


def convention(policy="PER_CLOSE_QUANTUM", quantum="0.00000001", mode="TOWARD_ZERO"):
    value = v2_declaration()["declarations"]["economic_conventions"][0]
    value.update(settlement_rounding=policy, settlement_quantum=quantum, rounding_mode=mode)
    return EconomicConventionInput.model_validate(value)


def number(value):
    return Fraction(value.numerator, value.denominator)


def test_inverse_theoretical_ratio_is_not_treated_as_actual_unpaid_source_cash():
    gross = ExactAmount.of(Fraction(1, 3))
    result = quantize_source_close(gross, convention())
    actual_payment = Fraction(33333333, 100000000)
    assert number(result.economic_amount) == actual_payment
    assert number(result.economic_amount) - actual_payment == 0
    assert number(gross) - actual_payment == Fraction(1, 300000000)
    assert number(result.rounding_adjustment) == -Fraction(1, 300000000)
    assert not {"cash_events", "equity", "claims_complete"} & asdict(result).keys()


@pytest.mark.parametrize(
    "gross,mode,expected",
    [
        ("1/2", "HALF_EVEN", 0),
        ("3/2", "HALF_EVEN", 2),
        ("-1/2", "HALF_EVEN", 0),
        ("-3/2", "HALF_EVEN", -2),
        ("1/2", "HALF_AWAY_FROM_ZERO", 1),
        ("-1/2", "HALF_AWAY_FROM_ZERO", -1),
        ("11/10", "FLOOR", 1),
        ("-11/10", "FLOOR", -2),
        ("11/10", "CEILING", 2),
        ("-11/10", "CEILING", -1),
        ("11/10", "TOWARD_ZERO", 1),
        ("-11/10", "TOWARD_ZERO", -1),
        ("0", "HALF_AWAY_FROM_ZERO", 0),
        ("2", "HALF_EVEN", 2),
    ],
)
def test_positive_negative_and_tie_rules_are_explicit(gross, mode, expected):
    result = quantize_source_close(
        ExactAmount.of(Fraction(gross)), convention(quantum="1", mode=mode)
    )
    assert number(result.economic_amount) == expected
    assert number(result.economic_amount) - number(result.theoretical_gross) == number(
        result.rounding_adjustment
    )


def test_exact_means_an_explicit_source_contract_not_an_omitted_quantum():
    gross = ExactAmount.of(Fraction(4, 21))
    result = quantize_source_close(gross, convention("EXACT", None, None))
    assert result.economic_amount == gross and number(result.rounding_adjustment) == 0
    assert result.quantum is None


@pytest.mark.parametrize("policy", ["UNKNOWN", "NET_EVENT_UNSUPPORTED"])
def test_unknown_and_net_event_rounding_never_fall_back_to_per_close_or_exact(policy):
    with pytest.raises(ValueError, match="unknown_or_net_event"):
        quantize_source_close(ExactAmount.of(Fraction(1, 3)), convention(policy, None, None))


def test_independent_of_decimal_precision_even_for_half_quantum_and_negative_amounts():
    with localcontext() as context:
        context.prec = 2
        context.traps[Inexact] = True
        even = quantize_source_close(
            ExactAmount.of(Fraction(9, 200)), convention(quantum="0.01", mode="HALF_EVEN")
        )
        away = quantize_source_close(
            ExactAmount.of(Fraction(-9, 200)),
            convention(quantum="0.01", mode="HALF_AWAY_FROM_ZERO"),
        )
    assert number(even.economic_amount) == Fraction(4, 100)
    assert number(away.economic_amount) == -Fraction(5, 100)
