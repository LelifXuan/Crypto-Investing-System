"""Publication-bound compression diagnostics, without direction or permission."""

from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.research import (
    ExactResearchDecimal,
    ResearchHistory,
    ResearchModel,
    ResearchSeries,
)

FeatureName = Literal[
    "range_width",
    "rv",
    "mean_relative_tr",
    "natr14",
    "bbw20",
    "path_efficiency",
    "volume",
    "quote_volume",
]
FEATURES = (
    "range_width",
    "rv",
    "mean_relative_tr",
    "natr14",
    "bbw20",
    "path_efficiency",
    "volume",
    "quote_volume",
)


class CompressionRank(ResearchModel):
    status: Literal["ready", "partial_reference", "no_reference", "current_unavailable"]
    expected: int = Field(ge=365, le=2190, strict=True)
    actual: int = Field(ge=0, le=2190, strict=True)
    below: int | None = Field(default=None, ge=0, strict=True)
    ties: int | None = Field(default=None, ge=0, strict=True)
    midrank: ExactResearchDecimal | None = Field(default=None, ge=0, le=1)
    first_close_ms: int | None = Field(default=None, ge=0, strict=True)
    last_close_ms: int | None = Field(default=None, ge=0, strict=True)
    current_excluded: Literal[True] = True
    independent_episodes: Literal[False] = False

    @model_validator(mode="after")
    def consistent(self):
        if self.actual > self.expected:
            raise ValueError("compression_rank_count_invalid")
        if any(
            (v is not None) != bool(self.actual) for v in (self.first_close_ms, self.last_close_ms)
        ):
            raise ValueError("compression_rank_extent_invalid")
        if self.actual and self.first_close_ms > self.last_close_ms:
            raise ValueError("compression_rank_extent_invalid")
        available = self.status in {"ready", "partial_reference"}
        if any((v is not None) != available for v in (self.below, self.ties, self.midrank)):
            raise ValueError("compression_rank_value_invalid")
        if self.status == "ready" and self.actual != self.expected:
            raise ValueError("compression_rank_coverage_invalid")
        if self.status == "partial_reference" and not 0 < self.actual < self.expected:
            raise ValueError("compression_rank_coverage_invalid")
        if self.status == "no_reference" and self.actual:
            raise ValueError("compression_rank_coverage_invalid")
        if available:
            with localcontext() as ctx:
                ctx.prec, ctx.rounding = 64, ROUND_HALF_EVEN
                expected = (Decimal(self.below) + Decimal(self.ties) / 2) / self.actual
            if self.below + self.ties > self.actual or self.midrank != expected:
                raise ValueError("compression_rank_formula_invalid")
        return self


class CompressionLowRun(ResearchModel):
    definition: Literal["full365d_midrank_le_0.2_v1"] = "full365d_midrank_le_0.2_v1"
    status: Literal["ready", "reference_unavailable"]
    bars: int | None = Field(default=None, ge=0, le=5000, strict=True)
    start_close_ms: int | None = Field(default=None, ge=0, strict=True)
    left_censored: bool = False

    @model_validator(mode="after")
    def consistent(self):
        if (self.bars is not None) != (self.status == "ready"):
            raise ValueError("compression_run_availability_invalid")
        if (
            bool(self.bars) != (self.start_close_ms is not None)
            or not self.bars
            and self.left_censored
        ):
            raise ValueError("compression_run_invalid")
        return self


class CompressionFeature(ResearchModel):
    name: FeatureName
    family: Literal["price", "volume"]
    unit: str = Field(min_length=1, max_length=80)
    window_bars: int = Field(ge=1, le=168, strict=True)
    status: Literal["ready", "insufficient_window", "zero_denominator"]
    value: ExactResearchDecimal | None = Field(default=None, ge=0)
    reference: CompressionRank
    low_run: CompressionLowRun | None = None

    @model_validator(mode="after")
    def consistent(self):
        if (self.value is not None) != (self.status == "ready"):
            raise ValueError("compression_feature_value_invalid")
        if (self.status != "ready") != (self.reference.status == "current_unavailable"):
            raise ValueError("compression_feature_reference_invalid")
        if self.status == "zero_denominator" and self.name != "path_efficiency":
            raise ValueError("compression_feature_status_invalid")
        price = self.name not in {"volume", "quote_volume"}
        if (self.family == "price") != price or (self.low_run is not None) != (
            price and self.name != "path_efficiency"
        ):
            raise ValueError("compression_feature_family_invalid")
        if self.name == "path_efficiency" and self.value is not None and self.value > 1:
            raise ValueError("compression_efficiency_invalid")
        if (
            self.low_run
            and self.low_run.bars
            and (self.reference.status != "ready" or self.reference.midrank > Decimal("0.2"))
        ):
            raise ValueError("compression_feature_run_invalid")
        if self.low_run and (self.low_run.status == "ready") != (self.reference.status == "ready"):
            raise ValueError("compression_feature_run_availability_invalid")
        return self


