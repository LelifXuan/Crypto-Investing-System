"""Captured descriptive geometry; separate from price-system direction and permission."""

from typing import Literal

from pydantic import Field

from app.schemas.research import ResearchModel
from app.schemas.research_momentum import MomentumDecimal


class DivergencePeriodReading(ResearchModel):
    status: Literal["unknown", "observed", "last_known"] = "unknown"
    eventId: str | None = Field(default=None, pattern=r"^research-divergence:[0-9a-f]{64}$")
    kind: Literal[
        "none", "regular_bullish", "regular_bearish", "hidden_bullish", "hidden_bearish"
    ] = "none"
    side: Literal["unknown", "long", "short"] = "unknown"
    stage: Literal["none", "candidate", "watching", "price_confirmed"] = "none"
    holding: bool = Field(default=False, strict=True)
    filtered: bool = Field(default=False, strict=True)
    validation: MomentumDecimal | None = None
    invalidation: MomentumDecimal | None = None
    features: tuple[str, ...] = Field(default=(), max_length=5)
    contacts: tuple[str, ...] = Field(default=(), max_length=64)
    summary: str = Field(default="—", max_length=2000)
    details: str = Field(default="—", max_length=3000)
    references: tuple[str, ...] = Field(default=(), max_length=2)


class ResearchDivergenceReading(ResearchModel):
    version: Literal["research-divergence-reading-v1"] = "research-divergence-reading-v1"
    fourHour: DivergencePeriodReading
    daily: DivergencePeriodReading
    summary: str = Field(default="", max_length=3000)
    focus: str = Field(default="", max_length=2000)
    references: tuple[str, ...] = Field(default=(), max_length=2)
