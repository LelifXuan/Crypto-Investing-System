"""Compact published references; availability is not archive verification or a trade view."""

from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.research import ResearchHistory, ResearchModel, ResearchSeries


class DiagnosticInputChoice(ResearchModel):
    series: ResearchSeries
    status: Literal["published", "unavailable"]
    snapshot_id: str | None = Field(default=None, pattern=r"^research-price:[0-9a-f]{64}$")
    published_at: datetime | None = None
    source_known_at: datetime | None = None
    first_open_ms: int | None = Field(default=None, ge=0, strict=True)
    last_close_ms: int | None = Field(default=None, ge=0, strict=True)
    closed_bars: int | None = Field(default=None, ge=1, le=5000, strict=True)
    reason: str | None = None

    @field_validator("published_at", "source_known_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None

    @model_validator(mode="after")
    def coherent(self):
        fields = (
            self.snapshot_id,
            self.published_at,
            self.source_known_at,
            self.first_open_ms,
            self.last_close_ms,
            self.closed_bars,
        )
        if self.status == "published":
            if any(v is None for v in fields) or self.reason is not None:
                raise ValueError("diagnostic_published_input_reference_incomplete")
            if (
                self.source_known_at < self.published_at
                or self.first_open_ms % self.series.duration_ms
                or self.last_close_ms
                != self.first_open_ms + self.closed_bars * self.series.duration_ms
                or self.last_close_ms > int(self.source_known_at.timestamp() * 1000)
            ):
                raise ValueError("diagnostic_input_reference_clock_or_interval_invalid")
        elif any(v is not None for v in fields) or not self.reason:
            raise ValueError("diagnostic_missing_input_cannot_fake_publication")
        return self


class DiagnosticInputIndex(ResearchModel):
    version: Literal["historical-diagnostic-input-index-v1"] = (
        "historical-diagnostic-input-index-v1"
    )
    as_of: datetime
    items: tuple[DiagnosticInputChoice, ...] = Field(min_length=16, max_length=16)
    verification: Literal["references_only_archives_checked_on_registration"] = (
        "references_only_archives_checked_on_registration"
    )

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def all_scopes(self):
        if len({v.series.key for v in self.items}) != 16 or any(
            v.source_known_at and v.source_known_at > self.as_of for v in self.items
        ):
            raise ValueError("diagnostic_input_index_scope_or_cutoff_invalid")
        return self
