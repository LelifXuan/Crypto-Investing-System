"""Explicit direct FX for finite facts and exact derived ratios; no implied peg.

This pure module neither publishes account equity nor authenticates rate sources.
Its caller must supply scoped native amounts and independently retained quotes.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from fractions import Fraction

from app.domain.execution.contracts import exact, identity, utc
from app.domain.execution.positions import ExactAmount


@dataclass(frozen=True)
class DirectQuote:
    quote_id: str
    source: str
    currency: str
    reporting_currency: str
    reporting_units_per_native: Decimal
    price_at: datetime
    known_at: datetime

    def __post_init__(self):
        for value in (self.quote_id, self.source, self.currency, self.reporting_currency):
            identity(value)
        utc(self.price_at)
        utc(self.known_at)
        if self.currency == self.reporting_currency or self.known_at < self.price_at:
            raise ValueError("fx_quote_scope_or_clock_invalid")
        exact(self.reporting_units_per_native, positive=True)


@dataclass(frozen=True)
class NativeAmount:
    currency: str
    value: Decimal

    def __post_init__(self):
        identity(self.currency)
        exact(self.value)


@dataclass(frozen=True)
class ConvertedAmount:
    currency: str
    native: ExactAmount
    reporting: ExactAmount | None
    quote_id: str | None
    quote_source: str | None
    quote_at: datetime | None
    quote_known_at: datetime | None
    issue: str | None


@dataclass(frozen=True)
class ConversionResult:
    formula_version: str
    reporting_currency: str
    as_of: datetime
    known_as_of: datetime
    maximum_quote_age: timedelta
    native_balances_complete: bool
    items: tuple[ConvertedAmount, ...]
    known_converted_subtotal: ExactAmount
    complete_total: ExactAmount | None
    issues: tuple[str, ...]


@dataclass(frozen=True)
class RationalNativeAmount:
    currency: str
    value: ExactAmount

    def __post_init__(self):
        identity(self.currency)
        if not isinstance(self.value, ExactAmount):
            raise ValueError("fx_exact_ratio_required")
        item = self.value
        if (
            type(item.numerator) is not int
            or type(item.denominator) is not int
            or item.denominator <= 0
        ):
            raise ValueError("fx_exact_ratio_invalid")
        if ExactAmount.of(Fraction(item.numerator, item.denominator)) != item:
            raise ValueError("fx_exact_ratio_noncanonical")


def _validate_context(
    *, reporting_currency, as_of, known_as_of, maximum_quote_age, native_balances_complete
):
    identity(reporting_currency)
    utc(as_of)
    utc(known_as_of)
    if known_as_of < as_of:
        raise ValueError("fx_knowledge_precedes_valuation")
    if not isinstance(maximum_quote_age, timedelta) or maximum_quote_age < timedelta(0):
        raise ValueError("fx_maximum_quote_age_invalid")
    if type(native_balances_complete) is not bool:
        raise ValueError("fx_completeness_boolean_required")


def _convert(
    amounts,
    quotes,
    *,
    reporting_currency,
    as_of,
    known_as_of,
    maximum_quote_age,
    native_balances_complete,
    version,
):
    amounts, quotes = tuple(amounts), tuple(quotes)
    if len({currency for currency, _ in amounts}) != len(amounts):
        raise ValueError("fx_duplicate_native_currency")
    by_currency = {}
    for quote in quotes:
        if not isinstance(quote, DirectQuote):
            raise ValueError("fx_direct_quote_required")
        if quote.reporting_currency != reporting_currency:
            raise ValueError("fx_reporting_scope_mismatch")
        if quote.currency in by_currency:
            raise ValueError("fx_quote_selection_ambiguous")
        by_currency[quote.currency] = quote
    items, issues = [], []
    subtotal = Fraction()
    for currency, native in sorted(amounts):
        quote, issue, value = None, None, None
        if currency == reporting_currency:
            value = native
        else:
            quote = by_currency.get(currency)
            if quote is None:
                issue = "fx_quote_missing"
            elif quote.known_at > known_as_of:
                issue = "fx_quote_not_yet_known"
            elif quote.price_at > as_of:
                issue = "fx_quote_after_valuation"
            elif as_of - quote.price_at > maximum_quote_age:
                issue = "fx_quote_stale"
            else:
                value = native * Fraction(quote.reporting_units_per_native)
        if value is not None:
            subtotal += value
        if issue:
            issues.append(f"{currency}:{issue}")
        items.append(
            ConvertedAmount(
                currency,
                ExactAmount.of(native),
                ExactAmount.of(value) if value is not None else None,
                quote.quote_id if quote else None,
                quote.source if quote else None,
                quote.price_at if quote else None,
                quote.known_at if quote else None,
                issue,
            )
        )
    if not native_balances_complete:
        issues.append("native_balance_coverage_incomplete")
    return ConversionResult(
        version,
        reporting_currency,
        as_of,
        known_as_of,
        maximum_quote_age,
        native_balances_complete,
        tuple(items),
        ExactAmount.of(subtotal),
        ExactAmount.of(subtotal) if not issues else None,
        tuple(issues),
    )


def convert_native_amounts(
    amounts,
    quotes,
    *,
    reporting_currency,
    as_of,
    known_as_of,
    maximum_quote_age,
    native_balances_complete,
):
    """Finite-input v1 contract, including its formula identity and metadata."""
    _validate_context(
        reporting_currency=reporting_currency,
        as_of=as_of,
        known_as_of=known_as_of,
        maximum_quote_age=maximum_quote_age,
        native_balances_complete=native_balances_complete,
    )
    amounts = tuple(amounts)
    if not all(isinstance(item, NativeAmount) for item in amounts):
        raise ValueError("fx_native_contract_required")
    return _convert(
        tuple((item.currency, Fraction(item.value)) for item in amounts),
        quotes,
        version="explicit-direct-fx-v1-candidate",
        reporting_currency=reporting_currency,
        as_of=as_of,
        known_as_of=known_as_of,
        maximum_quote_age=maximum_quote_age,
        native_balances_complete=native_balances_complete,
    )


def convert_native_ratios(
    amounts,
    quotes,
    *,
    reporting_currency,
    as_of,
    known_as_of,
    maximum_quote_age,
    native_balances_complete,
):
    """Value server-derived fractions without feeding rounded display into math."""
    _validate_context(
        reporting_currency=reporting_currency,
        as_of=as_of,
        known_as_of=known_as_of,
        maximum_quote_age=maximum_quote_age,
        native_balances_complete=native_balances_complete,
    )
    amounts = tuple(amounts)
    if not all(isinstance(item, RationalNativeAmount) for item in amounts):
        raise ValueError("fx_rational_native_contract_required")
    checked = tuple(RationalNativeAmount(item.currency, item.value) for item in amounts)
    return _convert(
        tuple(
            (item.currency, Fraction(item.value.numerator, item.value.denominator))
            for item in checked
        ),
        quotes,
        version="explicit-direct-rational-fx-v1",
        reporting_currency=reporting_currency,
        as_of=as_of,
        known_as_of=known_as_of,
        maximum_quote_age=maximum_quote_age,
        native_balances_complete=native_balances_complete,
    )
