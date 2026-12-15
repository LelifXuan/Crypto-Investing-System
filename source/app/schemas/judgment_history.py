"""Compact, read-only index of published workspace judgments."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.schemas.trading_workspace import TriggerReview, TriggerReviewAtClose

HistoryPhase = Literal["watching", "triggered", "terminal", "frozen_only", "unknown"]


EventTiming = Literal["before_publication", "overlaps_publication", "after_publication", "unknown"]


class JudgmentObservation(BaseModel):
    """Price event clocks for a single publication. No execution is inferred."""

    judgment_id: str
    timing: EventTiming
    trigger_close_at: str | None = None
    terminal_close_at: str | None = None
    minutes_until_trigger_close: int | None = None
    minutes_between_closes: int | None = None
    metrics_status: Literal[
        "tracking_unavailable",
        "incomplete_events",
        "ambiguous",
        "untriggered",
        "open",
        "window_ended",
        "publication_uncertain",
        "no_execution_model",
    ]


TrackingObservation = Literal[
    "triggered", "expired", "invalidated", "ambiguous", "pending", "timing_uncertain", "unknown"
]


FirstObservation = Literal[TrackingObservation, "previously_triggered", "not_waiting"]


class JudgmentStructure(BaseModel):
    structure_id: str
    kind: Literal["support", "resistance"]
    price: str
    bar_close: str
    confirmed_close: str
    versions: int
    first_judgment_id: str
    first_observation: FirstObservation = "unknown"
    first_tracking: TrackingObservation = "unknown"


class JudgmentCounts(BaseModel):
    versions: int = 0
    initial: int = 0
    substantive: int = 0
    republished: int = 0
    unclassified: int = 0
    without_anchor: int = 0
    verified_structures: int = 0
    first_observations: dict[FirstObservation, int] = Field(default_factory=dict)
    prior_tracking: dict[TrackingObservation, int] = Field(default_factory=dict)
    resolved: int = 0


class JudgmentSummary(BaseModel):
    judgment_id: str
    snapshot_id: str
    instrument_id: str
    horizon: str
    opportunity_id: str
    episode_id: str | None
    direction: str | None
    setup: str | None
    state: str | None
    published_at: str
    phase: HistoryPhase
    label: str
    as_of: str | None = None
    first_event_timing: EventTiming = "unknown"
    structure: JudgmentStructure | None = None
    structure_version: int | None = None
    revision_kind: str | None = None


class JudgmentPage(BaseModel):
    instrument_id: str
    horizon: str
    through: date | None
    phase: HistoryPhase | None
    cursor: str | None
    next_cursor: str | None
    availability: Literal["ready", "tracking_unavailable", "unavailable"]
    rows: list[JudgmentSummary]
    grouped: bool = False
    structure_id: str | None = None
    counts: JudgmentCounts | None = None


class ConditionChange(BaseModel):
    field: str
    before: str | list[str] | None
    after: str | list[str] | None
    status: Literal["changed", "same", "unknown"]
    price_delta: str | None = None


class JudgmentComparison(BaseModel):
    judgment_id: str
    status: Literal["ready", "initial", "unlinked", "unavailable", "different_episode"]
    prior_judgment_id: str | None = None
    prior_published_at: str | None = None
    fields: list[ConditionChange] = Field(default_factory=list)


class JudgmentOrigin(BaseModel):
    """Original setup at the analysis cutoff, never a subsequent tracking result."""

    judgment_id: str
    snapshot_id: str
    triggered_at: datetime
    review: TriggerReviewAtClose | TriggerReview | None = None
    position: Literal["above", "inside", "below"] | None = None
    boundary: Decimal | None = None
    distance: Decimal | None = None
    distance_pct: Decimal | None = None


class JudgmentReview(BaseModel):
    opportunity_id: str
    instrument_id: str
    horizon: str
    judgments: list[dict[str, Any]]
    chain: list[dict[str, Any]]
    comparison: JudgmentComparison
    observation: JudgmentObservation
    origins: dict[str, JudgmentOrigin] = Field(default_factory=dict)
    tracked: dict[str, Any]
    evolution: dict[str, Any]
    lifecycle: dict[str, Any]
    schema_upgrade_pending: bool
