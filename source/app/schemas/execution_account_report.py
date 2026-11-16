"""Unregistered account-report inputs. No equity or source completeness is invented."""

from datetime import datetime
from typing import Literal

from pydantic import Field, StrictBool, model_validator

from app.domain.execution.contracts import utc
from app.schemas.execution_import import ExactInput, Identifier, LedgerDTO, StatementReference


class LiabilityInput(LedgerDTO):
    currency: Identifier
    # Owed native units, positive. Never a second signed wallet balance.
    amount: ExactInput = Field(ge=0)


class WalletSemanticsInput(LedgerDTO):
    wallet_fact_id: Identifier
    account_id: Identifier
    source: Identifier
    balance_scope: Literal[
        "TOTAL_WALLET_EXCLUDING_UNREALIZED", "AVAILABLE_ONLY", "REPORTED_EQUITY", "UNKNOWN"
    ]
    includes_reserved_collateral: StrictBool
    liability_scope: Literal["NET_INCLUDED", "SEPARATE", "UNKNOWN"]
    liabilities_complete: StrictBool
    liabilities: tuple[LiabilityInput, ...] | None = Field(default=None, max_length=200)
    evidence: StatementReference

    @model_validator(mode="after")
    def liability_representation(self):
        if self.liability_scope == "SEPARATE":
            if self.liabilities is None:
                raise ValueError("report_separate_liabilities_required")
            currencies = [item.currency for item in self.liabilities]
            if len(currencies) != len(set(currencies)):
                raise ValueError("report_duplicate_liability_currency")
        elif self.liabilities is not None:
            raise ValueError("report_liabilities_would_double_count")
        return self


class AccountUniverseInput(LedgerDTO):
    declaration_id: Identifier
    account_id: Identifier
    source: Identifier
    from_exclusive: datetime
    through_inclusive: datetime
    # Covers carried-in positions AND instruments/currencies appearing in the
    # interval. An explicit empty set is distinct from no completeness claim.
    spec_ids: tuple[Identifier, ...] = Field(max_length=1000)
    currencies: tuple[Identifier, ...] = Field(max_length=200)
    positions_complete: StrictBool
    currencies_complete: StrictBool
    evidence: StatementReference

    @model_validator(mode="after")
    def scope_contract(self):
        utc(self.from_exclusive)
        utc(self.through_inclusive)
        if self.from_exclusive > self.through_inclusive:
            raise ValueError("report_scope_interval_reversed")
        for values in (self.spec_ids, self.currencies):
            if len(values) != len(set(values)):
                raise ValueError("report_scope_duplicate_identity")
        return self


class PositionValuationInput(LedgerDTO):
    spec_id: Identifier
    settlement_mode: Literal["REALIZED_ON_CLOSE", "VARIATION_SETTLED", "UNKNOWN"]
    evidence: StatementReference


class AccountDeclarationsInput(LedgerDTO):
    universe: AccountUniverseInput
    wallet_semantics: WalletSemanticsInput
    valuation_policies: tuple[PositionValuationInput, ...] = Field(max_length=1000)

    @model_validator(mode="after")
    def same_scope(self):
        if self.universe.account_id != self.wallet_semantics.account_id:
            raise ValueError("report_declaration_account_mismatch")
        ids = [policy.spec_id for policy in self.valuation_policies]
        if len(ids) != len(set(ids)):
            raise ValueError("report_duplicate_valuation_policy")
        if not set(ids) <= set(self.universe.spec_ids):
            raise ValueError("report_valuation_policy_outside_universe")
        return self
