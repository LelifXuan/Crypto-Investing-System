"""Immutable execution/publication receipts; job state is availability metadata only."""

import hashlib
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from app.schemas.refresh import RefreshReceipt
from app.schemas.research import (
    ExactResearchDecimal,
    ResearchHistory,
    ResearchModel,
    ResearchSeries,
)
from app.schemas.research_diagnostic import (
    DiagnosticCandidate,
    DiagnosticExcursion,
    DiagnosticFormation,
    DiagnosticGeometry,
    DiagnosticPriceOutcome,
    DiagnosticReport,
)
from app.schemas.research_diagnostic_registry import REGISTRATION_PATTERN
from app.schemas.research_experiment_common import Family
from app.schemas.research_momentum import MomentumDecimal
from app.schemas.research_strategy import strategy_identity, strategy_payload_hash

Hash = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
EXECUTION_PATTERN = r"^research-diagnostic-execution:[0-9a-f]{64}$"
ExecutionID = Annotated[str, Field(pattern=EXECUTION_PATTERN)]
BatchID = Annotated[str, Field(pattern=r"^research-diagnostic-batch:[0-9a-f]{64}$")]
ReportID = Annotated[str, Field(pattern=r"^research-diagnostic-report:[0-9a-f]{64}$")]
TerminalID = Annotated[str, Field(pattern=r"^research-diagnostic-terminal:[0-9a-f]{64}$")]
RegistrationID = Annotated[str, Field(pattern=REGISTRATION_PATTERN)]


def execution_content_id(kind, *parts):
    return (
        f"research-diagnostic-{kind}:"
        + hashlib.sha256(":".join(map(str, parts)).encode()).hexdigest()
    )


class DiagnosticExecutionWrite(ResearchModel):
    request_id: UUID
    registration_id: RegistrationID
    expected_execution_id: ExecutionID | None = None


class DiagnosticExecutionBinding(ResearchModel):
    execution_id: ExecutionID
    registration_id: RegistrationID
    tenant_id: str = Field(min_length=1, max_length=100)
    actor_id: str = Field(min_length=1, max_length=100)
    recorded_at: datetime
    source_cutoff: datetime
    protocol_hash: Hash
    input_manifest_hash: Hash
    implementation_document: Hash
    methodology_version: Literal["historical-price-diagnostic-methodology-v1"] = (
        "historical-price-diagnostic-methodology-v1"
    )
    point_in_time_claim: Literal[False] = False
    authority: Literal["none"] = "none"

    @field_validator("recorded_at", "source_cutoff")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def actual_publication_clock(self):
        if self.recorded_at < self.source_cutoff:
            raise ValueError("diagnostic_execution_publication_clock_regression")
        return self


class DiagnosticExecutionAttempt(DiagnosticExecutionBinding):
    version: Literal["historical-diagnostic-execution-attempt-v1"] = (
        "historical-diagnostic-execution-attempt-v1"
    )
    previous_execution_id: ExecutionID | None = None
    execution_number: int = Field(ge=1, strict=True)
    request: DiagnosticExecutionWrite
    request_hash: Hash
    job_id: str = Field(pattern=r"^[0-9a-f]{32}$")

    @model_validator(mode="after")
    def immutable_request(self):
        if (
            self.execution_id
            != "research-diagnostic-execution:"
            + strategy_identity(self.tenant_id, self.request.request_id)
            or self.request_hash != strategy_payload_hash(self.request)
            or self.request.registration_id != self.registration_id
            or self.request.expected_execution_id != self.previous_execution_id
            or (self.execution_number == 1) != (self.previous_execution_id is None)
        ):
            raise ValueError("diagnostic_execution_attempt_identity_invalid")
        return self


