"""Reported money events require explicit signed native-wallet semantics."""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import Field, model_validator

from app.domain.execution.cash_contracts import MoneyEvent
from app.domain.execution.contracts import utc
from app.schemas.execution_import import ExactInput, Identifier, LedgerDTO, StatementReference


class CashEventInput(LedgerDTO):
    source: Identifier
    account_id: Identifier
    event_id: Identifier
    kind: Literal["FEE", "FUNDING", "TRANSFER", "SETTLEMENT"]
    currency: Identifier
    wallet_delta: ExactInput
    effective_at: datetime
    transfer_scope: Literal["EXTERNAL", "INTERNAL", "UNKNOWN"] | None = None
    instrument_id: Identifier | None = None
    fill_fact_id: Identifier | None = None

    @model_validator(mode="after")
    def validate_event(self):
        utc(self.effective_at)
        if self.kind == "TRANSFER":
            if self.transfer_scope is None:
                raise ValueError("cash_transfer_scope_required")
        elif self.transfer_scope is not None:
            raise ValueError("cash_transfer_scope_inapplicable")
        # Sign convention is explicit: positive credits native wallet, negative
        # debits it. A positive FEE is a rebate, never silently sign-flipped.
        return self

    def domain(self, known_at):
        return MoneyEvent(
            **self.model_dump(exclude={"instrument_id", "fill_fact_id"}), known_at=known_at
        )


class CashImport(LedgerDTO):
    request_id: UUID
    event: CashEventInput
    evidence: StatementReference


class CashReceipt(LedgerDTO):
    request_id: UUID
    status: Literal["created", "duplicate", "conflict"]
    fact_id: Identifier | None
    fact_known_at: datetime | None
    accepted_at: datetime
    recorded_by: Identifier
    source_validation: Literal["importer_asserted"] = "importer_asserted"

    @model_validator(mode="after")
    def clocks(self):
        utc(self.accepted_at)
        if self.fact_known_at is not None:
            utc(self.fact_known_at)
            if self.fact_known_at > self.accepted_at:
                raise ValueError("cash_receipt_clocks_invalid")
        if (self.fact_id is None) != (self.fact_known_at is None):
            raise ValueError("cash_receipt_fact_invalid")
        if self.status != "conflict" and self.fact_id is None:
            raise ValueError("cash_receipt_fact_required")
        if self.status == "created" and self.fact_known_at != self.accepted_at:
            raise ValueError("cash_receipt_creation_clock_invalid")
        return self


class StoredCashEvent(LedgerDTO):
    fact_id: Identifier
    sequence: int = Field(ge=1, strict=True)
    event: CashEventInput
    known_at: datetime
    recorded_by: Identifier
    economic_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_validation: Literal["importer_asserted"] = "importer_asserted"

    @model_validator(mode="after")
    def clocks(self):
        self.event.domain(self.known_at)
        return self


class CashEventPage(LedgerDTO):
    account_id: Identifier
    as_of: datetime
    known_as_of: datetime
    items: tuple[StoredCashEvent, ...] = Field(max_length=1000)
    next_cursor: str | None = None

    @model_validator(mode="after")
    def clocks_and_order(self):
        utc(self.as_of)
        utc(self.known_as_of)
        if any(
            item.event.account_id != self.account_id
            or item.event.effective_at > self.as_of
            or item.known_at > self.known_as_of
            for item in self.items
        ):
            raise ValueError("cash_page_scope_or_clock_mismatch")
        sequences = [item.sequence for item in self.items]
        if sequences != sorted(set(sequences)):
            raise ValueError("cash_page_sequence_order_invalid")
        return self


class CashCursor(LedgerDTO):
    version: int = Field(default=1, ge=1, le=1, strict=True)
    stream: Literal["native-cash-v1"] = "native-cash-v1"
    tenant_key: str = Field(pattern=r"^[0-9a-f]{64}$")
    account_id: Identifier
    as_of: datetime
    known_as_of: datetime
    fence_sequence: int = Field(ge=0, strict=True)
    after_sequence: int = Field(ge=0, strict=True)

    @model_validator(mode="after")
    def clocks(self):
        utc(self.as_of)
        utc(self.known_as_of)
        if self.after_sequence > self.fence_sequence:
            raise ValueError("cash_cursor_after_fence")
        return self


class CashAPIError(LedgerDTO):
    detail: str | list[dict[str, Any]]
