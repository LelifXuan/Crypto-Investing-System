"""Strict opening and coverage inputs; assertions do not authenticate source completeness."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StrictBool, model_validator

from app.domain.execution.cash_contracts import WalletOpening
from app.domain.execution.contracts import OpeningBasis, OpeningLot, utc
from app.schemas.execution_import import (
    ExactInput,
    Identifier,
    LedgerDTO,
    SpecificationInput,
    StatementReference,
)


class LotInput(LedgerDTO):
    lot_id: Identifier
    signed_quantity: ExactInput
    entry_price: ExactInput = Field(gt=0)

    @model_validator(mode="after")
    def lot_contract(self):
        OpeningLot(**self.model_dump())
        return self


class PositionOpeningInput(LedgerDTO):
    kind: Literal["POSITION_OPENING"]
    source: Identifier
    account_id: Identifier
    basis_id: Identifier
    effective_at: datetime
    specification: SpecificationInput
    # Input order is FIFO order; it must not be sorted by an arbitrary lot ID.
    lots: tuple[LotInput, ...] = Field(max_length=1000)

    @model_validator(mode="after")
    def position_contract(self):
        self.domain(self.effective_at)
        if self.specification.payoff == "SPOT" and any(
            lot.signed_quantity < 0 for lot in self.lots
        ):
            raise ValueError("opening_spot_borrow_basis_required")
        return self

    def domain(self, server_known_at):
        return OpeningBasis(
            basis_id=self.basis_id,
            account_id=self.account_id,
            spec_id=self.specification.spec_id,
            effective_at=self.effective_at,
            known_at=server_known_at,
            lots=tuple(OpeningLot(**lot.model_dump()) for lot in self.lots),
        )


class BalanceInput(LedgerDTO):
    currency: Identifier
    amount: ExactInput


class WalletOpeningInput(LedgerDTO):
    kind: Literal["WALLET_OPENING"]
    source: Identifier
    account_id: Identifier
    basis_id: Identifier
    effective_at: datetime
    balances: tuple[BalanceInput, ...] = Field(max_length=200)
    complete_currency_set: StrictBool

    @model_validator(mode="after")
    def wallet_contract(self):
        self.domain(self.effective_at)
        return self

    def domain(self, server_known_at):
        return WalletOpening(
            basis_id=self.basis_id,
            account_id=self.account_id,
            effective_at=self.effective_at,
            known_at=server_known_at,
            balances=tuple((item.currency, item.amount) for item in self.balances),
            complete_currency_set=self.complete_currency_set,
        )


class CoverageInput(LedgerDTO):
    kind: Literal["COVERAGE_DECLARATION"]
    source: Identifier
    account_id: Identifier
    coverage_id: Identifier
    stream: Literal["FILLS", "CASH"]
    spec_id: Identifier | None = None
    currency: Identifier | None = None
    # Scope is (from_exclusive, through_inclusive]; no last-event inference.
    from_exclusive: datetime
    through_inclusive: datetime

    @model_validator(mode="after")
    def declared_scope(self):
        utc(self.from_exclusive)
        utc(self.through_inclusive)
        if self.from_exclusive > self.through_inclusive:
            raise ValueError("coverage_interval_reversed")
        if self.stream == "FILLS":
            if self.spec_id is None or self.currency is not None:
                raise ValueError("coverage_fill_scope_required")
        elif self.currency is None or self.spec_id is not None:
            raise ValueError("coverage_cash_scope_required")
        return self


BasisInput = Annotated[
    PositionOpeningInput | WalletOpeningInput | CoverageInput,
    Field(discriminator="kind"),
]


class BasisImport(LedgerDTO):
    request_id: UUID
    fact: BasisInput
    evidence: StatementReference


class StoredBasis(LedgerDTO):
    fact_id: Identifier
    sequence: int = Field(strict=True, ge=1)
    fact: BasisInput
    known_at: datetime
    recorded_by: Identifier
    source_validation: Literal["importer_asserted"] = "importer_asserted"

    @model_validator(mode="after")
    def server_clock_contract(self):
        utc(self.known_at)
        effective = (
            self.fact.through_inclusive
            if isinstance(self.fact, CoverageInput)
            else self.fact.effective_at
        )
        if effective > self.known_at:
            raise ValueError("basis_knowledge_before_effective_fact")
        return self
