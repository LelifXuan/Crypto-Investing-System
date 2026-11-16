"""Reported statement observations; deliberately not execution-fill contracts."""

from datetime import datetime
from fractions import Fraction
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import Field, model_validator

from app.domain.execution.contracts import utc
from app.schemas.execution_import import ExactInput, Identifier, LedgerDTO, body_hash, canonical


class StrategyStatementRow(LedgerDTO):
    schema_version: Literal["okx-strategy-statement-row-v1"] = "okx-strategy-statement-row-v1"
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_record_number: int = Field(ge=3, strict=True)
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    account_metadata_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    observed_at: datetime
    # Separate import clock; the CSV local date is never a knowledge timestamp.
    known_at: datetime
    strategy_id: Identifier
    order_id: Identifier
    strategy_type_reported: Identifier
    currency: Identifier
    symbol_reported: Identifier
    fee_rate_reported: ExactInput
    fee_reported: ExactInput
    quantity_reported: ExactInput
    balance_before_reported: ExactInput
    balance_after_reported: ExactInput
    balance_change_reported: ExactInput
    amount_scope: Literal["statement_row_reported_balance"] = "statement_row_reported_balance"

    @model_validator(mode="after")
    def validate_row(self):
        utc(self.observed_at)
        utc(self.known_at)
        if self.observed_at > self.known_at:
            raise ValueError("statement_observation_in_future")
        # Use rational differences rather than caller-context Decimal rounding.
        if Fraction(self.balance_after_reported) - Fraction(
            self.balance_before_reported
        ) != Fraction(self.balance_change_reported):
            raise ValueError("statement_balance_equation_mismatch")
        return self


def statement_row_hash(row: StrategyStatementRow) -> str:
    """Content identity excludes the parser's declared knowledge clock.

    Re-reading one original row later must not create another economic row.
    The original parser payload is still retained by the stored observation;
    this digest authenticates neither the CSV nor the importer's assertions.
    """
    payload = canonical(row)
    payload.pop("known_at")
    return body_hash(payload)


class StatementBatchImport(LedgerDTO):
    request_id: UUID
    account_id: Identifier
    rows: tuple[StrategyStatementRow, ...] = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def validate_batch(self):
        documents = {(row.source_sha256, row.account_metadata_sha256) for row in self.rows}
        if len(documents) != 1:
            raise ValueError("statement_batch_document_identity_mismatch")
        numbers = [row.source_record_number for row in self.rows]
        if len(numbers) != len(set(numbers)):
            raise ValueError("statement_batch_duplicate_row_number")
        return self


class StatementImportReceipt(LedgerDTO):
    request_id: UUID
    status: Literal["created", "duplicate", "conflict"]
    accepted_at: datetime
    recorded_by: Identifier
    created_count: int = Field(ge=0, le=1000, strict=True)
    duplicate_count: int = Field(ge=0, le=1000, strict=True)
    fact_ids: tuple[Identifier, ...] = Field(max_length=1000)
    conflict_rows: tuple[Annotated[int, Field(ge=3, strict=True)], ...] = Field(
        default=(), max_length=1000
    )
    source_validation: Literal["importer_asserted"] = "importer_asserted"

    @model_validator(mode="after")
    def validate_receipt(self):
        utc(self.accepted_at)
        count = self.created_count + self.duplicate_count
        if len(set(self.fact_ids)) != len(self.fact_ids) or len(set(self.conflict_rows)) != len(
            self.conflict_rows
        ):
            raise ValueError("statement_receipt_duplicate_identity")
        if any(isinstance(number, bool) or number < 3 for number in self.conflict_rows):
            raise ValueError("statement_receipt_invalid_row_number")
        if self.status == "conflict":
            if count or self.fact_ids or not self.conflict_rows:
                raise ValueError("statement_receipt_conflict_not_atomic")
        elif (
            self.conflict_rows
            or not 1 <= count <= 1000
            or count != len(self.fact_ids)
            or (self.status == "created" and self.created_count == 0)
            or (self.status == "duplicate" and self.created_count != 0)
        ):
            raise ValueError("statement_receipt_success_invalid")
        return self


class StatementObservationRead(LedgerDTO):
    fact_id: Identifier
    sequence: int = Field(ge=1, strict=True)
    account_id: Identifier
    known_at: datetime
    recorded_by: Identifier
    row_body_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    row_payload_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    row: StrategyStatementRow
    source_validation: Literal["importer_asserted"] = "importer_asserted"

    @model_validator(mode="after")
    def validate_observation(self):
        # This outer clock is assigned by the importer service after acceptance.
        # row.known_at remains the parser/importer's original declared timestamp.
        utc(self.known_at)
        if self.row.known_at > self.known_at:
            raise ValueError("statement_registration_clock_precedes_declared_knowledge")
        if (
            statement_row_hash(self.row) != self.row_body_hash
            or body_hash(self.row) != self.row_payload_hash
        ):
            raise ValueError("statement_persisted_row_hash_mismatch")
        return self


class StatementObservationPage(LedgerDTO):
    account_id: Identifier
    as_of: datetime
    known_as_of: datetime
    items: tuple[StatementObservationRead, ...] = Field(max_length=1000)
    next_cursor: str | None = None

    @model_validator(mode="after")
    def validate_page(self):
        utc(self.as_of)
        utc(self.known_as_of)
        if any(
            item.account_id != self.account_id
            or item.row.observed_at > self.as_of
            or item.known_at > self.known_as_of
            for item in self.items
        ):
            raise ValueError("statement_page_scope_or_clock_mismatch")
        sequences = [item.sequence for item in self.items]
        if sequences != sorted(set(sequences)):
            raise ValueError("statement_page_sequence_order_invalid")
        return self


class StatementObservationCursor(LedgerDTO):
    version: int = Field(default=1, ge=1, le=1, strict=True)
    tenant_key: str = Field(pattern=r"^[0-9a-f]{64}$")
    account_id: Identifier
    as_of: datetime
    known_as_of: datetime
    fence_sequence: int = Field(ge=0, strict=True)
    after_sequence: int = Field(ge=0, strict=True)

    @model_validator(mode="after")
    def validate_cursor(self):
        utc(self.as_of)
        utc(self.known_as_of)
        if self.after_sequence > self.fence_sequence:
            raise ValueError("statement_cursor_after_fence")
        return self


class StatementAPIError(LedgerDTO):
    """Domain availability code or the framework's request-validation details."""

    detail: str | list[dict[str, Any]]
