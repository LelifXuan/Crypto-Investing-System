"""Published price research contracts; exact price strings survive JSON export."""

from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.refresh import RefreshReceipt
from app.schemas.research import (
    ExactResearchDecimal,
    ResearchCandle,
    ResearchHistory,
    ResearchModel,
    ResearchSeries,
)
from app.schemas.research_technical import ResearchTechnical, ResearchTrendSystems

TREND_EMA_PROFILES = {
    "crypto-price-v1": (30, 60, 120),
    "crypto-price-v2": (30, 60, 90),
    "crypto-price-v3": (6, 24, 52),
}

PRICE_EMA_PROFILES = {
    "crypto-price-v1": (30, 60, 120, 144, 169, 576, 676),
    "crypto-price-v2": (12, 30, 60, 90, 144, 169, 576, 676),
    "crypto-price-v3": (6, 12, 24, 52, 144, 169, 576, 676),
}


class ResearchEMA(ResearchModel):
    value: ExactResearchDecimal | None = Field(gt=0)
    status: Literal["missing", "immature", "warming", "ready"]
    seed_weight: ExactResearchDecimal | None = Field(ge=0, le=1)
    period: int | None = Field(None, ge=1, strict=True)
    seed: Literal["first_price"] | None = None


class ResearchLevel(ResearchModel):
    role: Literal["support", "resistance"]
    price: ExactResearchDecimal = Field(gt=0)
    anchor_open_ms: int = Field(ge=0, strict=True)
    confirmed_at_ms: int = Field(ge=0, strict=True)
    formula: Literal["unique_fractal_2_2"]
    state: Literal["closed_breach", "unbreached_anchor"]


class ResearchInterpretation(ResearchModel):
    direction_is: Literal["ema_alignment_only"]
    entry_permission: Literal["requires_explicit_plan"]
    reversal_confirmation: Literal["closed_break_and_retest_of_structural_anchor"]
    invalidation: Literal["plan_specific_structure_cap_loss_and_expiry"]


class ResearchPriceAnalysis(ResearchModel):
    formula_version: Literal["crypto-price-v1", "crypto-price-v2", "crypto-price-v3"]
    series: ResearchSeries
    series_key: str
    source_url: str
    event_time_ms: int = Field(ge=0, strict=True)
    available_at: datetime
    calculated_at: datetime
    input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    closed_bars: int = Field(ge=1, le=5000, strict=True)
    first_open_ms: int = Field(ge=0, strict=True)
    last_open_ms: int = Field(ge=0, strict=True)
    close: ExactResearchDecimal = Field(gt=0)
    gaps: tuple[dict[str, int], ...]
    ema: dict[str, ResearchEMA]
    trend: Literal["unavailable", "mixed", "bullish_alignment", "bearish_alignment"]
    quality: Literal["gapped", "closed_candles"]
    key_levels: tuple[ResearchLevel, ...]
    atr_14: ExactResearchDecimal | None = Field(ge=0)
    natr_14: ExactResearchDecimal | None = Field(ge=0)
    quote_volume_ratio_20: ExactResearchDecimal | None = Field(ge=0)
    interpretation: ResearchInterpretation

    @field_validator("available_at", "calculated_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def coherent_input(self):
        duration = self.series.duration_ms
        if (
            self.series_key != self.series.key
            or self.first_open_ms % duration
            or self.last_open_ms != self.first_open_ms + (self.closed_bars - 1) * duration
            or self.event_time_ms != self.last_open_ms + duration
            or self.available_at > self.calculated_at
            or self.event_time_ms > int(self.calculated_at.timestamp() * 1000)
        ):
            raise ValueError("research_analysis_input_contract_invalid")
        periods = PRICE_EMA_PROFILES[self.formula_version]
        if set(self.ema) != {str(period) for period in periods}:
            raise ValueError("research_analysis_ema_profile_invalid")
        for period in periods:
            ema = self.ema[str(period)]
            immature = self.closed_bars < period
            if (
                ema.period != period
                or ema.seed != "first_price"
                or ema.seed_weight is None
                or (immature and (ema.value is not None or ema.status != "immature"))
                or (not immature and (ema.value is None or ema.status not in {"ready", "warming"}))
            ):
                raise ValueError("research_analysis_ema_maturity_invalid")
        return self


class ResearchSourceDocument(ResearchModel):
    source_url: str
    parameters: dict[str, str]
    received_at: datetime
    body_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("received_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)


class ResearchPriceSnapshot(ResearchModel):
    schema_version: Literal["research-price-snapshot-v1"] = "research-price-snapshot-v1"
    snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    published_at: datetime
    history_document: str = Field(pattern=r"^[0-9a-f]{64}$")
    input_archive_kind: Literal["normalized_closed_ohlcv"] = "normalized_closed_ohlcv"
    parent_snapshot_id: str | None = None
    source_documents: tuple[ResearchSourceDocument, ...] = ()
    analysis: ResearchPriceAnalysis

    @field_validator("published_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)


class ResearchPriceView(ResearchModel):
    series: ResearchSeries
    status: Literal["building", "ready", "stale_revalidating", "stale", "source_unavailable"]
    snapshot: ResearchPriceSnapshot | None = None
    refresh: RefreshReceipt | None = None
    source_error_code: str | None = None
    checked_at: datetime | None = None
    change_attempt_id: str | None = None
    trend_systems: ResearchTrendSystems | None = None


class ResearchWorkbench(ResearchModel):
    product: Literal["SPOT", "SWAP"]
    generated_at: datetime
    prices: tuple[ResearchPriceView, ...]
    decision_use: Literal["research_only_requires_explicit_plan"] = (
        "research_only_requires_explicit_plan"
    )


class ResearchRefreshRequest(ResearchModel):
    asset: Literal["BTC", "ETH", "HYPE", "OKB"] | None = None
    product: Literal["SPOT", "SWAP"] = "SPOT"


class ResearchRefreshResponse(ResearchModel):
    jobs: tuple[RefreshReceipt, ...]


class ResearchChartPoint(ResearchModel):
    candle: ResearchCandle
    ema: dict[str, ExactResearchDecimal | None]


class ResearchChart(ResearchModel):
    snapshot_id: str
    input_hash: str
    series: ResearchSeries
    points: tuple[ResearchChartPoint, ...]
    technical: ResearchTechnical | None = None
