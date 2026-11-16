"""Typed, publication-bound divergence observations; no probability or order fields."""

from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.research import ResearchHistory, ResearchModel, ResearchSeries
from app.schemas.research_momentum import MomentumDecimal, _epoch_ms

DivergenceKind = Literal[
    "regular_bullish", "regular_bearish", "hidden_bullish", "hidden_bearish", "none"
]


def divergence_kind(role, first_price, second_price, first_indicator, second_indicator):
    """Strict inequalities describe geometry, not calibrated materiality or odds."""
    if first_indicator is None or second_indicator is None:
        return "none"
    if role == "support":
        if second_price < first_price and second_indicator > first_indicator:
            return "regular_bullish"
        if second_price > first_price and second_indicator < first_indicator:
            return "hidden_bullish"
    else:
        if second_price > first_price and second_indicator < first_indicator:
            return "regular_bearish"
        if second_price < first_price and second_indicator > first_indicator:
            return "hidden_bearish"
    return "none"


class DivergenceAnchor(ResearchModel):
    role: Literal["support", "resistance"]
    index: int = Field(ge=0, strict=True)
    open_ms: int = Field(ge=0, strict=True)
    price: MomentumDecimal = Field(gt=0)
    confirmed_at_ms: int | None = Field(default=None, ge=0, strict=True)


class DivergenceMetric(ResearchModel):
    name: Literal["macd_dif", "macd_histogram", "rsi14"]
    status: Literal["observed", "insufficient_history", "flat_undefined"]
    first: MomentumDecimal | None = None
    second: MomentumDecimal | None = None
    kind: DivergenceKind = "none"

    @model_validator(mode="after")
    def values(self):
        if self.status == "observed":
            if self.first is None or self.second is None:
                raise ValueError("divergence_metric_missing_value")
        elif self.kind != "none":
            raise ValueError("divergence_unavailable_metric_direction")
        if self.name == "rsi14" and any(
            value is not None and not 0 <= value <= 100 for value in (self.first, self.second)
        ):
            raise ValueError("divergence_rsi_range")
        return self


class DivergenceHistogramWave(ResearchModel):
    side: Literal["positive", "negative"]
    first_open_ms: int = Field(ge=0, strict=True)
    last_close_ms: int = Field(ge=0, strict=True)
    bars: int = Field(ge=1, le=5000, strict=True)
    peak_abs: MomentumDecimal = Field(gt=0)
    peak_open_ms: int | None = Field(default=None, ge=0, strict=True)
    area_abs: MomentumDecimal = Field(gt=0)
    mean_abs: MomentumDecimal = Field(gt=0)
    complete_at_ms: int | None = Field(default=None, ge=0, strict=True)
    left_censored: bool = False

    @model_validator(mode="after")
    def chronology(self):
        if self.last_close_ms <= self.first_open_ms or (
            self.complete_at_ms is not None and self.complete_at_ms <= self.last_close_ms
        ):
            raise ValueError("divergence_wave_clock_invalid")
        if (
            self.peak_open_ms is not None
            and not self.first_open_ms <= self.peak_open_ms < self.last_close_ms
        ):
            raise ValueError("divergence_wave_peak_clock_invalid")
        return self


class DivergenceHistogramContext(ResearchModel):
    evaluated_close_ms: int = Field(ge=0, strict=True)
    previous: MomentumDecimal | None = None
    latest: MomentumDecimal | None = None
    motion: Literal["expanding", "contracting", "unchanged", "crossed_zero", "unavailable"]
    first_wave: DivergenceHistogramWave | None = None
    second_wave: DivergenceHistogramWave | None = None
    peak_relation: Literal[
        "contracting", "expanding", "equal", "same_wave", "opposite_sides", "unavailable"
    ]
    area_relation: Literal[
        "smaller", "larger", "equal", "partial_wave", "same_wave", "opposite_sides", "unavailable"
    ]
    peak_kind: DivergenceKind = "none"
    area_kind: DivergenceKind = "none"

    @model_validator(mode="after")
    def no_partial_area_claim(self):
        if self.area_relation in {"smaller", "larger", "equal"} and (
            self.first_wave is None
            or self.second_wave is None
            or self.first_wave.complete_at_ms is None
            or self.second_wave.complete_at_ms is None
            or self.first_wave.left_censored
            or self.second_wave.left_censored
        ):
            raise ValueError("divergence_partial_wave_area_comparison")
        if self.peak_kind != "none" and self.peak_relation not in {
            "contracting",
            "expanding",
            "equal",
        }:
            raise ValueError("divergence_unavailable_peak_direction")
        if self.area_kind != "none" and self.area_relation not in {"smaller", "larger", "equal"}:
            raise ValueError("divergence_unavailable_area_direction")
        for wave in (self.first_wave, self.second_wave):
            if wave and (
                wave.last_close_ms > self.evaluated_close_ms
                or wave.complete_at_ms is not None
                and wave.complete_at_ms > self.evaluated_close_ms
            ):
                raise ValueError("divergence_future_wave")
        return self


