"""Differences between two published inputs; never trading permissions."""

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import Field, field_validator

from app.schemas.research import ResearchHistory, ResearchModel, ResearchSeries
from app.schemas.research_price import ResearchLevel


class ResearchLevelChange(ResearchModel):
    role: Literal["support", "resistance"]
    before: ResearchLevel | None
    after: ResearchLevel | None
    kind: Literal[
        "unchanged", "anchor_added", "anchor_removed", "anchor_replaced", "close_side_changed"
    ]


class ResearchPriceChanges(ResearchModel):
    comparison_version: Literal["price-publication-diff-v1"] = "price-publication-diff-v1"
    attempt_id: str
    observed_at: datetime
    series: ResearchSeries
    from_snapshot_id: str | None
    to_snapshot_id: str
    from_published_at: datetime | None
    to_published_at: datetime
    from_close_ms: int | None
    to_close_ms: int
    kind: Literal[
        "initial",
        "unchanged",
        "new_closed_bars",
        "history_revision",
        "history_extension",
        "window_changed",
        "formula_change",
        "unsupported_formula",
        "older_market_time",
        "no_overlap",
    ]
    before_close: Decimal | None = None
    after_close: Decimal
    close_change: Decimal | None = None
    percent_change: Decimal | None = None
    trend_before: str | None = Field(
        default=None,
        description="Frozen price-formula state including close/EMA relation, not v3 arrangement",
    )
    trend_after: str = Field(
        description="Frozen price-formula state including close/EMA relation, not v3 arrangement"
    )
    formula_before: str | None = None
    formula_after: str
    overlap_bars: int | None = None
    revised_overlap_bars: int | None = None
    new_closed_bars: int | None = None
    expected_new_intervals: int | None = None
    added_older_bars: int | None = None
    removed_bars: int | None = None
    reused_publication: bool = False
    levels: tuple[ResearchLevelChange, ...] = ()
    notes: tuple[str, ...] = ()
    decision_use: Literal["descriptive_comparison_only"] = "descriptive_comparison_only"

    @field_validator("observed_at", "from_published_at", "to_published_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None
