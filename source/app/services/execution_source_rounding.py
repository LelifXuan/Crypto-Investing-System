"""Exact per-close source quantization; never default a missing rule or debit cash."""

from dataclasses import dataclass
from fractions import Fraction

from app.domain.execution.positions import ExactAmount
from app.schemas.execution_account_boundaries import EconomicConventionInput


@dataclass(frozen=True)
class QuantizedClose:
    formula_version: str
    theoretical_gross: ExactAmount
    economic_amount: ExactAmount
    rounding_adjustment: ExactAmount
    policy: str
    quantum: ExactAmount | None
    rounding_mode: str | None


def quantize_source_close(gross, convention):
    if not isinstance(convention, EconomicConventionInput) or not isinstance(gross, ExactAmount):
        raise ValueError("source_quantization_contract_required")
    convention = EconomicConventionInput.model_validate(convention.model_dump())
    if (
        type(gross.numerator) is not int
        or type(gross.denominator) is not int
        or gross.denominator <= 0
    ):
        raise ValueError("source_quantization_ratio_invalid")
    original = Fraction(gross.numerator, gross.denominator)
    if ExactAmount.of(original) != gross:
        raise ValueError("source_quantization_ratio_noncanonical")
    if convention.settlement_rounding == "EXACT":
        return QuantizedClose(
            "source-per-close-quantization-v1-candidate",
            gross,
            gross,
            ExactAmount.of(Fraction(0)),
            "EXACT",
            None,
            None,
        )
    if convention.settlement_rounding != "PER_CLOSE_QUANTUM":
        raise ValueError("source_quantization_unknown_or_net_event")
    quantum = Fraction(convention.settlement_quantum)
    ratio = original / quantum
    n, d = ratio.numerator, ratio.denominator
    mode = convention.rounding_mode
    if mode == "TOWARD_ZERO":
        ticks = (abs(n) // d) * (-1 if n < 0 else 1)
    elif mode == "FLOOR":
        ticks = n // d
    elif mode == "CEILING":
        ticks = -((-n) // d)
    else:
        lower = n // d
        remainder = n - lower * d
        if 2 * remainder < d:
            ticks = lower
        elif 2 * remainder > d:
            ticks = lower + 1
        elif mode == "HALF_EVEN":
            ticks = lower if lower % 2 == 0 else lower + 1
        else:
            ticks = lower if n < 0 else lower + 1
    rounded = ticks * quantum
    return QuantizedClose(
        "source-per-close-quantization-v1-candidate",
        gross,
        ExactAmount.of(rounded),
        ExactAmount.of(rounded - original),
        "PER_CLOSE_QUANTUM",
        ExactAmount.of(quantum),
        mode,
    )
