"""Weekly price-reference contacts, separate from the immutable v1 event shape."""

from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.research import ResearchHistory, ResearchModel, ResearchSeries
from app.schemas.research_divergence import DivergenceAnchor
from app.schemas.research_momentum import MomentumDecimal

WEEK = 604_800_000
MONDAY = 345_600_000


class WeeklyContactLevel(ResearchModel):
    kind: Literal["ema", "vegas_fast", "vegas_slow", "fib_retracement", "fib_extension"]
    label: str = Field(min_length=1, max_length=64)
    lower: MomentumDecimal = Field(gt=0)
    upper: MomentumDecimal = Field(gt=0)
    close_position: Literal["below", "inside", "above"]
    fib_anchors: tuple[DivergenceAnchor, ...] = Field(default=(), max_length=3)

    @model_validator(mode="after")
    def geometry(self):
        if self.lower > self.upper:
            raise ValueError("weekly_contact_bounds_invalid")
        if self.kind.startswith("fib_") != bool(self.fib_anchors):
            raise ValueError("weekly_contact_fib_source_missing")
        if len(self.fib_anchors) not in {0, 2, 3}:
            raise ValueError("weekly_contact_fib_count_invalid")
        return self


class WeeklyContactObservation(ResearchModel):
    event_id: str = Field(pattern=r"^research-divergence:[0-9a-f]{64}$")
    reference_timeframe: Literal["1w"] = "1w"
    knowledge_basis: Literal["archive_prefix_projection"] = "archive_prefix_projection"
    touch_open_ms: int = Field(ge=0, strict=True)
    touch_low: MomentumDecimal = Field(gt=0)
    touch_high: MomentumDecimal = Field(gt=0)
    touch_close: MomentumDecimal = Field(gt=0)
    status: Literal[
        "projected",
        "insufficient_history",
        "history_gapped",
        "source_lag",
        "unsupported_precision",
    ]
    first_week_open_ms: int | None = Field(default=None, ge=0, strict=True)
    basis_close_ms: int | None = Field(default=None, ge=0, strict=True)
    closed_weeks: int = Field(default=0, ge=0, le=715, strict=True)
    prefix_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    missing_ema_periods: tuple[int, ...] = Field(default=(), max_length=8)
    fibonacci_status: str = Field(default="insufficient_structure", max_length=64)
    contacts: tuple[WeeklyContactLevel, ...] = Field(default=(), max_length=24)

    @model_validator(mode="after")
    def causal_geometry(self):
        if not self.touch_low <= self.touch_close <= self.touch_high:
            raise ValueError("weekly_touch_ohlc_invalid")
        if self.closed_weeks:
            if (
                self.first_week_open_ms is None
                or self.basis_close_ms is None
                or self.prefix_hash is None
                or (self.first_week_open_ms - MONDAY) % WEEK
                or (self.basis_close_ms - MONDAY) % WEEK
                or self.basis_close_ms > self.touch_open_ms
                or self.basis_close_ms - self.first_week_open_ms != self.closed_weeks * WEEK
            ):
                raise ValueError("weekly_contact_prefix_invalid")
        elif any(
            v is not None
            for v in (
                self.first_week_open_ms,
                self.basis_close_ms,
                self.prefix_hash,
            )
        ):
            raise ValueError("weekly_contact_empty_prefix_invalid")
        if self.status != "projected" and self.contacts:
            raise ValueError("weekly_contact_unavailable_levels")
        if self.status == "projected" and not self.closed_weeks:
            raise ValueError("weekly_contact_projected_without_weeks")
        for level in self.contacts:
            if self.touch_low > level.upper or self.touch_high < level.lower:
                raise ValueError("weekly_contact_does_not_intersect")
            expected = (
                "below"
                if self.touch_close < level.lower
                else "above"
                if self.touch_close > level.upper
                else "inside"
            )
            if level.close_position != expected:
                raise ValueError("weekly_contact_close_position_changed")
            for anchor in level.fib_anchors:
                if (
                    (anchor.open_ms - MONDAY) % WEEK
                    or anchor.confirmed_at_ms != anchor.open_ms + 3 * WEEK
                    or anchor.confirmed_at_ms > self.basis_close_ms
                    or anchor.open_ms != self.first_week_open_ms + anchor.index * WEEK
                ):
                    raise ValueError("weekly_contact_future_or_unbound_fib")
        return self


class ResearchWeeklyContacts(ResearchModel):
    formula_version: Literal["research-weekly-contacts-v1", "research-weekly-contacts-v2"] = (
        "research-weekly-contacts-v1"
    )
    as_of: datetime
    snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    series: ResearchSeries
    first_open_ms: int = Field(ge=0, strict=True)
    event_time_ms: int = Field(ge=0, strict=True)
    status: Literal["projected", "not_requested", "not_known", "unreadable", "source_after_price"]
    source_snapshot_id: str | None = Field(default=None, pattern=r"^research-price:[0-9a-f]{64}$")
    source_input_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    source_history_document: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    source_series: ResearchSeries | None = None
    source_available_at: datetime | None = None
    source_published_at: datetime | None = None
    observations: tuple[WeeklyContactObservation, ...] = Field(default=(), max_length=24)

    @field_validator("as_of", "source_available_at", "source_published_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None

    @model_validator(mode="after")
    def source_identity(self):
        references = (
            self.source_input_hash,
            self.source_history_document,
            self.source_series,
            self.source_available_at,
            self.source_published_at,
        )
        if any(v is not None for v in references) != (self.source_snapshot_id is not None):
            raise ValueError("weekly_contact_source_incomplete")
        if self.source_snapshot_id is not None:
            if any(v is None for v in references):
                raise ValueError("weekly_contact_source_incomplete")
            if (
                self.source_series != self.series.model_copy(update={"timeframe": "1d"})
                or not self.source_available_at <= self.source_published_at <= self.as_of
            ):
                raise ValueError("weekly_contact_source_scope_or_clock")
        if self.status == "projected" and self.source_snapshot_id is None:
            raise ValueError("weekly_contact_projection_source_missing")
        if self.status != "projected" and self.observations:
            raise ValueError("weekly_contact_unavailable_observations")
        if len({o.event_id for o in self.observations}) != len(self.observations):
            raise ValueError("weekly_contact_duplicate_event")
        if any(
            not self.first_open_ms <= o.touch_open_ms < self.event_time_ms
            for o in self.observations
        ):
            raise ValueError("weekly_contact_touch_outside_price_window")
        return self
