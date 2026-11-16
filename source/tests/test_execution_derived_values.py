"""New exact result contract supports legitimate large inverse ratios."""

import json
import sys
from decimal import Inexact, localcontext
from fractions import Fraction

import pytest
from pydantic import ValidationError

from app.domain.execution.positions import ExactAmount
from app.schemas.execution_derived_values import (
    MAX_CHARACTERS,
    DerivedExactValue,
    exact_wire_value,
    parse_integer,
    render_integer,
    result_values,
)


@pytest.mark.parametrize(
    "n,d",
    [(1, 3), (-1, 3), (10**5000 + 1, 10**4000 + 3), (1, 10**10000 + 3)],
    ids=["positive-third", "negative-third", "large-pair", "large-denominator"],
)
def test_new_contract_roundtrips_large_derived_values_without_global_policy_change(n, d):
    limit = sys.get_int_max_str_digits()
    amount = ExactAmount.of(Fraction(n, d))
    wire = exact_wire_value(amount)
    restored = DerivedExactValue.model_validate_json(wire.model_dump_json())
    assert Fraction(
        parse_integer(restored.numerator), parse_integer(restored.denominator)
    ) == Fraction(n, d)
    with localcontext() as ctx:
        ctx.prec = 2
        ctx.traps[Inexact] = True
        assert exact_wire_value(amount) == wire
    assert sys.get_int_max_str_digits() == limit
    assert result_values(result_values({"amount": amount})) == result_values({"amount": amount})


def test_existing_public_contract_stays_1024_and_new_schema_has_explicit_separate_bound():
    from app.schemas.execution_equity_api import EquityExactValue

    old = EquityExactValue.model_json_schema()["properties"]["numerator"]["maxLength"]
    new = DerivedExactValue.model_json_schema()["properties"]["numerator"]["maxLength"]
    assert old == 1024 and new == MAX_CHARACTERS


@pytest.mark.parametrize(
    "number", [10**65536, -(10**65535)], ids=["positive-bound", "negative-bound"]
)
def test_actual_output_budget_still_refuses_oversized_values(number):
    with pytest.raises(ValueError, match="output_budget_exceeded"):
        render_integer(number)


@pytest.mark.parametrize("text", ["-0", "01", "1e3", "1.0"])
def test_exact_wire_requires_canonical_decimal_integers(text):
    with pytest.raises((ValueError, ValidationError)):
        DerivedExactValue(numerator=text, denominator="1", decimal="1")


def test_current_v2_hash_preserves_and_serializes_actual_large_source_close_result():
    from test_execution_close_claims import END, KNOWN, context, fill

    import app.services.execution_close_settlements as consumer

    lots = [
        dict(lot_id=str(i), signed_quantity="1", entry_price=str(1000000000000000000 + i))
        for i in range(1, 1001)
    ]
    declaration, position = context(
        payoff="INVERSE",
        lots=lots,
        method="AVG_COST",
        rounding="PER_CLOSE_QUANTUM",
        quantum="0.000000000000000001",
        rounding_mode="TOWARD_ZERO",
    )
    close = fill(position, 1, "-1", "1000000000000002000")
    result = consumer.match_source_close_settlements(
        declaration,
        positions=[position],
        fills=[close],
        specifications=[position.fact.specification],
        as_of=END,
        known_as_of=KNOWN,
    )
    assert result.all_scoped_new_close_pools_settled
    assert result.formula_version == "source-economic-close-settlement-match-v2"
    assert result.ratio_wire_version == "derived-exact-ratio-json-v2"
    encoded = json.dumps(result_values(result))
    values = json.loads(encoded)
    theoretical = values["derived_closes"][0]["claims"][0]["amount"]["theoretical_gross"]
    assert len(theoretical["denominator"]) > 4300
    exact = result.derived_closes[0].claims[0].amount.theoretical_gross
    assert parse_integer(theoretical["denominator"]) == exact.denominator
    assert values["derived_closes"][0]["claims"][0]["amount"]["economic_amount"]["numerator"] == "0"
