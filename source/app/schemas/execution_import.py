"""Candidate import DTOs. Server knowledge clocks are not request fields."""

import hashlib
import json
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, WithJsonSchema, model_validator

from app.domain.execution.contracts import InstrumentTerms, exact, utc


def exact_input(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise ValueError("ledger_exact_decimal_input_required")
    if isinstance(value, str) and len(value) > 96:
        raise ValueError("ledger_decimal_input_too_large")
    try:
        value = Decimal(value)
    except InvalidOperation as error:
        raise ValueError("ledger_decimal_invalid") from error
    exact(value)
    return value


ExactInput = Annotated[
    Decimal,
    BeforeValidator(exact_input),
    WithJsonSchema(
        {
            "anyOf": [{"type": "string", "maxLength": 96}, {"type": "integer"}],
            "description": (
                "Exact finite decimal string (preferred) or integer; NUMERIC(38,18), no float"
            ),
        },
        mode="validation",
    ),
]
Identifier = Annotated[str, Field(min_length=1, max_length=200, pattern=r"^\S(?:.*\S)?$")]


class LedgerDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SpecificationInput(LedgerDTO):
    spec_id: Identifier
    instrument_id: Identifier
    payoff: Literal["SPOT", "LINEAR", "INVERSE"]
    base_currency: Identifier
    quote_currency: Identifier
    settlement_currency: Identifier
    multiplier: ExactInput
    position_mode: Literal["NET"] = "NET"

    @model_validator(mode="after")
    def validate_terms(self):
        InstrumentTerms(**self.model_dump())
        return self


class FillInput(LedgerDTO):
    source: Identifier
    account_id: Identifier
    fill_id: Identifier
    executed_at: datetime
    signed_quantity: ExactInput
    price: ExactInput = Field(gt=0)
    order_at_timestamp: int | None = Field(default=None, strict=True, ge=0)

    @model_validator(mode="after")
    def validate_values(self):
        utc(self.executed_at)
        if self.signed_quantity == 0:
            raise ValueError("ledger_zero_quantity")
        return self


class StatementReference(LedgerDTO):
    # This is provenance supplied by the importer, not a claim that the
    # accounting service independently authenticated a venue statement.
    mode: Literal["statement_transcription"] = "statement_transcription"
    document_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    row_reference: Identifier


class FillImport(LedgerDTO):
    request_id: UUID
    fill: FillInput
    specification: SpecificationInput
    evidence: StatementReference


class FillReceipt(LedgerDTO):
    request_id: UUID
    status: Literal["created", "duplicate", "conflict"]
    fact_id: str | None
    fill_known_at: datetime | None
    accepted_at: datetime
    recorded_by: Identifier
    error_code: str | None = None
    source_validation: Literal["importer_asserted"] = "importer_asserted"

    @model_validator(mode="after")
    def validate_receipt(self):
        utc(self.accepted_at)
        if self.fill_known_at is not None:
            utc(self.fill_known_at)
            if self.fill_known_at > self.accepted_at:
                raise ValueError("ledger_receipt_knowledge_invalid")
        if (self.fact_id is None) != (self.fill_known_at is None):
            raise ValueError("ledger_receipt_fact_invalid")
        if self.status == "conflict":
            if self.error_code not in {
                "ledger_fill_identity_conflict",
                "ledger_spec_identity_conflict",
            }:
                raise ValueError("ledger_receipt_conflict_invalid")
        elif self.error_code is not None or self.fact_id is None:
            raise ValueError("ledger_receipt_success_invalid")
        if self.status == "created" and self.fill_known_at != self.accepted_at:
            raise ValueError("ledger_receipt_creation_clock_invalid")
        return self


class StoredFill(LedgerDTO):
    sequence: int = Field(ge=1, strict=True)
    fact_id: str
    fill: FillInput
    specification: SpecificationInput
    known_at: datetime
    economic_hash: str

    @model_validator(mode="after")
    def validate_knowledge(self):
        utc(self.known_at)
        if self.fill.executed_at > self.known_at:
            raise ValueError("ledger_stored_knowledge_invalid")
        return self


def canonical(value):
    """JSON-safe canonical values; economic equivalence ignores decimal scale."""
    if isinstance(value, BaseModel):
        return canonical(value.model_dump())
    if isinstance(value, Decimal):
        text = format(value, "f")
        return text.rstrip("0").rstrip(".") if "." in text else text
    if isinstance(value, datetime):
        utc(value)
        return value.isoformat(timespec="microseconds")
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, dict):
        return {key: canonical(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [canonical(item) for item in value]
    return value


def body_hash(value):
    encoded = json.dumps(canonical(value), sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode()).hexdigest()
