"""Reference-only read plans and server-owned capture packets, never a PnL."""

from dataclasses import dataclass
from datetime import datetime

from pydantic import Field, model_validator

from app.domain.execution.contracts import utc
from app.schemas.execution_basis_api import PublishedBasis
from app.schemas.execution_cash import StoredCashEvent
from app.schemas.execution_import import Identifier, LedgerDTO, SpecificationInput, StoredFill
from app.schemas.execution_report_inputs import PublishedReportInput

CAPTURE_VERSION = "fixed-boundary-reconstruction-read-v1"


class ReconstructionReadPlan(LedgerDTO):
    account_id: Identifier
    period_start: datetime
    period_end: datetime
    known_as_of: datetime
    declaration_fact_id: Identifier
    selection_fact_ids: tuple[Identifier, ...] = Field(max_length=1000)
    additional_position_fact_ids: tuple[Identifier, ...] = Field(default=(), max_length=1000)
    coverage_fact_ids: tuple[Identifier, ...] = Field(default=(), max_length=2000)
    valuation_fact_ids: tuple[Identifier, ...] = Field(default=(), max_length=2000)

    @model_validator(mode="after")
    def limits(self):
        for clock in (self.period_start, self.period_end, self.known_as_of):
            utc(clock)
        if not self.period_start <= self.period_end <= self.known_as_of:
            raise ValueError("capture_plan_clocks_invalid")
        for refs in (
            self.selection_fact_ids,
            self.additional_position_fact_ids,
            self.coverage_fact_ids,
            self.valuation_fact_ids,
        ):
            if len(set(refs)) != len(refs):
                raise ValueError("capture_plan_duplicate_reference")
        refs = (self.declaration_fact_id, *self.selection_fact_ids, *self.valuation_fact_ids)
        if len(set(refs)) != len(refs):
            raise ValueError("capture_plan_role_reference_overlap")
        if set(self.additional_position_fact_ids) & set(self.coverage_fact_ids):
            raise ValueError("capture_plan_basis_role_overlap")
        return self


@dataclass(frozen=True)
class ReadFences:
    fills: int
    cash: int
    basis: int
    report_inputs: int


@dataclass(frozen=True)
class CaptureHeader:
    version: str
    account_id: str
    captured_at: datetime
    plan: ReconstructionReadPlan
    fences: ReadFences
    declaration: PublishedReportInput
    selections: tuple[PublishedReportInput, ...]
    wallet: PublishedBasis
    positions: tuple[PublishedBasis, ...]
    coverage: tuple[PublishedBasis, ...]
    valuations: tuple[PublishedReportInput, ...]
    specifications: tuple[SpecificationInput, ...]
    fills_after: datetime
    cash_after: datetime
    header_hash: str
    read_completeness_only: bool = True
    source_coverage_verified: bool = False


@dataclass(frozen=True)
class FactChunk:
    kind: str
    facts: tuple[StoredFill | StoredCashEvent, ...]
    digest_before: str
    digest_after: str


@dataclass(frozen=True)
class CaptureSeal:
    header_hash: str
    facts_digest: str
    fill_count: int
    cash_count: int
    accounted_bytes: int
    read_complete: bool = True
    source_coverage_verified: bool = False


@dataclass(frozen=True)
class CompleteExecutionCapture:
    header: CaptureHeader
    fills: tuple[StoredFill, ...]
    cash_events: tuple[StoredCashEvent, ...]
    seal: CaptureSeal


class CaptureReadBudgetExceeded(ValueError):
    def __init__(self, header_hash, kind, after_sequence, fence, counts):
        super().__init__("capture_read_budget_exceeded")
        self.header_hash, self.kind = header_hash, kind
        self.after_sequence, self.fence, self.counts = after_sequence, fence, counts
        self.read_complete = False
