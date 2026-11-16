"""Versioned Chinese common-pair interpretation without execution authority."""

from typing import Literal

from pydantic import Field

from app.schemas.research import ResearchModel


class ParticipationPairReading(ResearchModel):
    pairId: str = Field(pattern=r"^research-participation-pair:[0-9a-f]{64}$")
    label: str = Field(max_length=64)
    anchorText: str = Field(max_length=1500)
    lifecycleText: str = Field(max_length=1500)
    obvText: str = Field(max_length=1500)
    spotText: str = Field(max_length=1500)
    swapText: str = Field(max_length=1500)
    oiText: str = Field(max_length=2000)
    clockText: str = Field(max_length=1500)


class ParticipationPeriodReading(ResearchModel):
    status: Literal["unknown", "observed", "last_known"]
    snapshotId: str | None = Field(default=None, pattern=r"^research-price:[0-9a-f]{64}$")
    focus: str = Field(max_length=1500)
    pairs: tuple[ParticipationPairReading, ...] = Field(max_length=2)
    noteText: str = Field(max_length=1500)
    references: tuple[str, ...] = Field(max_length=11)


class ResearchParticipationReading(ResearchModel):
    version: Literal["research-participation-reading-v1"] = "research-participation-reading-v1"
    fourHour: ParticipationPeriodReading
    daily: ParticipationPeriodReading
    sourceText: str = Field(max_length=4000)
    noteText: str = Field(max_length=1500)
    summary: str = Field(max_length=16000)
    focus: str = Field(max_length=1500)
    references: tuple[str, ...] = Field(max_length=11)
