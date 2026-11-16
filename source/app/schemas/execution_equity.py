"""Select retained facts for evaluation, never submit a client-calculated profit."""

from datetime import datetime

from pydantic import Field, model_validator

from app.domain.execution.contracts import utc
from app.schemas.execution_import import Identifier, LedgerDTO


class EquityPointSelection(LedgerDTO):
    wallet_fact_id: Identifier
    declaration_fact_id: Identifier
    fx_fact_ids: tuple[Identifier, ...] = Field(max_length=200)

    @model_validator(mode="after")
    def distinct_quotes(self):
        if len(set(self.fx_fact_ids)) != len(self.fx_fact_ids):
            raise ValueError("equity_duplicate_quote_selection")
        return self


class CashSourceSelection(LedgerDTO):
    currency: Identifier
    sources: tuple[Identifier, ...] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def distinct_sources(self):
        if len(set(self.sources)) != len(self.sources):
            raise ValueError("equity_duplicate_cash_source")
        return self


class FlowQuoteSelection(LedgerDTO):
    cash_fact_id: Identifier
    fx_fact_ids: tuple[Identifier, ...] = Field(max_length=1)


class ReportedEquityPeriodSelection(LedgerDTO):
    account_id: Identifier
    period_start: datetime
    period_end: datetime
    known_as_of: datetime
    reporting_currency: Identifier
    maximum_quote_age_seconds: int = Field(strict=True, ge=0, le=31536000)
    start: EquityPointSelection
    end: EquityPointSelection
    cash_sources: tuple[CashSourceSelection, ...] = Field(max_length=200)
    coverage_fact_ids: tuple[Identifier, ...] = Field(max_length=4000)
    flow_quotes: tuple[FlowQuoteSelection, ...] = Field(max_length=100000)

    @model_validator(mode="after")
    def clocks_and_identity(self):
        for stamp in (self.period_start, self.period_end, self.known_as_of):
            utc(stamp)
        if not self.period_start < self.period_end <= self.known_as_of:
            raise ValueError("equity_period_clocks_invalid")
        groups = (
            self.coverage_fact_ids,
            tuple(item.currency for item in self.cash_sources),
            tuple(item.cash_fact_id for item in self.flow_quotes),
        )
        if any(len(set(values)) != len(values) for values in groups):
            raise ValueError("equity_period_duplicate_selection")
        return self