class CompressionVolumeBaseline(ResearchModel):
    name: Literal["volume", "quote_volume"]
    unit: str = Field(min_length=1, max_length=80)
    anchor: Literal["current_window_start"] = "current_window_start"
    method: Literal["median_nonoverlapping_equal_windows_v1"] = (
        "median_nonoverlapping_equal_windows_v1"
    )
    expected_blocks: int = Field(ge=13, le=52, strict=True)
    actual_blocks: int = Field(ge=0, le=52, strict=True)
    first_open_ms: int | None = Field(default=None, ge=0, strict=True)
    last_close_ms: int | None = Field(default=None, ge=0, strict=True)
    current_total: ExactResearchDecimal | None = Field(default=None, ge=0)
    median_total: ExactResearchDecimal | None = Field(default=None, ge=0)
    ratio: ExactResearchDecimal | None = Field(default=None, ge=0)
    status: Literal[
        "ready", "partial_reference", "no_reference", "current_unavailable", "zero_baseline"
    ]

    @model_validator(mode="after")
    def consistent(self):
        if self.actual_blocks > self.expected_blocks:
            raise ValueError("compression_volume_blocks_invalid")
        if any(
            (v is not None) != bool(self.actual_blocks)
            for v in (self.median_total, self.first_open_ms, self.last_close_ms)
        ):
            raise ValueError("compression_volume_extent_invalid")
        if self.actual_blocks and self.first_open_ms >= self.last_close_ms:
            raise ValueError("compression_volume_extent_invalid")
        ratio_defined = (
            self.current_total is not None
            and self.median_total is not None
            and self.median_total > 0
        )
        if (self.ratio is not None) != ratio_defined:
            raise ValueError("compression_volume_ratio_invalid")
        expected_status = (
            "current_unavailable"
            if self.current_total is None
            else "no_reference"
            if not self.actual_blocks
            else "zero_baseline"
            if self.median_total == 0
            else "ready"
            if self.actual_blocks == self.expected_blocks
            else "partial_reference"
        )
        if self.status != expected_status:
            raise ValueError("compression_volume_status_invalid")
        if ratio_defined:
            with localcontext() as ctx:
                ctx.prec, ctx.rounding = 64, ROUND_HALF_EVEN
                ratio = self.current_total / self.median_total
            if self.ratio != ratio:
                raise ValueError("compression_volume_formula_invalid")
        return self


