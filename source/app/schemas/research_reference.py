"""Canonical research inputs for reference pages, separate from their legacy feeds."""

from typing import Literal

from pydantic import Field, model_validator

from app.schemas.research import ResearchModel
from app.schemas.research_divergence import ResearchDivergenceContext
from app.schemas.research_horizons import ResearchWeeklyContext
from app.schemas.research_price import ResearchWorkbench


class ResearchReferenceView(ResearchModel):
    schema_version: Literal["research-reference-divergence-v1"] = "research-reference-divergence-v1"
    asset: Literal["BTC", "ETH", "HYPE", "OKB"]
    product: Literal["SPOT", "SWAP"]
    status: Literal["available", "partial", "source_unavailable"]
    data: ResearchWorkbench
    divergences: ResearchDivergenceContext | None = None
    weekly_context: ResearchWeeklyContext | None = None
    errors: tuple[str, ...] = Field(default=(), max_length=8)

    @model_validator(mode="after")
    def identity(self):
        if self.data.product != self.product or len(self.data.prices) != 2:
            raise ValueError("research_reference_price_scope_invalid")
        if tuple(p.series.timeframe for p in self.data.prices) != ("1d", "4h"):
            raise ValueError("research_reference_periods_invalid")
        for price in self.data.prices:
            if (price.series.asset, price.series.product) != (self.asset, self.product):
                raise ValueError("research_reference_price_scope_invalid")
            if price.refresh is not None:
                raise ValueError("research_reference_must_not_schedule_refresh")
            if price.snapshot and (
                price.snapshot.analysis.series != price.series
                or price.snapshot.published_at > self.data.generated_at
                or price.snapshot.analysis.available_at > self.data.generated_at
            ):
                raise ValueError("research_reference_price_not_known")
        day, four = (p.snapshot for p in self.data.prices)
        if self.divergences and (
            four is None
            or self.divergences.asset != self.asset
            or self.divergences.product != self.product
            or self.divergences.as_of != self.data.generated_at
            or self.divergences.four_hour.snapshot_id != four.snapshot_id
            or self.divergences.four_hour.input_hash != four.analysis.input_hash
            or self.divergences.day_snapshot_id != (day.snapshot_id if day else None)
        ):
            raise ValueError("research_reference_divergence_scope_invalid")
        if self.weekly_context and (
            day is None
            or four is None
            or self.weekly_context.source_snapshot_id != day.snapshot_id
            or self.weekly_context.source_input_hash != day.analysis.input_hash
            or self.weekly_context.closed_by_ms > four.analysis.event_time_ms
        ):
            raise ValueError("research_reference_weekly_scope_invalid")
        return self
