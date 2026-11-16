"""Immutable-price classic geometry; fitted boundaries are estimates, not fills."""

from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.research import (
    ExactResearchDecimal,
    ResearchHistory,
    ResearchModel,
    ResearchSeries,
)


class ClassicPoint(ResearchModel):
    open_ms: int = Field(ge=0, strict=True)
    price: ExactResearchDecimal = Field(gt=0)


class ClassicBoundary(ResearchModel):
    role: Literal["upper", "lower"]
    points: tuple[ClassicPoint, ClassicPoint]


class ResearchClassicModel(ResearchModel):
    pattern: str = Field(min_length=1, max_length=64)
    label: str = Field(min_length=1, max_length=64)
    phase: Literal["forming", "breakout_confirmed", "breakdown_confirmed", "near_breakout"]
    direction: Literal["up", "down", "horizontal", "converging"]
    lines: tuple[ClassicBoundary, ClassicBoundary]
    polygon: tuple[ClassicPoint, ClassicPoint, ClassicPoint, ClassicPoint]
    boundary_close_ms: int = Field(ge=0, strict=True)
    position: Literal["above", "at_upper", "inside", "at_lower", "below"]
    boundary_close: ExactResearchDecimal = Field(gt=0)
    current: bool

    @model_validator(mode="after")
    def geometry(self):
        upper, lower = self.lines
        a, b = upper.points
        d, c = lower.points
        if (
            (upper.role, lower.role) != ("upper", "lower")
            or (a.open_ms, b.open_ms) != (d.open_ms, c.open_ms)
            or a.open_ms >= b.open_ms
            or a.price <= d.price
            or b.price <= c.price
            or self.polygon != (a, b, c, d)
        ):
            raise ValueError("research_classic_boundary_geometry_invalid")
        expected = (
            "above"
            if self.boundary_close > b.price
            else "at_upper"
            if self.boundary_close == b.price
            else "below"
            if self.boundary_close < c.price
            else "at_lower"
            if self.boundary_close == c.price
            else "inside"
        )
        if self.position != expected:
            raise ValueError("research_classic_boundary_position_invalid")
        if (
            self.phase == "breakout_confirmed"
            and self.position != "above"
            or self.phase == "breakdown_confirmed"
            and self.position != "below"
        ):
            raise ValueError("research_classic_phase_geometry_conflict")
        return self


class ResearchClassicFrame(ResearchModel):
    formula_version: Literal["closed-classic-180-v1"] = "closed-classic-180-v1"
    detector_version: Literal["structure-v11-parallel-span"] = "structure-v11-parallel-span"
    geometry_version: Literal["classic-pattern-region-v2"] = "classic-pattern-region-v2"
    snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    series: ResearchSeries
    source_available_at: datetime
    source_published_at: datetime
    event_time_ms: int = Field(ge=0, strict=True)
    window_first_open_ms: int = Field(ge=0, strict=True)
    window_bars: int = Field(ge=1, le=180, strict=True)
    window_input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    status: Literal[
        "ready",
        "no_qualified_pattern",
        "insufficient_history",
        "history_gapped",
        "unsupported_profile",
        "unsupported_precision",
        "unsupported_geometry",
        "inactive_model",
    ]
    primary: ResearchClassicModel | None = None
    interpretation: Literal["approximate_geometry_not_an_independent_direction_vote"] = (
        "approximate_geometry_not_an_independent_direction_vote"
    )

    @field_validator("source_available_at", "source_published_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def identity(self):
        duration = self.series.duration_ms
        if (
            self.event_time_ms > int(self.source_available_at.timestamp() * 1000)
            or self.source_published_at < self.source_available_at
            or (self.primary is not None) != (self.status == "ready")
        ):
            raise ValueError("research_classic_source_identity_invalid")
        if self.primary:
            model = self.primary
            opens = [p.open_ms for line in model.lines for p in line.points]
            if (
                self.window_first_open_ms % duration
                or self.window_first_open_ms + self.window_bars * duration != self.event_time_ms
                or min(opens) < self.window_first_open_ms
                or any(t % duration for t in opens)
                or max(opens) + duration != model.boundary_close_ms
                or model.boundary_close_ms > self.event_time_ms
                or model.current != (model.boundary_close_ms == self.event_time_ms)
            ):
                raise ValueError("research_classic_observed_window_invalid")
        return self


class ResearchClassicInputs(ResearchModel):
    schema_version: Literal["research-classic-inputs-v1"] = "research-classic-inputs-v1"
    as_of: datetime
    four_hour: ResearchClassicFrame
    daily_snapshot_id: str | None = Field(default=None, pattern=r"^research-price:[0-9a-f]{64}$")
    daily_status: Literal[
        "not_requested", "not_known", "unreadable", "after_four_hour_close", "projected"
    ]
    daily: ResearchClassicFrame | None = None

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def known_inputs(self):
        if (
            self.four_hour.series.timeframe != "4h"
            or (self.daily is not None) != (self.daily_status == "projected")
            or (self.daily_snapshot_id is None) != (self.daily_status == "not_requested")
        ):
            raise ValueError("research_classic_input_status_invalid")
        for frame in (self.four_hour, self.daily):
            if frame and (
                max(frame.source_available_at, frame.source_published_at) > self.as_of
                or frame.event_time_ms > int(self.as_of.timestamp() * 1000)
            ):
                raise ValueError("research_classic_input_not_known")
        if self.daily and (
            self.daily.snapshot_id != self.daily_snapshot_id
            or self.daily.series.timeframe != "1d"
            or self.daily.series.asset != self.four_hour.series.asset
            or self.daily.series.product != self.four_hour.series.product
            or self.daily.event_time_ms > self.four_hour.event_time_ms
        ):
            raise ValueError("research_classic_daily_scope_invalid")
        return self


class ClassicClassifiedPeriod(ResearchModel):
    state: Literal[
        "unknown", "no_model", "ended", "above", "at_upper", "inside", "at_lower", "below"
    ]
    direction: Literal["unknown", "up", "down", "horizontal", "converging"]
    phase: Literal[
        "unknown", "forming", "breakout_confirmed", "breakdown_confirmed", "near_breakout"
    ]
    label: str = Field(max_length=64)
    lower: ExactResearchDecimal | None = Field(gt=0)
    upper: ExactResearchDecimal | None = Field(gt=0)
    boundaryCloseMs: int = Field(ge=0, strict=True)
    text: str = Field(max_length=1500)

    @model_validator(mode="after")
    def classified(self):
        if self.state in {"unknown", "no_model"}:
            if self.lower is not None or self.upper is not None or self.boundaryCloseMs != 0:
                raise ValueError("research_classic_unknown_output_invalid")
        elif (
            self.lower is None
            or self.upper is None
            or self.lower >= self.upper
            or not self.boundaryCloseMs
            or self.phase == "unknown"
        ):
            raise ValueError("research_classic_classified_bounds_invalid")
        return self


class ResearchClassicClassification(ResearchModel):
    version: Literal["research-classic-classification-v1"]
    state: Literal["observed", "unknown"]
    fourHour: ClassicClassifiedPeriod
    daily: ClassicClassifiedPeriod
    summary: str = Field(max_length=3000)
