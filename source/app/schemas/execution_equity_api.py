"""Public equity values use exact ratio strings, including beyond JS integer precision."""

from datetime import datetime, timedelta
from fractions import Fraction
from typing import Annotated, Any, Literal

from pydantic import BeforeValidator, Field, model_validator

from app.domain.execution.positions import ExactAmount
from app.schemas.execution_import import Identifier, LedgerDTO


def ratio_integer(value):
    if type(value) is int:
        return str(value)
    if not isinstance(value, str):
        raise ValueError("equity_exact_ratio_string_required")
    return value


RatioInteger = Annotated[
    str, BeforeValidator(ratio_integer), Field(pattern=r"^-?(0|[1-9][0-9]*)$", max_length=1024)
]


class EquityExactValue(LedgerDTO):
    numerator: RatioInteger
    denominator: RatioInteger
    decimal: str = Field(max_length=2048)

    @model_validator(mode="after")
    def exact_rendering(self):
        n, d = int(self.numerator), int(self.denominator)
        if d <= 0:
            raise ValueError("equity_ratio_denominator_invalid")
        value = Fraction(n, d)
        if (
            value.numerator != n
            or value.denominator != d
            or ExactAmount.of(value).decimal != self.decimal
        ):
            raise ValueError("equity_ratio_rendering_invalid")
        return self


class EquityConvertedValue(LedgerDTO):
    currency: Identifier
    native: EquityExactValue
    reporting: EquityExactValue | None
    quote_id: Identifier | None
    quote_source: Identifier | None
    quote_at: datetime | None
    quote_known_at: datetime | None
    issue: str | None


class EquityConversion(LedgerDTO):
    formula_version: str
    reporting_currency: Identifier
    as_of: datetime
    known_as_of: datetime
    maximum_quote_age: timedelta
    native_balances_complete: bool
    items: tuple[EquityConvertedValue, ...]
    known_converted_subtotal: EquityExactValue
    complete_total: EquityExactValue | None
    issues: tuple[str, ...]


class EquityPointValue(LedgerDTO):
    formula_version: str
    account_id: Identifier
    as_of: datetime
    known_as_of: datetime
    reporting_currency: Identifier
    wallet_fact_id: Identifier
    wallet_known_at: datetime
    declaration_fact_id: Identifier
    declaration_known_at: datetime
    selection_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    conversion: EquityConversion | None
    equity: EquityExactValue | None
    issues: tuple[str, ...]
    source_validation: Literal["importer_asserted"]
    method: Literal["SOURCE_REPORTED_EQUITY"]


class EquityCoverageGap(LedgerDTO):
    from_exclusive: datetime
    through_inclusive: datetime


class EquitySourceCoverage(LedgerDTO):
    source: Identifier
    selected_visible_fact_ids: tuple[Identifier, ...]
    gaps: tuple[EquityCoverageGap, ...]


class EquityCoverage(LedgerDTO):
    formula_version: str
    account_id: Identifier
    stream: Literal["CASH"]
    scope_id: Identifier
    from_exclusive: datetime
    through_inclusive: datetime
    known_as_of: datetime
    sources: tuple[EquitySourceCoverage, ...]
    declarations_cover_interval: bool
    source_validation: Literal["importer_asserted"]


class EquityExternalFlow(LedgerDTO):
    cash_fact_id: Identifier
    effective_at: datetime
    known_at: datetime
    conversion: EquityConversion


class EquityPeriodValue(LedgerDTO):
    formula_version: str
    account_id: Identifier
    period_start: datetime
    period_end: datetime
    known_as_of: datetime
    reporting_currency: Identifier
    selection_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    start: EquityPointValue
    end: EquityPointValue
    coverage: tuple[EquityCoverage, ...]
    cash_fact_ids: tuple[Identifier, ...]
    external_flows: tuple[EquityExternalFlow, ...]
    external_known_subtotal: EquityExactValue
    external_net_flow: EquityExactValue | None
    equity_change: EquityExactValue | None
    period_pnl: EquityExactValue | None
    equity: EquityExactValue | None
    issues: tuple[str, ...]
    realized_pnl: EquityExactValue | None
    unrealized_pnl: EquityExactValue | None
    unrealized_change: EquityExactValue | None
    fees: EquityExactValue | None
    funding: EquityExactValue | None
    slippage_cost: EquityExactValue | None
    source_validation: Literal["importer_asserted"]


class EquityPreview(LedgerDTO):
    publication_status: Literal["calculated_not_published"] = "calculated_not_published"
    result: EquityPeriodValue


class EquityAPIError(LedgerDTO):
    detail: str | list[dict[str, Any]]
