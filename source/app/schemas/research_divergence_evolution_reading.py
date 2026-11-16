"""Additive interpretation; original v1 divergence output stays byte-replayable."""

from typing import Literal

from pydantic import Field

from app.schemas.research import ResearchModel


class DivergenceEvolutionPeriodReading(ResearchModel):
    status: Literal["unknown", "observed", "last_known"] = "unknown"
    eventId: str | None = Field(default=None, pattern=r"^research-divergence:[0-9a-f]{64}$")
    weeklyStatus: str = Field(default="not_compared", max_length=64)
    weeklyContacts: tuple[str, ...] = Field(default=(), max_length=24)
    weeklySummary: str = Field(default="", max_length=4000)
    changeKind: str = Field(default="not_compared", max_length=64)
    changeSummary: str = Field(default="", max_length=5000)
    notice: str = Field(default="", max_length=4000)


class ResearchDivergenceEvolutionReading(ResearchModel):
    version: Literal["research-divergence-evolution-reading-v1"] = (
        "research-divergence-evolution-reading-v1"
    )
    fourHour: DivergenceEvolutionPeriodReading
    daily: DivergenceEvolutionPeriodReading
    summary: str = Field(default="", max_length=16000)
    focus: str = Field(default="", max_length=4000)
    notice: str = Field(default="", max_length=8000)
    references: tuple[str, ...] = Field(default=(), max_length=10)
