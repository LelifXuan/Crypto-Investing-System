"""Compact published daily observations, without trade decisions or refreshes."""

from datetime import datetime
from typing import Literal

from app.schemas.research import ExactResearchDecimal, ResearchModel


class ResearchMarketObservation(ResearchModel):
    asset: Literal["BTC", "ETH", "HYPE", "OKB"]
    provider: Literal["okx"] = "okx"
    product: Literal["SPOT"] = "SPOT"
    timeframe: Literal["1d"] = "1d"
    quote: Literal["USDT"] = "USDT"
    status: Literal["ready", "stale", "missing", "unavailable"]
    snapshot_id: str | None = None
    published_at: datetime | None = None
    bar_open_ms: int | None = None
    bar_close_ms: int | None = None
    open: ExactResearchDecimal | None = None
    close: ExactResearchDecimal | None = None
    change_percent: ExactResearchDecimal | None = None
    error_code: str | None = None


class ResearchMarketOverview(ResearchModel):
    formula_version: Literal["closed-utc-daily-open-close-v1"] = "closed-utc-daily-open-close-v1"
    generated_at: datetime
    observations: tuple[ResearchMarketObservation, ...]
