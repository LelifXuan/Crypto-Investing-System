"""Provider-labelled daily transfers are separate from executions and entities."""

from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.research import EvidenceFact, EvidenceRecord, ResearchHistory, ResearchModel

OnchainAsset = Literal["BTC", "ETH", "HYPE", "OKB"]


class OnchainReportGap(ResearchModel):
    report_time: datetime
    missing_metrics: tuple[Literal["inflow", "outflow"], ...] = Field(min_length=1, max_length=2)

    @field_validator("report_time")
    @classmethod
    def utc(cls, value):
        value = ResearchHistory.aware_utc(value)
        if value.hour or value.minute or value.second or value.microsecond:
            raise ValueError("onchain_gap_requires_daily_label")
        return value


class OnchainDocument(ResearchModel):
    source_url: str
    parameters: dict[str, str | int]
    received_at: datetime
    status_code: int = Field(ge=100, le=599)
    body_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("source_url")
    @classmethod
    def public(cls, value):
        return EvidenceFact.document_url(value)

    @field_validator("parameters", mode="before")
    @classmethod
    def query_parameters(cls, values):
        if not isinstance(values, dict) or any(type(v) not in {str, int} for v in values.values()):
            raise ValueError("onchain_parameters_require_exact_scalars")
        return values

    @field_validator("received_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)


class OnchainAttempt(ResearchModel):
    schema_version: Literal["research-onchain-attempt-v1"] = "research-onchain-attempt-v1"
    asset: Literal["BTC", "ETH"]
    parser_version: Literal["coinmetrics-exchange-transfers-v1"] = (
        "coinmetrics-exchange-transfers-v1"
    )
    status: Literal["ready", "source_unavailable"]
    checked_at: datetime
    error_code: str | None = None
    fact_count: int | None = Field(default=None, ge=1, le=14)
    fact_ids: tuple[str, ...] = Field(default=(), max_length=14)
    archive_document_hashes: tuple[str, ...] = Field(default=(), max_length=14)
    documents: tuple[OnchainDocument, ...] = Field(default=(), max_length=6)
    omitted_reports: tuple[OnchainReportGap, ...] = Field(default=(), max_length=14)

    @field_validator("checked_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def coherent(self):
        if any(doc.received_at > self.checked_at for doc in self.documents):
            raise ValueError("onchain_attempt_clock_invalid")
        if len({gap.report_time for gap in self.omitted_reports}) != len(
            self.omitted_reports
        ) or any(gap.report_time.date() >= self.checked_at.date() for gap in self.omitted_reports):
            raise ValueError("onchain_gap_clock_or_identity_invalid")
        if self.status == "ready" and (
            not self.fact_ids
            or self.fact_count != len(self.fact_ids)
            or len(self.archive_document_hashes) != len(self.fact_ids)
            or len(set(self.fact_ids)) != len(self.fact_ids)
            or self.error_code is not None
            or len(self.documents) < 2
        ):
            raise ValueError("onchain_success_reference_invalid")
        if self.status == "source_unavailable" and (self.fact_ids or self.fact_count is not None):
            raise ValueError("onchain_failure_is_not_zero_activity")
        return self


class ResearchOnchainView(ResearchModel):
    schema_version: Literal["research-onchain-view-v1"] = "research-onchain-view-v1"
    source: Literal["coinmetrics"] = "coinmetrics"
    asset: OnchainAsset
    scope: Literal["asset_chain_background_independent_of_product"] = (
        "asset_chain_background_independent_of_product"
    )
    as_of: datetime
    status: Literal[
        "ready", "stale", "stale_revalidating", "building", "source_unavailable", "not_applicable"
    ]
    records: tuple[EvidenceRecord, ...] = Field(default=(), max_length=14)
    omitted_reports: tuple[OnchainReportGap, ...] = Field(default=(), max_length=14)
    checked_at: datetime | None = None
    published_at: datetime | None = None
    publication_attempt_id: str | None = None
    error_code: str | None = None
    refresh_job_id: str | None = None
    decision_use: Literal["descriptive_daily_transfers_only_no_direction"] = (
        "descriptive_daily_transfers_only_no_direction"
    )
    holding_strata: Literal["source_unavailable"] = "source_unavailable"
    historical_pit_labels: Literal["source_unavailable"] = "source_unavailable"

    @field_validator("as_of", "checked_at", "published_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None


class OnchainVerification(ResearchModel):
    attempt_id: str
    parser_version: Literal["coinmetrics-exchange-transfers-v1"] = (
        "coinmetrics-exchange-transfers-v1"
    )
    matched: bool
    parsed_facts: int
    referenced_documents: int
    network_used: Literal[False] = False
