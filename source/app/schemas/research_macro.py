"""A vendor forecast observation is distinct from an actual release fact."""

from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.research import (
    EvidenceFact,
    EvidenceRecord,
    ExactResearchDecimal,
    ResearchHistory,
    ResearchModel,
)

FORECAST_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
METRICS = {
    "CPI m/m": ("us_cpi_mom", "percentage_points"),
    "CPI y/y": ("us_cpi_yoy", "percentage_points"),
    "Core CPI m/m": ("us_core_cpi_mom", "percentage_points"),
    "Core CPI y/y": ("us_core_cpi_yoy", "percentage_points"),
    "PPI m/m": ("us_ppi_mom", "percentage_points"),
    "PPI y/y": ("us_ppi_yoy", "percentage_points"),
    "Core PPI m/m": ("us_core_ppi_mom", "percentage_points"),
    "Core PPI y/y": ("us_core_ppi_yoy", "percentage_points"),
    "Non-Farm Employment Change": ("us_nfp_change", "persons"),
    "Federal Funds Rate": ("us_fed_funds_vendor_rate", "percentage_points"),
}


class VendorForecast(ResearchModel):
    schema_version: Literal["vendor-forecast-observation-v1"] = "vendor-forecast-observation-v1"
    source: Literal["forex_factory"] = "forex_factory"
    source_url: Literal["https://nfs.faireconomy.media/ff_calendar_thisweek.json"] = FORECAST_URL
    metric: str
    title: str
    scheduled_at: datetime
    available_at: datetime
    value: ExactResearchDecimal | None
    previous: ExactResearchDecimal | None
    unit: str
    input_document: str = Field(pattern=r"^[0-9a-f]{64}$")
    original_publication_time: Literal["unknown"] = "unknown"
    survey_method: Literal["not_exposed"] = "not_exposed"

    @field_validator("scheduled_at", "available_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def known_metric(self):
        if METRICS.get(self.title) != (self.metric, self.unit):
            raise ValueError("forecast_metric_or_unit_mismatch")
        return self


MacroSource = Literal["fed_policy", "ff_forecasts"]


class MacroForecastRecord(ResearchModel):
    forecast_id: str = Field(pattern=r"^research-forecast:[0-9a-f]{64}$")
    recorded_at: datetime
    forecast: VendorForecast

    @field_validator("recorded_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)


class MacroSourceDocument(ResearchModel):
    source_url: str
    received_at: datetime
    status_code: int = Field(ge=100, le=599)
    body_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("source_url")
    @classmethod
    def public_url(cls, value):
        return EvidenceFact.document_url(value)

    @field_validator("received_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)


class MacroSourceAttempt(ResearchModel):
    schema_version: Literal["research-macro-source-attempt-v1"] = "research-macro-source-attempt-v1"
    parser_version: Literal["macro-public-normalization-v1"] = "macro-public-normalization-v1"
    source: MacroSource
    checked_at: datetime
    status: Literal["ready", "source_unavailable"]
    error_code: str | None = None
    fact_ids: tuple[str, ...] = Field(default=(), max_length=1)
    forecast_ids: tuple[str, ...] = Field(default=(), max_length=40)
    archive_document_hashes: tuple[str, ...] = Field(default=(), max_length=40)
    documents: tuple[MacroSourceDocument, ...] = Field(default=(), max_length=6)
    record_count: int | None = Field(default=None, ge=0, le=40)
    reported_feed_rows: int | None = Field(default=None, ge=1, le=1000)

    @field_validator("checked_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def coherent(self):
        if any(doc.received_at > self.checked_at for doc in self.documents):
            raise ValueError("macro_attempt_clock_invalid")
        identities = self.fact_ids + self.forecast_ids
        if self.status == "ready" and (
            self.error_code is not None
            or self.record_count != len(identities)
            or len(identities) != len(self.archive_document_hashes)
            or len(set(identities)) != len(identities)
            or not self.documents
            or self.source == "fed_policy"
            and (len(self.fact_ids) != 1 or self.forecast_ids)
            or self.source == "ff_forecasts"
            and (self.fact_ids or self.reported_feed_rows is None)
        ):
            raise ValueError("macro_attempt_references_invalid")
        if self.status == "source_unavailable" and (identities or self.record_count is not None):
            raise ValueError("macro_failure_is_not_zero_activity")
        return self


class MacroSourceView(ResearchModel):
    source: MacroSource
    status: Literal["ready", "stale", "stale_revalidating", "building", "source_unavailable"]
    facts: tuple[EvidenceRecord, ...] = Field(default=(), max_length=1)
    forecasts: tuple[MacroForecastRecord, ...] = Field(default=(), max_length=40)
    reported_feed_rows: int | None = None
    checked_at: datetime | None = None
    published_at: datetime | None = None
    publication_attempt_id: str | None = None
    error_code: str | None = None
    refresh_job_id: str | None = None

    @field_validator("checked_at", "published_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None


class ResearchMacroView(ResearchModel):
    schema_version: Literal["research-macro-context-v1"] = "research-macro-context-v1"
    scope: Literal["GLOBAL"] = "GLOBAL"
    as_of: datetime
    sources: tuple[MacroSourceView, ...] = Field(min_length=2, max_length=2)
    decision_use: Literal["background_observations_no_surprise_or_direction"] = (
        "background_observations_no_surprise_or_direction"
    )
    cpi_ppi_release_status: Literal["source_unavailable"] = "source_unavailable"
    survey_consensus_status: Literal["source_unavailable"] = "source_unavailable"
    event_reaction_status: Literal["not_evaluated"] = "not_evaluated"

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def source_identity(self):
        if {source.source for source in self.sources} != {"fed_policy", "ff_forecasts"}:
            raise ValueError("macro_source_identity_invalid")
        return self


class MacroVerification(ResearchModel):
    attempt_id: str
    matched: bool
    parsed_policy_facts: int
    parsed_forecasts: int
    referenced_documents: int
    network_used: Literal[False] = False