class DiagnosticExecutionPage(ResearchModel):
    version: Literal["historical-diagnostic-execution-page-v1"] = (
        "historical-diagnostic-execution-page-v1"
    )
    registration_id: RegistrationID
    as_of: datetime
    snapshot_execution_id: ExecutionID | None = None
    next_cursor: ExecutionID | None = None
    total_attempts: int = Field(ge=0, strict=True)
    items: tuple[DiagnosticExecutionAttempt, ...] = Field(max_length=50)

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def bound_inventory(self):
        if (self.total_attempts == 0) != (self.snapshot_execution_id is None):
            raise ValueError("diagnostic_execution_page_anchor_invalid")
        if any(
            v.registration_id != self.registration_id or v.recorded_at > self.as_of
            for v in self.items
        ):
            raise ValueError("diagnostic_execution_page_scope_or_clock_invalid")
        numbers = [v.execution_number for v in self.items]
        if numbers != sorted(set(numbers), reverse=True):
            raise ValueError("diagnostic_execution_page_order_invalid")
        if self.next_cursor is not None and (
            not self.items or self.next_cursor != self.items[-1].execution_id
        ):
            raise ValueError("diagnostic_execution_page_cursor_invalid")
        return self


class DiagnosticBatchReceipt(DiagnosticExecutionBinding):
    version: Literal["historical-diagnostic-batch-receipt-v1"] = (
        "historical-diagnostic-batch-receipt-v1"
    )
    batch_id: BatchID
    offset: int = Field(ge=0, strict=True)
    candidate_count: int = Field(ge=1, le=128, strict=True)
    total_candidates: int = Field(ge=1, le=250000, strict=True)
    dataset_hash: Hash
    candidate_document: Hash
    document_bytes: int = Field(gt=0, le=16 * 1024 * 1024, strict=True)

    @model_validator(mode="after")
    def interval_and_identity(self):
        if (
            self.batch_id != execution_content_id("batch", self.execution_id, self.offset)
            or self.offset + self.candidate_count > self.total_candidates
        ):
            raise ValueError("diagnostic_batch_receipt_interval_or_identity_invalid")
        return self


class DiagnosticReportReceipt(DiagnosticExecutionBinding):
    version: Literal["historical-diagnostic-report-receipt-v1"] = (
        "historical-diagnostic-report-receipt-v1"
    )
    report_id: ReportID
    dataset_hash: Hash
    report_document: Hash
    batch_ids: tuple[BatchID, ...] = Field(min_length=1, max_length=50000)
    total_candidates: int = Field(ge=1, le=250000, strict=True)
    document_bytes: int = Field(gt=0, le=16 * 1024 * 1024, strict=True)

    @model_validator(mode="after")
    def complete_publication_identity(self):
        if self.report_id != execution_content_id(
            "report", self.execution_id, self.report_document
        ) or len(self.batch_ids) != len(set(self.batch_ids)):
            raise ValueError("diagnostic_report_receipt_identity_invalid")
        return self


class DiagnosticExecutionTerminal(DiagnosticExecutionBinding):
    version: Literal["historical-diagnostic-execution-terminal-v1"] = (
        "historical-diagnostic-execution-terminal-v1"
    )
    terminal_id: TerminalID
    status: Literal["published", "failed", "interrupted"]
    reason: str | None = Field(default=None, min_length=1, max_length=120, pattern=r"^[a-z0-9_]+$")
    report_id: ReportID | None = None

    @model_validator(mode="after")
    def terminal_identity(self):
        if self.terminal_id != execution_content_id("terminal", self.execution_id):
            raise ValueError("diagnostic_execution_terminal_identity_invalid")
        if self.status == "published":
            if self.report_id is None or self.reason is not None:
                raise ValueError("diagnostic_publication_requires_report_only")
        elif self.report_id is not None or self.reason is None:
            raise ValueError("diagnostic_failed_execution_requires_reason_only")
        return self


