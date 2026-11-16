"""Independent policy and closed-price observations; no direction or permission field."""

from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator

from app.schemas.research import ExactResearchDecimal, ResearchHistory, ResearchModel


class FomcWindowReading(ResearchModel):
    timeframe: Literal["4h", "1d"]
    status: Literal[
        "unavailable",
        "observed",
        "awaiting_close",
        "coverage_gap",
        "source_unavailable",
        "outside_history",
        "history_gap",
        "invalid_prices",
        "not_known_at_cutoff",
    ]
    text: str = Field(max_length=1500)
    percentChange: ExactResearchDecimal | None
    beforeAt: int | None = Field(ge=0, strict=True)
    afterAt: int | None = Field(ge=0, strict=True)


class FomcEventReading(ResearchModel):
    id: str = Field(pattern=r"^fomc-release:[0-9a-f]{64}$")
    localDate: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    publishedAt: datetime
    knownAt: datetime
    action: Literal["maintain", "raise", "lower"]
    lower: ExactResearchDecimal
    upper: ExactResearchDecimal
    basisPoints: ExactResearchDecimal
    label: str = Field(max_length=500)
    sourceUrl: str = Field(max_length=300)
    windows: tuple[FomcWindowReading, ...] = Field(min_length=2, max_length=2)

    @field_validator("publishedAt", "knownAt")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)


class ResearchFomcReading(ResearchModel):
    version: Literal["research-fomc-reading-v1"] = "research-fomc-reading-v1"
    status: Literal["unavailable", "missing", "partial", "observed", "last_known"]
    asOf: datetime | None
    events: tuple[FomcEventReading, ...] = Field(max_length=8)
    changeKind: Literal[
        "not_compared",
        "same_cutoff",
        "same_evidence",
        "coverage_changed",
        "history_observation_added",
        "new_policy_observed",
        "policy_evidence_revised",
        "price_input_revised",
    ]
    nativeComparison: Literal["not_compared", "match", "conflict", "different_event"]
    summary: str = Field(max_length=1000)
    details: str = Field(max_length=16000)
    references: tuple[str, ...] = Field(max_length=20)

    @field_validator("asOf")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None
