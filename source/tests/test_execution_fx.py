"""Synthetic exact conversion cases, not actual account valuation."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, Inexact, localcontext
from fractions import Fraction

import pytest

from app.domain.execution.fx import DirectQuote, NativeAmount, convert_native_amounts

NOW = datetime(2026, 10, 25, tzinfo=UTC)


def quote(currency="BTC", rate="80000.123456789012345678", **changes):
    values = dict(
        quote_id="q1",
        source="synthetic-explicit-quote",
        currency=currency,
        reporting_currency="USD",
        reporting_units_per_native=Decimal(rate),
        price_at=NOW,
        known_at=NOW + timedelta(seconds=1),
    )
    values.update(changes)
    return DirectQuote(**values)


def convert(amounts, quotes=(), **changes):
    values = dict(
        reporting_currency="USD",
        as_of=NOW,
        known_as_of=NOW + timedelta(seconds=5),
        maximum_quote_age=timedelta(minutes=5),
        native_balances_complete=True,
    )
    values.update(changes)
    return convert_native_amounts(amounts, quotes, **values)


def rational(value):
    return Fraction(value.numerator, value.denominator)


def test_precise_credit_liability_and_identity_are_context_independent():
    amounts = (
        NativeAmount("BTC", Decimal("0.000000000000000001")),
        NativeAmount("EUR", Decimal("-100.01")),
        NativeAmount("USD", Decimal("0.123456789012345678")),
    )
    quotes = (quote(), quote("EUR", "1.012345678901234567", quote_id="q2"))
    expected = (
        Fraction(amounts[0].value) * Fraction(quotes[0].reporting_units_per_native)
        + Fraction(amounts[1].value) * Fraction(quotes[1].reporting_units_per_native)
        + Fraction(amounts[2].value)
    )
    with localcontext() as context:
        context.prec = 3
        context.traps[Inexact] = True
        result = convert(amounts, quotes)
    assert rational(result.complete_total) == expected
    assert rational(result.known_converted_subtotal) == expected
    assert result.items[-1].quote_id is None
    assert not result.issues and result.formula_version


@pytest.mark.parametrize("amount", ["0", "100", "-100"])
def test_no_implicit_usdt_usd_peg_even_for_zero(amount):
    result = convert((NativeAmount("USDT", Decimal(amount)),))
    assert result.complete_total is None
    assert result.items[0].reporting is None
    assert result.issues == ("USDT:fx_quote_missing",)


def test_missing_quote_retains_native_and_partial_subtotal_without_complete_total():
    result = convert((NativeAmount("USD", Decimal(3)), NativeAmount("BTC", Decimal(2))))
    assert rational(result.known_converted_subtotal) == 3
    assert result.complete_total is None
    assert rational(result.items[0].native) == 2


@pytest.mark.parametrize("amounts", [(), (NativeAmount("USD", Decimal(5)),)])
def test_missing_wallet_coverage_does_not_create_equity(amounts):
    result = convert(amounts, native_balances_complete=False)
    assert result.complete_total is None
    assert result.issues == ("native_balance_coverage_incomplete",)


@pytest.mark.parametrize(
    "changes,issue",
    [
        ({"known_at": NOW + timedelta(seconds=6)}, "fx_quote_not_yet_known"),
        ({"price_at": NOW + timedelta(seconds=1)}, "fx_quote_after_valuation"),
        ({"price_at": NOW - timedelta(minutes=5, microseconds=1)}, "fx_quote_stale"),
    ],
)
def test_future_knowledge_price_and_stale_quotes_do_not_value_past(changes, issue):
    result = convert((NativeAmount("BTC", Decimal(1)),), (quote(**changes),))
    assert result.items[0].issue == issue
    assert result.complete_total is None
    assert result.items[0].quote_id == "q1"


def test_exact_age_and_knowledge_boundaries_are_inclusive():
    selected = quote(price_at=NOW - timedelta(minutes=5), known_at=NOW + timedelta(seconds=5))
    result = convert((NativeAmount("BTC", Decimal(1)),), (selected,))
    assert result.complete_total is not None


def test_explicit_depeg_rate_is_preserved_and_unknown_source_not_merged():
    result = convert((NativeAmount("USDT", Decimal(100)),), (quote("USDT", "0.997"),))
    assert rational(result.complete_total) == Fraction(997, 10)
    with pytest.raises(ValueError, match="selection_ambiguous"):
        convert((), (quote(), quote(quote_id="other-source")))


def test_wrong_reporting_scope_and_duplicate_native_scope_fail():
    with pytest.raises(ValueError, match="reporting_scope"):
        convert((), (quote(reporting_currency="EUR"),))
    with pytest.raises(ValueError, match="duplicate_native"):
        convert((NativeAmount("USD", Decimal(1)), NativeAmount("USD", Decimal(2))))


@pytest.mark.parametrize("bad", [1.1, True, "1", Decimal("NaN"), Decimal("Infinity")])
def test_native_amount_never_accepts_float_or_nonfinite(bad):
    with pytest.raises(ValueError):
        NativeAmount("BTC", bad)


@pytest.mark.parametrize("bad", [Decimal(0), Decimal(-1), 1.0, Decimal("NaN")])
def test_nonpositive_or_inexact_quote_is_rejected(bad):
    with pytest.raises(ValueError):
        quote(reporting_units_per_native=bad)


@pytest.mark.parametrize(
    "changes",
    [
        {"maximum_quote_age": -timedelta(seconds=1)},
        {"maximum_quote_age": 300},
        {"native_balances_complete": 1},
        {"as_of": NOW.replace(tzinfo=None)},
        {"known_as_of": NOW - timedelta(seconds=1)},
    ],
)
def test_invalid_valuation_contract_fails(changes):
    with pytest.raises(ValueError):
        convert((), **changes)


def test_no_quote_reciprocal_or_cross_rate_is_inferred():
    with pytest.raises(ValueError, match="reporting_scope"):
        convert(
            (NativeAmount("EUR", Decimal(1)),), (quote("USD", "0.9", reporting_currency="EUR"),)
        )
    with pytest.raises(ValueError):
        replace(quote(), known_at=NOW - timedelta(seconds=1))
