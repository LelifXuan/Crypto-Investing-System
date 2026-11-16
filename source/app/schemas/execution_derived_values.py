"""Separate derived-result wire v2; keep existing 1024-character DTO unchanged.

Large exact values that fit a bounded new report must remain usable. Decimal's
exact integer bridge avoids the process-wide int<->str limit without disabling
it. The larger contract has explicit per-value bounds, alongside whole-report
byte budgets. Transaction inputs remain the original finite NUMERIC values.
"""

import re
from dataclasses import fields, is_dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from fractions import Fraction

from pydantic import Field, model_validator

from app.domain.execution.positions import ExactAmount
from app.schemas.execution_import import LedgerDTO, canonical

VERSION = "derived-exact-ratio-json-v2"
MAX_CHARACTERS = 65536
POSITIVE_BOUND = 10**MAX_CHARACTERS
NEGATIVE_BOUND = 10 ** (MAX_CHARACTERS - 1)


def render_integer(value):
    if type(value) is not int:
        raise ValueError("derived_ratio_integer_required")
    if value >= POSITIVE_BOUND or value <= -NEGATIVE_BOUND:
        raise ValueError("derived_ratio_output_budget_exceeded")
    return format(Decimal(value), "f")


def parse_integer(value):
    if not isinstance(value, str) or not 1 <= len(value) <= MAX_CHARACTERS:
        raise ValueError("derived_ratio_output_budget_exceeded")
    if re.fullmatch(r"-?(?:0|[1-9][0-9]*)", value) is None:
        raise ValueError("derived_ratio_integer_noncanonical")
    # Public DTO pattern validation runs first; no exponent or decimal point.
    number = int(Decimal(value))
    if render_integer(number) != value:
        raise ValueError("derived_ratio_integer_noncanonical")
    return number


class DerivedExactValue(LedgerDTO):
    numerator: str = Field(pattern=r"^-?(0|[1-9][0-9]*)$", max_length=MAX_CHARACTERS)
    denominator: str = Field(pattern=r"^[1-9][0-9]*$", max_length=MAX_CHARACTERS)
    decimal: str = Field(max_length=MAX_CHARACTERS + 128)

    @model_validator(mode="after")
    def exact(self):
        n, d = parse_integer(self.numerator), parse_integer(self.denominator)
        ratio = Fraction(n, d)
        amount = ExactAmount.of(ratio)
        if ratio.numerator != n or ratio.denominator != d or amount.decimal != self.decimal:
            raise ValueError("derived_ratio_noncanonical")
        return self


def exact_wire_value(amount):
    if not isinstance(amount, ExactAmount):
        raise ValueError("derived_exact_ratio_required")
    return DerivedExactValue(
        numerator=render_integer(amount.numerator),
        denominator=render_integer(amount.denominator),
        decimal=amount.decimal,
    )


def result_values(value):
    if isinstance(value, ExactAmount):
        return exact_wire_value(value).model_dump()
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: result_values(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, dict):
        # Old consumers already pass asdict() into their hash boundary. Only
        # the exact three-field derived amount representation is normalized.
        if set(value) == {"numerator", "denominator", "decimal"}:
            if isinstance(value["numerator"], str) and isinstance(value["denominator"], str):
                return DerivedExactValue.model_validate(value).model_dump()
            return result_values(ExactAmount(**value))
        return {key: result_values(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [result_values(item) for item in value]
    if isinstance(value, datetime):
        return canonical(value)
    if isinstance(value, Decimal):
        return canonical(value)
    if isinstance(value, timedelta):
        return {"days": value.days, "seconds": value.seconds, "microseconds": value.microseconds}
    return value
