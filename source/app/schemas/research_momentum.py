"""Exact, publication-bound momentum projections; no trading permission."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AfterValidator, Field, field_validator, model_validator

from app.schemas.research import (
    ExactResearchDecimal,
    ResearchHistory,
    ResearchModel,
    ResearchSeries,
)


def canonical_momentum_decimal(value):
    """Strip insignificant zeros without using the ambient Decimal context."""
    sign, digits, exponent = value.as_tuple()
    if value.is_zero():
        return Decimal(0)
    length = len(digits)
    while digits[length - 1] == 0:
        length -= 1
    return Decimal((sign, digits[:length], exponent + len(digits) - length))


def _precision(value):
    value = canonical_momentum_decimal(value)
    if len(value.as_tuple().digits) > 64 or abs(value.as_tuple().exponent) > 160:
        raise ValueError("research_momentum_decimal_precision_invalid")
    return value


MomentumDecimal = Annotated[ExactResearchDecimal, AfterValidator(_precision)]


def _epoch_ms(value):
    return (value - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(milliseconds=1)


class ResearchRSI(ResearchModel):
    status: Literal["ready", "insufficient_history", "flat_undefined"]
    value: MomentumDecimal | None = Field(default=None, ge=0, le=100)

    @model_validator(mode="after")
    def defined(self):
        if (self.value is not None) != (self.status == "ready"):
            raise ValueError("research_rsi_value_status_invalid")
        return self


class ResearchMACD(ResearchModel):
    status: Literal["ready", "insufficient_history"]
    line: MomentumDecimal | None = None
    signal: MomentumDecimal | None = None
    histogram: MomentumDecimal | None = None

    @model_validator(mode="after")
    def defined(self):
        values = (self.line, self.signal, self.histogram)
        if any((v is not None) != (self.status == "ready") for v in values):
            raise ValueError("research_macd_value_status_invalid")
        return self


class ResearchBollinger(ResearchModel):
    status: Literal["ready", "insufficient_history", "degenerate_band"]
    middle: MomentumDecimal | None = None
    upper: MomentumDecimal | None = None
    lower: MomentumDecimal | None = None
    bandwidth: MomentumDecimal | None = Field(default=None, ge=0)
    percent_b: MomentumDecimal | None = None

    @model_validator(mode="after")
    def defined(self):
        levels = (self.lower, self.middle, self.upper, self.bandwidth)
        if self.status == "insufficient_history":
            if any(v is not None for v in (*levels, self.percent_b)):
                raise ValueError("research_bollinger_missing_value_invalid")
        elif any(v is None for v in levels) or not self.lower <= self.middle <= self.upper:
            raise ValueError("research_bollinger_level_order_invalid")
        elif self.middle <= 0:
            raise ValueError("research_bollinger_middle_invalid")
        elif self.status == "degenerate_band":
            if self.lower != self.upper or self.bandwidth != 0 or self.percent_b is not None:
                raise ValueError("research_bollinger_degenerate_invalid")
        elif self.lower == self.upper or self.percent_b is None:
            raise ValueError("research_bollinger_defined_invalid")
        return self


class ResearchMomentumPoint(ResearchModel):
    event_time_ms: int = Field(ge=0, strict=True)
    closed_bars: int = Field(ge=1, le=5000, strict=True)
    rsi: ResearchRSI
    macd: ResearchMACD
    bollinger: ResearchBollinger

    @model_validator(mode="after")
    def maturity(self):
        for result, minimum in ((self.rsi, 15), (self.macd, 34), (self.bollinger, 20)):
            if (result.status == "insufficient_history") != (self.closed_bars < minimum):
                raise ValueError("research_momentum_period_count_invalid")
        return self


class ResearchMomentumFrame(ResearchModel):
    snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    series: ResearchSeries
    source_available_at: datetime
    source_published_at: datetime
    first_open_ms: int = Field(ge=0, strict=True)
    event_time_ms: int = Field(ge=0, strict=True)
    closed_bars: int = Field(ge=1, le=5000, strict=True)
    status: Literal["ready", "history_gapped", "unsupported_profile", "unsupported_precision"]
    current: ResearchMomentumPoint | None = None
    previous: ResearchMomentumPoint | None = None

    @field_validator("source_available_at", "source_published_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def coherent(self):
        duration = self.series.duration_ms
        if self.source_published_at < self.source_available_at or self.event_time_ms > _epoch_ms(
            self.source_available_at
        ):
            raise ValueError("research_momentum_source_clock_invalid")
        if self.status != "ready":
            if self.current is not None or self.previous is not None:
                raise ValueError("research_momentum_unavailable_values_invalid")
            return self
        if (
            self.current is None
            or self.first_open_ms % duration
            or self.event_time_ms != self.first_open_ms + self.closed_bars * duration
            or self.current.event_time_ms != self.event_time_ms
            or self.current.closed_bars != self.closed_bars
            or (self.previous is not None) != (self.closed_bars > 1)
            or self.previous is not None
            and (
                self.previous.event_time_ms != self.event_time_ms - duration
                or self.previous.closed_bars != self.closed_bars - 1
            )
        ):
            raise ValueError("research_momentum_frame_identity_invalid")
        return self


class ResearchMomentumInputs(ResearchModel):
    schema_version: Literal["research-momentum-inputs-v1"] = "research-momentum-inputs-v1"
    formula_version: Literal["crypto-momentum-v1"] = "crypto-momentum-v1"
    precision_digits: Literal[64] = 64
    rounding: Literal["ROUND_HALF_EVEN"] = "ROUND_HALF_EVEN"
    initialization: Literal["rsi_sma14_macd_first_close_boll_population"] = (
        "rsi_sma14_macd_first_close_boll_population"
    )
    as_of: datetime
    four_hour: ResearchMomentumFrame
    daily_snapshot_id: str | None = Field(default=None, pattern=r"^research-price:[0-9a-f]{64}$")
    daily_status: Literal[
        "not_requested", "not_known", "unreadable", "after_four_hour_close", "projected"
    ]
    daily: ResearchMomentumFrame | None = None
    interpretation: Literal["recomputed_from_published_inputs_not_a_saved_decision"] = (
        "recomputed_from_published_inputs_not_a_saved_decision"
    )

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def coherent(self):
        if self.four_hour.series.timeframe != "4h":
            raise ValueError("research_momentum_four_hour_required")
        if (self.daily is not None) != (self.daily_status == "projected") or (
            (self.daily_snapshot_id is None) != (self.daily_status == "not_requested")
        ):
            raise ValueError("research_momentum_daily_status_invalid")
        for frame in (self.four_hour, self.daily):
            if frame and (
                max(frame.source_available_at, frame.source_published_at) > self.as_of
                or frame.event_time_ms > _epoch_ms(self.as_of)
            ):
                raise ValueError("research_momentum_input_not_known")
        if self.daily and (
            self.daily.snapshot_id != self.daily_snapshot_id
            or self.daily.series.timeframe != "1d"
            or self.daily.series.asset != self.four_hour.series.asset
            or self.daily.series.product != self.four_hour.series.product
            or self.daily.event_time_ms > self.four_hour.event_time_ms
        ):
            raise ValueError("research_momentum_daily_scope_invalid")
        return self
