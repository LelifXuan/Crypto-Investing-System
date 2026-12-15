"""Read-only weekly projection rooted in an immutable daily publication."""

from typing import Literal

from pydantic import Field

from app.schemas.research import ExactResearchDecimal, ResearchModel, ResearchSeries
from app.schemas.research_price import ResearchLevel


class ResearchWeeklyContext(ResearchModel):
    formula_version: Literal["complete-utc-week-ema-v1", "complete-utc-week-ema-v2"] = (
        "complete-utc-week-ema-v1"
    )
    source_snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    source_input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_series: ResearchSeries
    status: Literal["ready", "insufficient_history", "history_gapped"]
    closed_by_ms: int = Field(ge=0)
    event_time_ms: int | None = Field(default=None, ge=0)
    closed_weeks: int = Field(ge=0, le=715)
    close: ExactResearchDecimal | None = Field(default=None, gt=0)
    ema_direction: Literal["up", "down", "mixed", "unknown"] = "unknown"
    vegas_direction: Literal["up", "down", "mixed", "unknown"] = "unknown"
    ema_values: dict[str, ExactResearchDecimal | None] = Field(default_factory=dict)
    seed_weights: dict[str, ExactResearchDecimal | None] = Field(default_factory=dict)
    key_levels: tuple[ResearchLevel, ...] = Field(default=(), max_length=2)


class ResearchHorizonRow(ResearchModel):
    timeframe: Literal["1w", "1d", "4h"]
    role: Literal["primary", "aligned", "countertrend", "timing", "unknown"]
    direction: Literal["up", "down", "mixed", "unknown"]
    vegas: Literal["up", "down", "mixed", "unknown"]
    filter: Literal["no_short", "no_long", "none"]
    blocked: bool
    pathSide: Literal["long", "short", "unknown"]
    title: str = Field(max_length=100)
    next: str = Field(max_length=2000)
    invalidation: str = Field(max_length=2000)
    structureStatus: str = Field(max_length=80)
    assessment: str = Field(max_length=1000)
    eventTime: int | None = Field(default=None, ge=0)


class ResearchHorizonReading(ResearchModel):
    version: Literal["horizon-hierarchy-v1"]
    regime: str = Field(max_length=80)
    title: str = Field(max_length=200)
    primarySide: Literal["long", "short", "unknown"]
    tacticalSide: Literal["long", "short", "unknown"]
    rows: tuple[ResearchHorizonRow, ...] = Field(min_length=3, max_length=3)
