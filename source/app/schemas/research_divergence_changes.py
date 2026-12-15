"""Known-time comparison contracts; input corrections are not price events."""

from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.research import ResearchHistory, ResearchModel, ResearchSeries
from app.schemas.research_divergence import ResearchDivergenceFrame
from app.schemas.research_momentum import MomentumDecimal, _epoch_ms
from app.schemas.research_weekly_contacts import ResearchWeeklyContacts


class DivergencePriceSample(ResearchModel):
    open_ms: int = Field(ge=0, strict=True)
    ohlcv_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class DivergenceComparisonFrame(ResearchModel):
    formula_version: Literal["research-divergence-comparison-frame-v1"] = (
        "research-divergence-comparison-frame-v1"
    )
    as_of: datetime
    price_formula_version: Literal["crypto-price-v2", "crypto-price-v3"] = "crypto-price-v2"
    frame: ResearchDivergenceFrame
    last_close: MomentumDecimal = Field(gt=0)
    samples: tuple[DivergencePriceSample, ...] = Field(min_length=1, max_length=5000)
    weekly: ResearchWeeklyContacts | None = None

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def identity(self):
        f = self.frame
        stamps = [s.open_ms for s in self.samples]
        if (
            max(f.source_published_at, f.source_available_at) > self.as_of
            or stamps != sorted(set(stamps))
            or len(stamps) != f.closed_bars
            or stamps[0] != f.first_open_ms
            or stamps[-1] + f.series.duration_ms != f.event_time_ms
        ):
            raise ValueError("divergence_comparison_frame_identity_invalid")
        if self.weekly and (
            self.weekly.as_of != self.as_of
            or self.weekly.snapshot_id != f.snapshot_id
            or self.weekly.input_hash != f.input_hash
            or self.weekly.series != f.series
        ):
            raise ValueError("divergence_comparison_weekly_scope_invalid")
        return self


class DivergenceEventChange(ResearchModel):
    event_id: str = Field(pattern=r"^research-divergence:[0-9a-f]{64}$")
    role: Literal["support", "resistance"]
    first_open_ms: int = Field(ge=0, strict=True)
    second_open_ms: int = Field(ge=0, strict=True)
    validation: MomentumDecimal = Field(gt=0)
    invalidation: MomentumDecimal = Field(gt=0)
    formed_close_ms: int | None = Field(default=None, ge=0, strict=True)
    kind: Literal[
        "new_pair",
        "not_retained",
        "anchor_confirmed",
        "price_confirmed",
        "invalidated",
        "expired",
        "returned_inside",
        "reclaimed_neckline",
        "continued",
        "observation_updated",
        "geometry_changed",
    ]
    summary: str = Field(min_length=1, max_length=500)
    previous_stage: str | None = Field(default=None, max_length=32)
    current_stage: str | None = Field(default=None, max_length=32)
    event_close_ms: int | None = Field(default=None, ge=0, strict=True)
    previous_position: Literal["outside", "boundary", "inside"] | None = None
    current_position: Literal["outside", "boundary", "inside"] | None = None
    market_event: bool = Field(default=False, strict=True)
    price_basis: Literal["none", "previous_frozen_pair"] = "none"
    current_projection_contains_pair: bool = Field(default=True, strict=True)
    geometry_revised: bool = Field(default=False, strict=True)
    detector_current_stage: str | None = Field(default=None, max_length=32)
    weekly_change: Literal[
        "not_compared", "unchanged", "revised", "basis_changed", "coverage_changed"
    ] = "not_compared"

    @model_validator(mode="after")
    def observed_price_clock(self):
        if self.first_open_ms >= self.second_open_ms:
            raise ValueError("divergence_change_pair_order_invalid")
        if self.market_event and (
            self.kind
            not in {"price_confirmed", "invalidated", "returned_inside", "reclaimed_neckline"}
            or self.event_close_ms is None
            or self.price_basis != "previous_frozen_pair"
        ):
            raise ValueError("divergence_change_unproven_market_event")
        return self


class ResearchDivergenceChange(ResearchModel):
    formula_version: Literal["research-divergence-change-v1"] = "research-divergence-change-v1"
    kind: Literal[
        "not_compared",
        "scope_changed",
        "method_changed",
        "input_revised",
        "basis_changed",
        "same_close",
        "nonadjacent",
        "late_knowledge",
        "coverage_changed",
        "compared",
    ]
    summary: str = Field(min_length=1, max_length=3000)
    series: ResearchSeries
    current_snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    current_close_ms: int = Field(ge=0, strict=True)
    previous_snapshot_id: str | None = Field(default=None, pattern=r"^research-price:[0-9a-f]{64}$")
    previous_close_ms: int | None = Field(default=None, ge=0, strict=True)
    previous_as_of: datetime | None = None
    comparison_basis: Literal["not_comparable", "published_known_before_current_close"] = (
        "not_comparable"
    )
    overlap_bars: int = Field(default=0, ge=0, le=5000, strict=True)
    revised_bars: int = Field(default=0, ge=0, le=5000, strict=True)
    basis_changed: bool = Field(default=False, strict=True)
    momentum_comparison: Literal["not_comparable", "same_basis", "basis_changed"] = "not_comparable"
    changes: tuple[DivergenceEventChange, ...] = Field(default=(), max_length=48)

    @field_validator("previous_as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None

    @model_validator(mode="after")
    def comparison_proof(self):
        if self.kind == "compared":
            if (
                self.comparison_basis != "published_known_before_current_close"
                or self.previous_as_of is None
                or _epoch_ms(self.previous_as_of) >= self.current_close_ms
                or self.previous_snapshot_id is None
                or self.previous_close_ms is None
                or self.current_close_ms - self.previous_close_ms != self.series.duration_ms
                or self.revised_bars
                or self.momentum_comparison
                != ("basis_changed" if self.basis_changed else "same_basis")
            ):
                raise ValueError("divergence_change_comparison_proof_invalid")
        elif self.changes or self.comparison_basis != "not_comparable":
            raise ValueError("divergence_change_uncomparable_market_claim")
        if any(c.market_event and c.event_close_ms != self.current_close_ms for c in self.changes):
            raise ValueError("divergence_change_market_clock_not_current")
        return self
