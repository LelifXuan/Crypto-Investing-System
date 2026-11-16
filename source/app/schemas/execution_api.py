"""Execution-management REST contracts, independent of research allocation."""

from datetime import datetime
from uuid import UUID

from pydantic import Field, model_validator

from app.domain.execution.contracts import utc
from app.schemas.execution_import import Identifier, LedgerDTO, StoredFill


class AccountRegistration(LedgerDTO):
    request_id: UUID
    label: Identifier
    venue: Identifier
    reporting_currency: Identifier


class ExecutionAccountRead(LedgerDTO):
    account_id: Identifier
    label: Identifier
    venue: Identifier
    reporting_currency: Identifier
    status: Identifier
    registered_at: datetime

    @model_validator(mode="after")
    def validate_clock(self):
        utc(self.registered_at)
        return self


class AccountRegistrationReceipt(LedgerDTO):
    request_id: UUID
    recorded_by: Identifier
    account: ExecutionAccountRead


class ExecutionAccountPage(LedgerDTO):
    items: tuple[ExecutionAccountRead, ...]
    next_cursor: str | None = None


class ExecutionFillPage(LedgerDTO):
    account_id: Identifier
    as_of: datetime
    items: tuple[StoredFill, ...]
    next_cursor: str | None = None


class ExecutionFillCursor(LedgerDTO):
    version: int = Field(default=1, ge=1, le=1, strict=True)
    tenant_key: str = Field(pattern=r"^[0-9a-f]{64}$")
    account_id: Identifier
    as_of: datetime
    after_known_at: datetime
    after_fact_id: Identifier
    fence_sequence: int = Field(ge=0, strict=True)

    @model_validator(mode="after")
    def validate_clock(self):
        utc(self.as_of)
        utc(self.after_known_at)
        if self.after_known_at > self.as_of:
            raise ValueError("ledger_cursor_clock_invalid")
        return self
