"""Candidate journal read/receipt DTOs; no source verification or trading rights."""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import Field, model_validator

from app.domain.execution.contracts import utc
from app.schemas.execution_basis import CoverageInput, StoredBasis
from app.schemas.execution_import import Identifier, LedgerDTO, StatementReference


def effective_at(fact):
    return fact.from_exclusive if isinstance(fact, CoverageInput) else fact.effective_at


class PublishedBasis(StoredBasis):
    economic_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    origin_request_id: UUID
    origin_evidence: StatementReference


class BasisReceipt(LedgerDTO):
    request_id: UUID
    status: Literal["created", "duplicate", "conflict"]
    fact_id: Identifier | None
    fact_known_at: datetime | None
    accepted_at: datetime
    recorded_by: Identifier
    error_code: Literal["basis_identity_conflict", "basis_spec_identity_conflict"] | None = None
    source_validation: Literal["importer_asserted"] = "importer_asserted"

    @model_validator(mode="after")
    def validate_receipt(self):
        utc(self.accepted_at)
        if self.fact_known_at is not None:
            utc(self.fact_known_at)
            if self.fact_known_at > self.accepted_at:
                raise ValueError("basis_receipt_clock_invalid")
        if (self.fact_id is None) != (self.fact_known_at is None):
            raise ValueError("basis_receipt_fact_invalid")
        if self.status == "conflict":
            if self.error_code is None:
                raise ValueError("basis_conflict_reason_required")
        elif self.fact_id is None or self.error_code is not None:
            raise ValueError("basis_receipt_success_invalid")
        if self.status == "created" and self.fact_known_at != self.accepted_at:
            raise ValueError("basis_receipt_creation_clock_invalid")
        return self


class BasisPage(LedgerDTO):
    account_id: Identifier
    as_of: datetime
    known_as_of: datetime
    # Nested FIFO lots make a basis record heavier than a cash/fill record.
    items: tuple[PublishedBasis, ...] = Field(max_length=100)
    next_cursor: str | None = None

    @model_validator(mode="after")
    def validate_page(self):
        utc(self.as_of)
        utc(self.known_as_of)
        if any(
            item.fact.account_id != self.account_id
            or effective_at(item.fact) > self.as_of
            or item.known_at > self.known_as_of
            for item in self.items
        ):
            raise ValueError("basis_page_scope_or_clock_invalid")
        sequences = [item.sequence for item in self.items]
        if sequences != sorted(set(sequences)):
            raise ValueError("basis_page_order_invalid")
        return self


class BasisCursor(LedgerDTO):
    version: int = Field(default=1, strict=True, ge=1, le=1)
    stream: Literal["opening-coverage-v1"] = "opening-coverage-v1"
    tenant_key: str = Field(pattern=r"^[0-9a-f]{64}$")
    account_id: Identifier
    as_of: datetime
    known_as_of: datetime
    fence_sequence: int = Field(strict=True, ge=0)
    after_sequence: int = Field(strict=True, ge=0)

    @model_validator(mode="after")
    def validate_cursor(self):
        utc(self.as_of)
        utc(self.known_as_of)
        if self.after_sequence > self.fence_sequence:
            raise ValueError("basis_cursor_sequence_invalid")
        return self


class BasisAPIError(LedgerDTO):
    detail: str | list[dict[str, Any]]
