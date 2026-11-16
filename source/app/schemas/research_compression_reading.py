"""Versioned Chinese diagnostic output; no direction, probability or permission."""

from typing import Literal

from pydantic import Field

from app.schemas.research import ResearchModel


class CompressionPeriodReading(ResearchModel):
    status: Literal["unknown", "observed", "last_known"] = "unknown"
    snapshotId: str | None = Field(default=None, pattern=r"^research-price:[0-9a-f]{64}$")
    regime: Literal[
        "unknown", "low_range_and_volatility", "low_range_tr_not_low", "low_range_only", "other"
    ] = "unknown"
    widthText: str = Field(max_length=1500)
    volatilityText: str = Field(default="", max_length=2500)
    volumeText: str = Field(default="", max_length=2500)
    durationText: str = Field(default="", max_length=1500)
    episodeStatus: Literal["none", "unknown", "observed", "last_known"] = "none"
    episodeId: str | None = Field(
        default=None, pattern=r"^research-compression-episode:[0-9a-f]{64}$"
    )
    episodeText: str = Field(max_length=3000)
    focus: str = Field(max_length=1500)
    references: tuple[str, ...] = Field(default=(), max_length=3)


class ResearchCompressionReading(ResearchModel):
    version: Literal["research-compression-reading-v1"] = "research-compression-reading-v1"
    fourHour: CompressionPeriodReading
    daily: CompressionPeriodReading
    alignmentText: str = Field(max_length=1500)
    summary: str = Field(max_length=16000)
    focus: str = Field(max_length=1500)
    references: tuple[str, ...] = Field(default=(), max_length=6)