class DiagnosticExecutionView(ResearchModel):
    version: Literal["historical-diagnostic-execution-view-v1"] = (
        "historical-diagnostic-execution-view-v1"
    )
    attempt: DiagnosticExecutionAttempt
    terminal: DiagnosticExecutionTerminal | None = None
    job: RefreshReceipt
    status: Literal["queued", "running", "published", "failed", "interrupted"]
    checked_at: datetime
    published_batches: int = Field(ge=0, strict=True)
    published_candidates: int = Field(ge=0, le=250000, strict=True)

    @field_validator("checked_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def bound_job_and_terminal(self):
        if self.job.job_id != self.attempt.job_id:
            raise ValueError("diagnostic_execution_job_binding_invalid")
        if self.terminal is not None and (
            self.terminal.execution_id != self.attempt.execution_id
            or self.terminal.registration_id != self.attempt.registration_id
            or self.terminal.tenant_id != self.attempt.tenant_id
            or self.status != self.terminal.status
        ):
            raise ValueError("diagnostic_execution_terminal_binding_invalid")
        if self.terminal is None and self.status == "published":
            raise ValueError("diagnostic_execution_cannot_publish_without_terminal")
        return self


class DiagnosticReportRead(ResearchModel):
    version: Literal["historical-diagnostic-report-read-v1"] = (
        "historical-diagnostic-report-read-v1"
    )
    execution_id: ExecutionID
    registration_id: RegistrationID
    report_id: ReportID
    published_at: datetime
    implementation_document: Hash
    report: DiagnosticReport

    @field_validator("published_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)


class DiagnosticArmSummary(ResearchModel):
    family: Family
    status: Literal[
        "completed",
        "no_trade",
        "open",
        "waiting",
        "source_unavailable",
        "ambiguous",
        "coverage_gap",
        "unexecutable",
        "filtered",
        "purged",
    ]
    reason: str | None = None
    geometry: DiagnosticGeometry | None = None
    net_return_percent: ExactResearchDecimal | None = None
    recommended_percent: MomentumDecimal | None = Field(default=None, ge=0, le=20)
    excursions: tuple[DiagnosticExcursion, ...] = Field(default=(), max_length=10)


class DiagnosticCandidateSummary(ResearchModel):
    candidate_id: str = Field(pattern=r"^diagnostic-candidate:[0-9a-f]{64}$")
    offset: int = Field(ge=0, strict=True)
    series: ResearchSeries
    split: Literal["development", "validation", "test"]
    primary_selection: Literal["selected", "overlapping", "purged"]
    decision_at: datetime
    outcome_horizon_at: datetime
    source_snapshot_id: str | None = Field(default=None, pattern=r"^research-price:[0-9a-f]{64}$")
    source_known_at: datetime | None = None
    formation: DiagnosticFormation | None = None
    price_outcome: DiagnosticPriceOutcome | None = None
    arms: tuple[DiagnosticArmSummary, ...] = Field(min_length=3, max_length=3)
    cohort: Literal["retrospective_archive_prefix_not_pit"] = "retrospective_archive_prefix_not_pit"

    @field_validator("decision_at", "outcome_horizon_at", "source_known_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None


class DiagnosticCandidatePage(ResearchModel):
    version: Literal["historical-diagnostic-candidate-page-v1"] = (
        "historical-diagnostic-candidate-page-v1"
    )
    execution_id: ExecutionID
    registration_id: RegistrationID
    report_id: ReportID
    dataset_hash: Hash
    source_cutoff: datetime
    published_at: datetime
    offset: int = Field(ge=0, strict=True)
    total_candidates: int = Field(ge=1, le=250000, strict=True)
    next_offset: int | None = Field(default=None, ge=0, strict=True)
    items: tuple[DiagnosticCandidateSummary, ...] = Field(max_length=128)

    @field_validator("source_cutoff", "published_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def contiguous(self):
        end = self.offset + len(self.items)
        if not 0 <= self.offset <= end <= self.total_candidates or (
            end < self.total_candidates and not self.items
        ):
            raise ValueError("diagnostic_candidate_page_interval_invalid")
        if tuple(v.offset for v in self.items) != tuple(range(self.offset, end)):
            raise ValueError("diagnostic_candidate_page_not_contiguous")
        if self.next_offset != (end if end < self.total_candidates else None):
            raise ValueError("diagnostic_candidate_page_next_offset_invalid")
        return self


class DiagnosticCandidateDetail(ResearchModel):
    version: Literal["historical-diagnostic-candidate-detail-v1"] = (
        "historical-diagnostic-candidate-detail-v1"
    )
    execution_id: ExecutionID
    registration_id: RegistrationID
    report_id: ReportID
    dataset_hash: Hash
    published_at: datetime
    candidate: DiagnosticCandidate

    @field_validator("published_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)
