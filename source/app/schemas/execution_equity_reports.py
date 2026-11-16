"""Server captures are retained for replay; public publication requests contain only refs."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from app.domain.execution.contracts import utc
from app.schemas.execution_basis_api import PublishedBasis
from app.schemas.execution_cash import StoredCashEvent
from app.schemas.execution_equity import ReportedEquityPeriodSelection
from app.schemas.execution_equity_api import EquityPeriodValue
from app.schemas.execution_import import Identifier, LedgerDTO
from app.schemas.execution_report_inputs import PublishedReportInput


class EquityCapture(LedgerDTO):
    capture_version: Literal["equity-input-capture-v1"] = "equity-input-capture-v1"
    selection: ReportedEquityPeriodSelection
    start_wallet: PublishedBasis
    end_wallet: PublishedBasis
    report_inputs: tuple[PublishedReportInput, ...]
    coverage_claims: tuple[PublishedBasis, ...]
    cash_events: tuple[StoredCashEvent, ...]


class EquityReportPublication(LedgerDTO):
    request_id: UUID
    client_report_id: Identifier
    selection: ReportedEquityPeriodSelection


class EquityReportReceipt(LedgerDTO):
    request_id: UUID
    status: Literal["created", "duplicate", "conflict"]
    report_id: Identifier
    published_at: datetime
    accepted_at: datetime
    recorded_by: Identifier

    @model_validator(mode="after")
    def clocks(self):
        utc(self.published_at)
        utc(self.accepted_at)
        if self.published_at > self.accepted_at:
            raise ValueError("equity_report_receipt_clock_invalid")
        if self.status == "created" and self.published_at != self.accepted_at:
            raise ValueError("equity_report_creation_clock_invalid")
        return self


class PublishedEquityReport(LedgerDTO):
    report_id: Identifier
    sequence: int = Field(strict=True, ge=1)
    client_report_id: Identifier
    account_id: Identifier
    formula_version: str
    selection: ReportedEquityPeriodSelection
    input_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    result_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    published_at: datetime
    recorded_by: Identifier
    origin_request_id: UUID
    publication_status: Literal["published"] = "published"
    result: EquityPeriodValue


class EquityReportReplay(LedgerDTO):
    report_id: Identifier
    formula_version: str
    input_hash: str
    result_hash: str
    reproduced: Literal[True] = True
    result: EquityPeriodValue
