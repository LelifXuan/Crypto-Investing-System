"""Explicit source selection and price-only qualification, never trade approval."""

from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.research import ResearchHistory, ResearchModel, ResearchSeries
from app.schemas.research_compression import ResearchCompressionFrame
from app.schemas.research_momentum import MomentumDecimal
from app.schemas.research_price import ResearchPriceSnapshot
from app.schemas.research_strategy_contract import StrategyFormation
from app.schemas.research_technical import ResearchTrendSystems


class StrategySourceSelection(ResearchModel):
    series: ResearchSeries
    snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    primary_snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    primary_timeframe: Literal["1d"] = "1d"
    window_days: Literal[7, 14, 28]
    as_of: datetime

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)


class StrategyPriceFilters(ResearchModel):
    version: Literal["strategy-price-filters-v1"] = "strategy-price-filters-v1"
    require_trigger_alignment: bool = Field(strict=True)
    maximum_price_lag_bars: int = Field(ge=0, le=2, strict=True)
    range_midrank_max: MomentumDecimal = Field(ge=0, le=1)
    true_range_midrank_max: MomentumDecimal = Field(ge=0, le=1)
    quote_volume_equal_window_ratio_min: MomentumDecimal = Field(ge=0)


class StrategyPriceQualification(ResearchModel):
    version: Literal["strategy-price-qualification-v1"] = "strategy-price-qualification-v1"
    selection: StrategySourceSelection
    filters: StrategyPriceFilters
    evaluated_at: datetime
    status: Literal["price_qualified", "price_blocked", "unavailable"]
    blockers: tuple[str, ...] = Field(max_length=16)
    checks: dict[str, Literal["pass", "failed", "unavailable", "not_required"]] = Field(
        max_length=12
    )
    formation: StrategyFormation | None = None
    trigger_price: ResearchPriceSnapshot | None = None
    primary_price: ResearchPriceSnapshot | None = None
    trigger_systems: ResearchTrendSystems | None = None
    primary_systems: ResearchTrendSystems | None = None
    compression: ResearchCompressionFrame | None = None
    auxiliary_qualification: Literal["not_evaluated"] = "not_evaluated"
    execution_authority: Literal["none"] = "none"

    @field_validator("evaluated_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def ready_requires_complete_inputs(self):
        if self.status == "price_qualified" and (
            self.blockers
            or self.formation is None
            or self.trigger_price is None
            or self.primary_price is None
            or self.trigger_systems is None
            or self.primary_systems is None
            or self.compression is None
        ):
            raise ValueError("strategy_price_qualification_incomplete")
        if self.status != "price_qualified" and not self.blockers:
            raise ValueError("strategy_price_qualification_missing_reason")
        return self
