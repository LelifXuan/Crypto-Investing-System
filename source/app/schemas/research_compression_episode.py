"""Immutable observed boxes and explicitly retrospective price-path projections."""

import hashlib
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.research import ExactResearchDecimal, ResearchHistory, ResearchModel
from app.schemas.research_compression import ResearchCompressionFrame

EPISODE_PATTERN = r"^research-compression-episode:[0-9a-f]{64}$"
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
Side = Literal["upper", "lower"]
State = Literal["inside", "outside_candidate", "outside_confirmed"]


def epoch_ms(at):
    return (at - EPOCH) // timedelta(milliseconds=1)


def activation_open(at, duration):
    # Ceil MICROSECONDS, not floored epoch_ms: even 00:00:00.000001 must
    # exclude the bar already open at 00:00. No pre-record wick is observed.
    micros = (at - EPOCH) // timedelta(microseconds=1)
    step = duration * 1000
    return (micros + step - 1) // step * duration


class CompressionEpisodeTerms(ResearchModel):
    version: Literal["compression-box-observation-v1"] = "compression-box-observation-v1"
    formation_condition: Literal["range_width_full365d_midrank_le_0.2"] = (
        "range_width_full365d_midrank_le_0.2"
    )
    window_days: int = Field(default=14, ge=7, le=28, strict=True)
    expiry_bars: int = Field(default=12, ge=1, le=120, strict=True)
    confirmation_closes: int = Field(default=2, ge=1, le=3, strict=True)
    breakout_rule: Literal["strict_outside_close"] = "strict_outside_close"
    retest_rule: Literal["later_wick_touch_and_outside_close"] = (
        "later_wick_touch_and_outside_close"
    )

    @field_validator("window_days")
    @classmethod
    def window(cls, value):
        if value not in (7, 14, 28):
            raise ValueError("compression_episode_window_invalid")
        return value


class CompressionEpisodeWrite(ResearchModel):
    asset: Literal["BTC", "ETH", "HYPE", "OKB"]
    product: Literal["SPOT", "SWAP"]
    timeframe: Literal["4h", "1d"]
    snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    as_of: datetime
    terms: CompressionEpisodeTerms = Field(default_factory=CompressionEpisodeTerms)

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)


def episode_identity(tenant_id, request):
    # Semantic dedupe per tenant/root/terms. A retry cannot reset recorded_at,
    # activation or expiry merely by advancing the request's read cutoff.
    value = dict(tenant_id=tenant_id, request=request.model_dump(mode="json", exclude={"as_of"}))
    digest = hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()
    return "research-compression-episode:" + digest


