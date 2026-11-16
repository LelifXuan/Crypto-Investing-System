"""Immutable report prerequisites; acceptance clocks belong to the server."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import Field, model_validator

from app.domain.execution.contracts import utc
from app.schemas.execution_account_boundaries import VersionedDeclarations, VersionedSelections
from app.schemas.execution_import import ExactInput, Identifier, LedgerDTO, StatementReference


class InputIdentity(LedgerDTO):
    account_id: Identifier
    source: Identifier
    input_id: Identifier


class DeclarationFact(InputIdentity):
    kind: Literal["ACCOUNT_DECLARATION"]
    declarations: VersionedDeclarations

    @model_validator(mode="after")
    def validate_scope(self):
        scope = self.declarations.universe
        if scope.account_id != self.account_id or scope.declaration_id != self.input_id:
            raise ValueError("report_input_declaration_scope_invalid")
        return self


class SettlementSelectionFact(InputIdentity):
    kind: Literal["SETTLEMENT_SELECTION"]
    selection: VersionedSelections

    @model_validator(mode="after")
    def validate_scope(self):
        if (
            self.selection.account_id != self.account_id
            or self.selection.selection_id != self.input_id
            or self.selection.source != self.source
        ):
            raise ValueError("report_input_settlement_scope_invalid")
        return self


class DirectFXFact(InputIdentity):
    kind: Literal["FX_QUOTE"]
    price_at: datetime
    currency: Identifier
    reporting_currency: Identifier
    reporting_units_per_native: ExactInput = Field(gt=0)

    @model_validator(mode="after")
    def validate_quote(self):
        utc(self.price_at)
        if self.currency == self.reporting_currency:
            raise ValueError("report_input_fx_identity_quote_inapplicable")
        return self


class MarkFact(InputIdentity):
    kind: Literal["MARK_QUOTE"]
    spec_id: Identifier
    price_at: datetime
    price: ExactInput = Field(gt=0)

    @model_validator(mode="after")
    def validate_quote(self):
        utc(self.price_at)
        return self


ReportInput = Annotated[
    DeclarationFact | SettlementSelectionFact | DirectFXFact | MarkFact,
    Field(discriminator="kind"),
]


def input_clocks(fact):
    if isinstance(fact, DeclarationFact):
        scope = fact.declarations.universe
        return scope.from_exclusive, scope.through_inclusive
    if isinstance(fact, SettlementSelectionFact):
        return fact.selection.from_exclusive, fact.selection.through_inclusive
    return fact.price_at, fact.price_at


class ReportInputImport(LedgerDTO):
    request_id: UUID
    fact: ReportInput
    evidence: StatementReference


class ReportInputReceipt(LedgerDTO):
    request_id: UUID
    status: Literal["created", "duplicate", "conflict"]
    fact_id: Identifier | None
    fact_known_at: datetime | None
    accepted_at: datetime
    recorded_by: Identifier
    error_code: Literal["report_input_identity_conflict"] | None = None
    source_validation: Literal["importer_asserted"] = "importer_asserted"

    @model_validator(mode="after")
    def validate_receipt(self):
        utc(self.accepted_at)
        if self.fact_known_at is not None:
            utc(self.fact_known_at)
            if self.fact_known_at > self.accepted_at:
                raise ValueError("report_input_receipt_clock_invalid")
        if (self.fact_id is None) != (self.fact_known_at is None):
            raise ValueError("report_input_receipt_fact_invalid")
        if self.status == "conflict":
            if self.error_code is None:
                raise ValueError("report_input_conflict_reason_required")
        elif self.fact_id is None or self.error_code is not None:
            raise ValueError("report_input_receipt_success_invalid")
        if self.status == "created" and self.fact_known_at != self.accepted_at:
            raise ValueError("report_input_creation_clock_invalid")
        return self


class PublishedReportInput(LedgerDTO):
    sequence: int = Field(ge=1, strict=True)
    fact_id: Identifier
    fact: ReportInput
    economic_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    known_at: datetime
    recorded_by: Identifier
    origin_request_id: UUID
    origin_evidence: StatementReference
    source_validation: Literal["importer_asserted"] = "importer_asserted"

    @model_validator(mode="after")
    def validate_knowledge(self):
        utc(self.known_at)
        if input_clocks(self.fact)[1] > self.known_at:
            raise ValueError("report_input_knowledge_before_fact")
        return self


class ReportInputPage(LedgerDTO):
    account_id: Identifier
    as_of: datetime
    known_as_of: datetime
    items: tuple[PublishedReportInput, ...] = Field(max_length=20)
    next_cursor: str | None = None

    @model_validator(mode="after")
    def validate_page(self):
        utc(self.as_of)
        utc(self.known_as_of)
        if any(
            item.fact.account_id != self.account_id
            or input_clocks(item.fact)[0] > self.as_of
            or item.known_at > self.known_as_of
            for item in self.items
        ):
            raise ValueError("report_input_page_scope_or_clock_invalid")
        seq = [item.sequence for item in self.items]
        if seq != sorted(set(seq)):
            raise ValueError("report_input_page_order_invalid")
        return self


class ReportInputCursor(LedgerDTO):
    version: int = Field(default=1, strict=True, ge=1, le=1)
    stream: Literal["account-report-input-v1"] = "account-report-input-v1"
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
            raise ValueError("report_input_cursor_sequence_invalid")
        return self


class ReportInputAPIError(LedgerDTO):
    detail: str | list[dict[str, Any]]