class DivergenceReferenceContact(ResearchModel):
    kind: Literal["ema", "vegas_fast", "vegas_slow", "fib_retracement", "fib_extension"]
    label: str = Field(min_length=1, max_length=64)
    source_snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    source_input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_series: ResearchSeries
    source_published_at: datetime
    basis_close_ms: int = Field(ge=0, strict=True)
    prefix_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    lower: MomentumDecimal = Field(gt=0)
    upper: MomentumDecimal = Field(gt=0)
    fib_anchors: tuple[DivergenceAnchor, ...] = ()

    @field_validator("source_published_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def bounds(self):
        if self.lower > self.upper:
            raise ValueError("divergence_contact_bounds")
        if self.kind.startswith("fib_") != bool(self.fib_anchors):
            raise ValueError("divergence_contact_fib_anchors")
        if len(self.fib_anchors) not in {0, 2, 3}:
            raise ValueError("divergence_contact_fib_count")
        return self


class ResearchDivergenceEvent(ResearchModel):
    event_id: str = Field(pattern=r"^research-divergence:[0-9a-f]{64}$")
    first: DivergenceAnchor
    second: DivergenceAnchor
    neckline: DivergenceAnchor
    metrics: tuple[DivergenceMetric, ...]
    histogram: DivergenceHistogramContext
    contacts: tuple[DivergenceReferenceContact, ...] = ()
    formed_close_ms: int | None = Field(default=None, ge=0, strict=True)
    pending_right_bars: int = Field(ge=0, le=2, strict=True)
    lifecycle: Literal["candidate", "watching", "price_confirmed", "invalidated", "expired"]
    confirmation_close_ms: int | None = Field(default=None, ge=0, strict=True)
    invalidation_close_ms: int | None = Field(default=None, ge=0, strict=True)
    expiry_close_ms: int | None = Field(default=None, ge=0, strict=True)

    @model_validator(mode="after")
    def geometry(self):
        a, b, neck = self.first, self.second, self.neckline
        if (
            a.role != b.role
            or a.role == neck.role
            or not a.index < neck.index < b.index
            or not a.open_ms < neck.open_ms < b.open_ms
            or a.confirmed_at_ms is None
            or neck.confirmed_at_ms is None
        ):
            raise ValueError("divergence_anchor_pair_invalid")
        if (
            len(self.metrics) != 3
            or tuple(m.name for m in self.metrics) != ("macd_dif", "macd_histogram", "rsi14")
            or not (
                any(m.kind != "none" for m in self.metrics)
                or self.histogram.peak_kind != "none"
                or self.histogram.area_kind != "none"
            )
        ):
            raise ValueError("divergence_metrics_invalid")
        for metric in self.metrics:
            if metric.kind != divergence_kind(
                a.role, a.price, b.price, metric.first, metric.second
            ):
                raise ValueError("divergence_metric_geometry_changed")
        waves = self.histogram.first_wave, self.histogram.second_wave
        expected_side = "negative" if a.role == "support" else "positive"
        for field, relation in (
            ("peak", self.histogram.peak_relation),
            ("area", self.histogram.area_relation),
        ):
            valid = all(w is not None and w.side == expected_side for w in waves) and relation in {
                "contracting",
                "expanding",
                "equal",
                "smaller",
                "larger",
            }
            sign = -1 if expected_side == "negative" else 1
            expected = divergence_kind(
                a.role,
                a.price,
                b.price,
                getattr(waves[0], f"{field}_abs").copy_sign(sign) if valid else None,
                getattr(waves[1], f"{field}_abs").copy_sign(sign) if valid else None,
            )
            if getattr(self.histogram, f"{field}_kind") != expected:
                raise ValueError("divergence_wave_geometry_changed")
        if self.lifecycle == "candidate":
            if (
                b.confirmed_at_ms is not None
                or self.formed_close_ms is not None
                or not self.pending_right_bars
                or any(
                    v is not None
                    for v in (
                        self.confirmation_close_ms,
                        self.invalidation_close_ms,
                        self.expiry_close_ms,
                    )
                )
            ):
                raise ValueError("divergence_candidate_promoted")
        elif (
            self.pending_right_bars
            or self.formed_close_ms != b.confirmed_at_ms
            or self.formed_close_ms is None
            or self.expiry_close_ms is None
        ):
            raise ValueError("divergence_confirmation_clock_invalid")
        if self.lifecycle == "price_confirmed" and self.confirmation_close_ms is None:
            raise ValueError("divergence_confirmation_missing")
        if (self.invalidation_close_ms is not None) != (self.lifecycle == "invalidated"):
            raise ValueError("divergence_invalidation_missing")
        return self


class ResearchDivergenceFrame(ResearchModel):
    formula_version: Literal["research-divergence-v1"] = "research-divergence-v1"
    indicator_formula: Literal["momentum-v1-first-close-64"] = "momentum-v1-first-close-64"
    sampling: Literal["same_price_anchor_bar"] = "same_price_anchor_bar"
    inequality_policy: Literal["strict_no_statistical_materiality_claim"] = (
        "strict_no_statistical_materiality_claim"
    )
    histogram_area_unit: Literal["price_times_bars"] = "price_times_bars"
    reference_timing: Literal["closed_before_contact_bar_open"] = "closed_before_contact_bar_open"
    snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    history_document: str = Field(pattern=r"^[0-9a-f]{64}$")
    series: ResearchSeries
    source_available_at: datetime
    source_published_at: datetime
    first_open_ms: int = Field(ge=0, strict=True)
    event_time_ms: int = Field(ge=0, strict=True)
    closed_bars: int = Field(ge=1, le=5000, strict=True)
    expiry_bars: int = Field(ge=1, le=120, strict=True)
    limit: int = Field(ge=1, le=64, strict=True)
    status: Literal["ready", "history_gapped", "unsupported_profile", "unsupported_precision"]
    checked_pairs: int = Field(default=0, ge=0, strict=True)
    ambiguous_anchor_count: int = Field(default=0, ge=0, strict=True)
    matched_events: int = Field(default=0, ge=0, strict=True)
    omitted_older_events: int = Field(default=0, ge=0, strict=True)
    daily_reference_status: Literal["not_requested", "projected", "unavailable"] = "not_requested"
    daily_reference_snapshot_id: str | None = Field(
        default=None, pattern=r"^research-price:[0-9a-f]{64}$"
    )
    events: tuple[ResearchDivergenceEvent, ...] = ()

    @field_validator("source_available_at", "source_published_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def frame_bounds(self):
        duration = self.series.duration_ms
        if (
            self.source_published_at < self.source_available_at
            or self.event_time_ms > _epoch_ms(self.source_available_at)
            or self.matched_events != self.omitted_older_events + len(self.events)
            or len(self.events) > self.limit
            or len({e.event_id for e in self.events}) != len(self.events)
            or self.matched_events > self.checked_pairs
            or (self.daily_reference_snapshot_id is None)
            != (self.daily_reference_status == "not_requested")
        ):
            raise ValueError("divergence_frame_identity_invalid")
        if self.status != "ready":
            if self.events or self.matched_events or self.checked_pairs:
                raise ValueError("divergence_unavailable_events")
            return self
        if self.event_time_ms != self.first_open_ms + self.closed_bars * duration:
            raise ValueError("divergence_frame_time_invalid")
        for event in self.events:
            if event.pending_right_bars and event.pending_right_bars != (
                event.second.index + 3 - self.closed_bars
            ):
                raise ValueError("divergence_candidate_clock_invalid")
            for anchor in (event.first, event.second, event.neckline):
                if (
                    anchor.open_ms != self.first_open_ms + anchor.index * duration
                    or anchor.open_ms >= self.event_time_ms
                    or anchor.confirmed_at_ms is not None
                    and anchor.confirmed_at_ms != anchor.open_ms + 3 * duration
                    or anchor.confirmed_at_ms is not None
                    and anchor.confirmed_at_ms > self.event_time_ms
                ):
                    raise ValueError("divergence_future_anchor")
            if event.histogram.evaluated_close_ms != (event.formed_close_ms or self.event_time_ms):
                raise ValueError("divergence_formation_evaluation_changed")
            if event.formed_close_ms is not None:
                if event.expiry_close_ms != event.formed_close_ms + self.expiry_bars * duration:
                    raise ValueError("divergence_expiry_changed")
                for clock in (event.confirmation_close_ms, event.invalidation_close_ms):
                    if clock is not None and not event.formed_close_ms <= clock <= min(
                        self.event_time_ms, event.expiry_close_ms
                    ):
                        raise ValueError("divergence_lifecycle_clock_invalid")
                if event.lifecycle == "expired" and self.event_time_ms < event.expiry_close_ms:
                    raise ValueError("divergence_premature_expiry")
                if event.lifecycle in {"watching", "price_confirmed"} and (
                    self.event_time_ms >= event.expiry_close_ms
                    or event.lifecycle == "watching"
                    and event.confirmation_close_ms is not None
                ):
                    raise ValueError("divergence_lifecycle_state_invalid")
                if (
                    event.confirmation_close_ms is not None
                    and event.invalidation_close_ms is not None
                    and event.confirmation_close_ms > event.invalidation_close_ms
                ):
                    raise ValueError("divergence_lifecycle_order_invalid")
            for contact in event.contacts:
                if (
                    contact.basis_close_ms > event.second.open_ms
                    or contact.source_series.asset != self.series.asset
                    or contact.source_series.product != self.series.product
                ):
                    raise ValueError("divergence_contact_lookahead_or_market")
                if contact.source_series.timeframe == self.series.timeframe and (
                    contact.source_snapshot_id != self.snapshot_id
                    or contact.source_input_hash != self.input_hash
                    or contact.source_published_at != self.source_published_at
                ):
                    raise ValueError("divergence_contact_source_changed")
                if contact.source_series.timeframe != self.series.timeframe and (
                    contact.source_series.timeframe != "1d"
                    or contact.source_snapshot_id != self.daily_reference_snapshot_id
                    or self.daily_reference_status != "projected"
                ):
                    raise ValueError("divergence_contact_daily_source_changed")
                if any(
                    a.confirmed_at_ms is None or a.confirmed_at_ms > contact.basis_close_ms
                    for a in contact.fib_anchors
                ):
                    raise ValueError("divergence_contact_future_fib_anchor")
        return self


class ResearchDivergenceContext(ResearchModel):
    schema_version: Literal["research-divergence-context-v1"] = "research-divergence-context-v1"
    as_of: datetime
    asset: Literal["BTC", "ETH", "HYPE", "OKB"]
    product: Literal["SPOT", "SWAP"]
    four_hour: ResearchDivergenceFrame
    day_snapshot_id: str | None = Field(default=None, pattern=r"^research-price:[0-9a-f]{64}$")
    daily_status: Literal[
        "not_requested", "not_known", "after_four_hour_close", "unreadable", "projected"
    ]
    daily: ResearchDivergenceFrame | None = None

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def clocks_and_scope(self):
        if (self.daily is not None) != (self.daily_status == "projected"):
            raise ValueError("divergence_context_daily_state")
        if (self.day_snapshot_id is None) != (self.daily_status == "not_requested"):
            raise ValueError("divergence_context_daily_request")
        for timeframe, frame in (("4h", self.four_hour), ("1d", self.daily)):
            if frame is None:
                continue
            if (frame.series.asset, frame.series.product, frame.series.timeframe) != (
                self.asset,
                self.product,
                timeframe,
            ) or frame.source_published_at > self.as_of:
                raise ValueError("divergence_context_scope_or_clock")
            for item in frame.events:
                if any(c.source_published_at > self.as_of for c in item.contacts):
                    raise ValueError("divergence_context_future_reference")
        if self.daily is not None and (
            self.daily.snapshot_id != self.day_snapshot_id
            or self.daily.event_time_ms > self.four_hour.event_time_ms
        ):
            raise ValueError("divergence_context_daily_close")
        return self


class DivergenceTracePoint(ResearchModel):
    open_ms: int = Field(ge=0, strict=True)
    dif: MomentumDecimal | None = None
    histogram: MomentumDecimal | None = None
    rsi: MomentumDecimal | None = Field(default=None, ge=0, le=100)


class ResearchDivergenceTrace(ResearchModel):
    schema_version: Literal["research-divergence-trace-v1"] = "research-divergence-trace-v1"
    frame: ResearchDivergenceFrame
    points: tuple[DivergenceTracePoint, ...] = Field(max_length=480)

    @model_validator(mode="after")
    def trace_bounds(self):
        if self.frame.status != "ready" and self.points:
            raise ValueError("divergence_unavailable_trace")
        if self.frame.status == "ready" and not self.points:
            raise ValueError("divergence_missing_trace")
        if self.points:
            duration = self.frame.series.duration_ms
            end = self.frame.event_time_ms
            if any(
                p.open_ms != end - (len(self.points) - i) * duration
                for i, p in enumerate(self.points)
            ):
                raise ValueError("divergence_trace_clock_invalid")
        return self
