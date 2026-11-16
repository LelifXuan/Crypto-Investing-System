"""Known official schedules, independent of releases and survey expectations."""

from datetime import date, datetime
from typing import Literal

from pydantic import Field, field_validator

from app.schemas.research import ResearchHistory, ResearchModel


class ResearchCalendarEvent(ResearchModel):
    identity: str
    event_key: Literal["us_cpi", "us_ppi", "us_nfp", "fomc"]
    title: str
    source_url: str
    available_at: datetime
    local_date: date
    timezone: Literal["America/New_York"]
    time_precision: Literal["minute", "date"]
    scheduled_at: datetime | None
    local_day_start: datetime
    local_day_end: datetime
    status: Literal["scheduled", "awaiting_release"]
    reference_month: str | None = None
    release_status: Literal["source_unavailable"] = "source_unavailable"
    consensus_status: Literal["source_unavailable"] = "source_unavailable"
    surprise_status: Literal["source_unavailable"] = "source_unavailable"

    @field_validator("available_at", "local_day_start", "local_day_end", "scheduled_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None


class ResearchCalendarCoverage(ResearchModel):
    event_key: Literal["us_cpi", "us_ppi", "us_nfp", "fomc"]
    source_url: str
    available_at: datetime
    first_local_date: date
    last_local_date: date
    scheduled_count: int = Field(ge=1, le=200)

    @field_validator("available_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)


class ResearchCalendarView(ResearchModel):
    schema_version: Literal["research-macro-calendar-v1"] = "research-macro-calendar-v1"
    scope: Literal["GLOBAL"] = "GLOBAL"
    calendar_id: str = Field(pattern=r"^research-calendar:[0-9a-f]{64}$")
    source_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    # Exact packaged source is captured inline with a reading. Later edits to
    # the schedule file cannot erase the source that an old reading used.
    source_text: str = Field(max_length=50000)
    as_of: datetime
    status: Literal["schedule_only", "not_known"]
    events: tuple[ResearchCalendarEvent, ...] = Field(max_length=12)
    coverage: tuple[ResearchCalendarCoverage, ...] = Field(max_length=4)
    truncated: bool = False
    decision_use: Literal["event_context_only"] = "event_context_only"

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)