class ResearchCompressionFrame(ResearchModel):
    formula_version: Literal["research-compression-v1"] = "research-compression-v1"
    calculation: Literal["decimal64_half_even_365d_uncentered_rv"] = (
        "decimal64_half_even_365d_uncentered_rv"
    )
    knowledge_basis: Literal["archive_derived_current_and_prefix_reference"] = (
        "archive_derived_current_and_prefix_reference"
    )
    snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    history_document: str = Field(pattern=r"^[0-9a-f]{64}$")
    series: ResearchSeries
    as_of: datetime
    source_available_at: datetime
    source_published_at: datetime
    canonical_first_open_ms: int = Field(ge=0, strict=True)
    source_close_ms: int = Field(ge=0, strict=True)
    end_close_ms: int = Field(ge=0, strict=True)
    source_had_gaps: bool
    window_days: Literal[7, 14, 28]
    required_bars: int = Field(ge=7, le=168, strict=True)
    actual_bars: int = Field(ge=0, le=168, strict=True)
    before_window_close: ExactResearchDecimal | None = Field(default=None, gt=0)
    high: ExactResearchDecimal | None = Field(default=None, gt=0)
    low: ExactResearchDecimal | None = Field(default=None, gt=0)
    last_close: ExactResearchDecimal = Field(gt=0)
    natr_seed_bars: int = Field(ge=1, le=5000, strict=True)
    natr_seed_weight: ExactResearchDecimal | None = Field(default=None, ge=0, le=1)
    natr_seed: Literal["first14_TR_mean_then_Wilder14"] = "first14_TR_mean_then_Wilder14"
    features: tuple[CompressionFeature, ...] = Field(min_length=8, max_length=8)
    volume_baselines: tuple[CompressionVolumeBaseline, ...] = Field(min_length=2, max_length=2)
    decision_use: Literal["diagnostic_only_no_direction_or_permission_change"] = (
        "diagnostic_only_no_direction_or_permission_change"
    )

    @field_validator("as_of", "source_available_at", "source_published_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def consistent(self):
        duration = self.series.duration_ms
        if (
            tuple(f.name for f in self.features) != FEATURES
            or tuple(v.name for v in self.volume_baselines) != ("volume", "quote_volume")
            or self.required_bars != self.window_days * 86400000 // duration
            or self.actual_bars != min(self.required_bars, self.natr_seed_bars)
            or self.end_close_ms != self.canonical_first_open_ms + self.natr_seed_bars * duration
            or self.end_close_ms > self.source_close_ms
            or self.source_close_ms
            > (self.as_of - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(milliseconds=1)
            or self.source_close_ms % duration
            or max(self.source_available_at, self.source_published_at) > self.as_of
            or (self.before_window_close is not None) != (self.natr_seed_bars > self.required_bars)
            or self.high is None
            or self.low is None
            or not self.low <= self.last_close <= self.high
        ):
            raise ValueError("compression_frame_identity_invalid")
        with localcontext() as ctx:
            ctx.prec, ctx.rounding = 64, ROUND_HALF_EVEN
            seed_weight = (
                (Decimal(13) / 14) ** (self.natr_seed_bars - 15)
                if self.natr_seed_bars >= 15
                else None
            )
        if self.natr_seed_weight != seed_weight:
            raise ValueError("compression_frame_seed_invalid")
        for f in self.features:
            native_bars = (
                14 if f.name == "natr14" else 20 if f.name == "bbw20" else self.required_bars
            )
            unit = (
                (self.series.asset if self.series.product == "SPOT" else "contracts")
                if f.name == "volume"
                else self.series.quote
                if f.name == "quote_volume"
                else "annualized_fraction_365d"
                if f.name == "rv"
                else "fraction"
            )
            maturity = (
                15
                if f.name == "natr14"
                else 20
                if f.name == "bbw20"
                else self.required_bars
                if f.family == "volume"
                else self.required_bars + 1
            )
            if (
                f.window_bars != native_bars
                or f.unit != unit
                or (f.status == "insufficient_window") != (self.natr_seed_bars < maturity)
            ):
                raise ValueError("compression_frame_feature_identity_invalid")
            if f.reference.expected != 365 * 86400000 // duration:
                raise ValueError("compression_frame_reference_invalid")
            if f.reference.actual and not (
                self.end_close_ms - 365 * 86400000
                <= f.reference.first_close_ms
                <= f.reference.last_close_ms
                < self.end_close_ms
            ):
                raise ValueError("compression_frame_reference_clock_invalid")
            if (
                f.low_run
                and f.low_run.bars
                and f.low_run.start_close_ms != self.end_close_ms - (f.low_run.bars - 1) * duration
            ):
                raise ValueError("compression_frame_run_clock_invalid")
        for v in self.volume_baselines:
            source = next(f for f in self.features if f.name == v.name)
            if v.current_total != source.value or v.unit != source.unit:
                raise ValueError("compression_frame_volume_identity_invalid")
            if (
                v.expected_blocks != 365 // self.window_days
                or v.actual_blocks
                and (
                    v.last_close_ms != self.end_close_ms - self.required_bars * duration
                    or v.first_open_ms
                    != v.last_close_ms - v.actual_blocks * self.required_bars * duration
                )
            ):
                raise ValueError("compression_frame_volume_clock_invalid")
        return self


class ResearchCompressionContext(ResearchModel):
    schema_version: Literal["research-compression-context-v1"] = "research-compression-context-v1"
    asset: Literal["BTC", "ETH", "HYPE", "OKB"]
    product: Literal["SPOT", "SWAP"]
    as_of: datetime
    four_hour: ResearchCompressionFrame
    day_snapshot_id: str | None = Field(default=None, pattern=r"^research-price:[0-9a-f]{64}$")
    daily_status: Literal[
        "not_requested",
        "not_known",
        "after_four_hour_close",
        "unreadable",
        "projected",
        "alignment_unavailable",
    ]
    daily: ResearchCompressionFrame | None = None
    aligned_four_hour: ResearchCompressionFrame | None = None

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def consistent(self):
        for frame in (self.four_hour, self.daily, self.aligned_four_hour):
            if frame and (frame.series.asset, frame.series.product, frame.as_of) != (
                self.asset,
                self.product,
                self.as_of,
            ):
                raise ValueError("compression_context_scope_invalid")
        if self.four_hour.series.timeframe != "4h":
            raise ValueError("compression_context_period_invalid")
        if (self.day_snapshot_id is None) != (self.daily_status == "not_requested"):
            raise ValueError("compression_context_daily_invalid")
        if (self.daily is not None) != (
            self.daily_status in {"projected", "alignment_unavailable"}
        ):
            raise ValueError("compression_context_daily_invalid")
        if self.daily and (
            self.daily.snapshot_id != self.day_snapshot_id
            or self.daily.series.timeframe != "1d"
            or self.daily.end_close_ms > self.four_hour.end_close_ms
            or self.daily.window_days != self.four_hour.window_days
        ):
            raise ValueError("compression_context_daily_invalid")
        if self.aligned_four_hour and (
            self.daily is None
            or self.aligned_four_hour.snapshot_id != self.four_hour.snapshot_id
            or self.aligned_four_hour.series != self.four_hour.series
            or self.aligned_four_hour.end_close_ms != self.daily.end_close_ms
            or self.aligned_four_hour.window_days != self.four_hour.window_days
            or self.aligned_four_hour.input_hash != self.four_hour.input_hash
            or self.aligned_four_hour.history_document != self.four_hour.history_document
            or self.aligned_four_hour.source_close_ms != self.four_hour.source_close_ms
        ):
            raise ValueError("compression_context_alignment_invalid")
        if (self.aligned_four_hour is not None) != (self.daily_status == "projected"):
            raise ValueError("compression_context_alignment_invalid")
        return self
