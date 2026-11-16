"""Typed existing FOMC facts; release time never substitutes for knowledge time."""

from datetime import date, datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.research import ExactResearchDecimal, ResearchHistory, ResearchModel


class RegisteredFomcRelease(ResearchModel):
    fact_id: str = Field(pattern=r"^fomc-release:[0-9a-f]{64}$")
    local_date: date
    published_at: datetime
    available_at: datetime
    recorded_at: datetime
    source_url: str = Field(max_length=300)
    document_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    previous_source_url: str = Field(max_length=300)
    previous_document_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_excerpt: str = Field(min_length=1, max_length=1000)
    action: Literal["maintain", "raise", "lower"]
    lower: ExactResearchDecimal
    upper: ExactResearchDecimal
    previous_lower: ExactResearchDecimal
    previous_upper: ExactResearchDecimal
    change_basis_points: ExactResearchDecimal
    unit: Literal["percentage_points"]

    @field_validator("published_at", "available_at", "recorded_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def boundaries(self):
        from decimal import localcontext
        from zoneinfo import ZoneInfo

        if not self.published_at <= self.available_at <= self.recorded_at:
            raise ValueError("fomc_knowledge_clock_invalid")
        if self.local_date != self.published_at.astimezone(ZoneInfo("America/New_York")).date():
            raise ValueError("fomc_local_day_invalid")
        if not (
            0 <= self.lower < self.upper <= 100
            and 0 <= self.previous_lower < self.previous_upper <= 100
        ):
            raise ValueError("fomc_range_invalid")
        with localcontext() as ctx:
            ctx.prec = 64
            lo = (self.lower - self.previous_lower) * 100
            hi = (self.upper - self.previous_upper) * 100
        if lo != hi or hi != self.change_basis_points:
            raise ValueError("fomc_change_invalid")
        valid = {"maintain": hi == 0, "raise": hi > 0, "lower": hi < 0}
        if not valid[self.action]:
            raise ValueError("fomc_action_invalid")
        return self


class FomcHistoryIssue(ResearchModel):
    fact_id: str
    code: Literal["registered_fomc_invalid_or_missing_document"]


class FomcHistoryResponse(ResearchModel):
    schema_version: Literal["research-fomc-history-v1"] = "research-fomc-history-v1"
    verification_version: Literal["registered-fomc-document-v1"] = "registered-fomc-document-v1"
    as_of: datetime
    status: Literal["ready", "missing", "partial", "invalid"]
    truncated: bool
    records: tuple[RegisteredFomcRelease, ...] = Field(max_length=64)
    issues: tuple[FomcHistoryIssue, ...] = Field(max_length=64)

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def known(self):
        if any(row.recorded_at > self.as_of for row in self.records):
            raise ValueError("fomc_future_knowledge")
        if len({row.fact_id for row in self.records}) != len(self.records):
            raise ValueError("fomc_duplicate_fact")
        expected = (
            "partial"
            if self.records and self.issues
            else "invalid"
            if self.issues
            else "ready"
            if self.records
            else "missing"
        )
        if self.status != expected:
            raise ValueError("fomc_history_status_invalid")
        return self


class RegisteredFomcImport(ResearchModel):
    packet_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    fact_ids: tuple[str, ...] = Field(min_length=1, max_length=64)
    calendar_event_ids: tuple[str, ...] = Field(min_length=1, max_length=64)
    recorded_at: datetime

    @field_validator("recorded_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def identities(self):
        import re

        if len(set(self.fact_ids)) != len(self.fact_ids) or any(
            not re.fullmatch(r"fomc-release:[0-9a-f]{64}", identity) for identity in self.fact_ids
        ):
            raise ValueError("fomc_import_fact_ids_invalid")
        if len(set(self.calendar_event_ids)) != len(self.calendar_event_ids):
            raise ValueError("fomc_import_calendar_ids_invalid")
        return self


class RegisteredFomcSourceDocument(ResearchModel):
    action: Literal["maintain", "raise", "lower"]
    html: str = Field(min_length=1, max_length=1000000)
    lower: ExactResearchDecimal
    upper: ExactResearchDecimal
    published_at: datetime
    received_at: datetime
    source_url: str = Field(max_length=300)

    @field_validator("published_at", "received_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def coherent(self):
        if not 0 <= self.lower < self.upper <= 100 or self.received_at < self.published_at:
            raise ValueError("fomc_packet_source_range_or_clock_invalid")
        return self


class RegisteredFomcPacket(ResearchModel):
    schema_version: Literal["fomc-history-input-v1"] = "fomc-history-input-v1"
    documents: tuple[RegisteredFomcSourceDocument, ...] = Field(min_length=1, max_length=65)
    migration_source_document_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    provenance: str = Field(min_length=1, max_length=2048)