class ResearchCompressionEpisode(ResearchModel):
    schema_version: Literal["research-compression-episode-v1"] = "research-compression-episode-v1"
    episode_id: str = Field(pattern=EPISODE_PATTERN)
    tenant_id: str = Field(min_length=1, max_length=120)
    actor_id: str = Field(min_length=1, max_length=120)
    recorded_at: datetime
    request: CompressionEpisodeWrite
    formation: ResearchCompressionFrame
    lower: ExactResearchDecimal = Field(gt=0)
    upper: ExactResearchDecimal = Field(gt=0)
    formation_age_ms: int = Field(ge=0, strict=True)
    activation_open_ms: int = Field(ge=0, strict=True)
    expiry_close_ms: int = Field(ge=0, strict=True)
    observation_basis: Literal["explicit_record_at_recorded_at"] = "explicit_record_at_recorded_at"
    decision_use: Literal["research_observation_no_trade_permission"] = (
        "research_observation_no_trade_permission"
    )

    @field_validator("recorded_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def frozen(self):
        f, r = self.formation, self.request
        if (
            (f.series.asset, f.series.product, f.series.timeframe, f.snapshot_id, f.as_of)
            != (r.asset, r.product, r.timeframe, r.snapshot_id, r.as_of)
            or f.window_days != r.terms.window_days
            or self.recorded_at < r.as_of
            or self.lower != f.low
            or self.upper != f.high
            or self.lower >= self.upper
            or self.episode_id != episode_identity(self.tenant_id, r)
            or self.activation_open_ms != activation_open(self.recorded_at, f.series.duration_ms)
            or self.expiry_close_ms
            != self.activation_open_ms + r.terms.expiry_bars * f.series.duration_ms
            or self.formation_age_ms != epoch_ms(self.recorded_at) - f.source_close_ms
        ):
            raise ValueError("compression_episode_frozen_identity_invalid")
        primary = next(v for v in f.features if v.name == "range_width")
        if primary.reference.status != "ready" or primary.reference.midrank > Decimal("0.2"):
            raise ValueError("compression_episode_formation_not_eligible")
        return self


class CompressionEpisodeReceipt(ResearchModel):
    episode: ResearchCompressionEpisode
    created: bool = Field(strict=True)


class CompressionEpisodePage(ResearchModel):
    episodes: tuple[ResearchCompressionEpisode, ...] = Field(max_length=20)
    as_of: datetime
    next_cursor: str | None = Field(default=None, max_length=220)

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def known(self):
        if any(e.recorded_at > self.as_of for e in self.episodes):
            raise ValueError("compression_episode_page_clock_invalid")
        return self


class CompressionPriceObservation(ResearchModel):
    open_ms: int = Field(ge=0, strict=True)
    high: ExactResearchDecimal = Field(gt=0)
    low: ExactResearchDecimal = Field(gt=0)
    close: ExactResearchDecimal = Field(gt=0)
    markers: tuple[
        Literal[
            "upper_test",
            "lower_test",
            "closed_breakout",
            "outside_confirmed",
            "returned_to_box",
            "opposite_close",
            "retest_held",
            "window_expired",
        ],
        ...,
    ] = Field(max_length=6)
    previous_side: Side | None = None
    side: Side | None = None
    state: State
    attempt: int = Field(ge=0, le=120, strict=True)
    outside_closes: int = Field(ge=0, le=120, strict=True)

    @model_validator(mode="after")
    def consistent(self):
        if not self.low <= self.close <= self.high or len(set(self.markers)) != len(self.markers):
            raise ValueError("compression_observation_price_invalid")
        if (self.side is not None) != (self.state != "inside"):
            raise ValueError("compression_observation_state_invalid")
        if (self.outside_closes > 0) != (self.side is not None) or self.side and not self.attempt:
            raise ValueError("compression_observation_attempt_invalid")
        return self


class CompressionEpisodeEvolution(ResearchModel):
    schema_version: Literal["research-compression-episode-evolution-v1"] = (
        "research-compression-episode-evolution-v1"
    )
    episode: ResearchCompressionEpisode
    as_of: datetime
    current_snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    current_input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    current_history_document: str = Field(pattern=r"^[0-9a-f]{64}$")
    current_source_close_ms: int = Field(ge=0, strict=True)
    current_source_available_at: datetime
    current_source_published_at: datetime
    knowledge_basis: Literal["observed_box_with_archive_price_replay"] = (
        "observed_box_with_archive_price_replay"
    )
    intrabar_order: Literal["unknown_no_trade_execution_inference"] = (
        "unknown_no_trade_execution_inference"
    )
    status: Literal[
        "ready", "awaiting_prices", "partial_coverage", "coverage_missing", "input_revised"
    ]
    time_status: Literal["active", "expired"]
    required_through_close_ms: int = Field(ge=0, strict=True)
    observed_through_close_ms: int | None = Field(default=None, ge=0, strict=True)
    observed_state: State | None = None
    overlap_bars: int = Field(ge=0, le=5000, strict=True)
    revised_bars: int = Field(ge=0, le=5000, strict=True)
    basis_changed: bool = Field(strict=True)
    observations: tuple[CompressionPriceObservation, ...] = Field(default=(), max_length=120)
    errors: tuple[str, ...] = Field(default=(), max_length=5)
    decision_use: Literal["descriptive_price_replay_no_direction_or_permission"] = (
        "descriptive_price_replay_no_direction_or_permission"
    )

    @field_validator("as_of", "current_source_available_at", "current_source_published_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def clocks(self):
        e, rows = self.episode, self.observations
        duration = e.formation.series.duration_ms
        required = min(epoch_ms(self.as_of) // duration * duration, e.expiry_close_ms)
        if (
            max(self.current_source_available_at, self.current_source_published_at, e.recorded_at)
            > self.as_of
            or self.required_through_close_ms != required
            or self.current_source_close_ms > epoch_ms(self.as_of)
            or self.time_status
            != ("expired" if epoch_ms(self.as_of) >= e.expiry_close_ms else "active")
            or self.revised_bars > self.overlap_bars
        ):
            raise ValueError("compression_evolution_clock_invalid")
        if self.status in {"coverage_missing", "input_revised", "awaiting_prices"} and rows:
            raise ValueError("compression_evolution_unproven_observations")
        if (self.status == "input_revised") != bool(self.revised_bars):
            raise ValueError("compression_evolution_revision_invalid")
        if len(rows) > e.request.terms.expiry_bars or any(
            r.open_ms != e.activation_open_ms + i * duration for i, r in enumerate(rows)
        ):
            raise ValueError("compression_evolution_path_gap")
        through = rows[-1].open_ms + duration if rows else None
        if (
            self.observed_through_close_ms != through
            or self.observed_state != (rows[-1].state if rows else None)
            or through is not None
            and through > min(required, self.current_source_close_ms)
        ):
            raise ValueError("compression_evolution_extent_invalid")
        if self.status == "ready" and (through is None or through != required):
            raise ValueError("compression_evolution_ready_coverage_invalid")
        if self.status == "partial_coverage" and (through is None or through >= required):
            raise ValueError("compression_evolution_partial_coverage_invalid")
        if bool(self.errors) != (
            self.status in {"partial_coverage", "coverage_missing", "input_revised"}
        ):
            raise ValueError("compression_evolution_error_status_invalid")
        if self.status == "awaiting_prices" and required > e.activation_open_ms:
            raise ValueError("compression_evolution_wait_invalid")
        for r in rows:
            position = "upper" if r.close > e.upper else "lower" if r.close < e.lower else None
            expected = (
                "outside_confirmed"
                if r.outside_closes >= e.request.terms.confirmation_closes
                else "outside_candidate"
            )
            if r.side != position or r.side is not None and r.state != expected:
                raise ValueError("compression_evolution_side_state_invalid")
            if (
                r.state == "outside_confirmed"
                and r.outside_closes < e.request.terms.confirmation_closes
            ):
                raise ValueError("compression_evolution_confirmation_invalid")
            if ("window_expired" in r.markers) != (r.open_ms + duration == e.expiry_close_ms):
                raise ValueError("compression_evolution_expiry_invalid")
        return self
