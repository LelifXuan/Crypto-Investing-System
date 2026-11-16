"""Small macro reading projection; no probability, portfolio or execution fields."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.research import ResearchHistory, ResearchModel

MacroReference = Annotated[
    str,
    Field(
        pattern=r"^(research|research-forecast|research-price|research-macro-import):[0-9a-f]{64}$|^research-attempt:[0-9a-f]{32}$"
    ),
]


class MacroEventReading(ResearchModel):
    release: Literal["cpi", "ppi"]
    referenceMonth: str | None
    scheduledAt: datetime | None
    classification: Literal[
        "unavailable",
        "actual_only",
        "forecast_only",
        "above_selected_forecasts",
        "below_selected_forecasts",
        "mixed_components",
        "in_line",
        "stale",
    ]
    availability: Literal["unknown", "observed", "last_known"]
    actualMetrics: tuple[str, ...] = Field(max_length=4)
    pairedMetrics: tuple[str, ...] = Field(max_length=4)
    fourHour: Literal["unknown", "up", "down", "flat"]
    daily: Literal["unknown", "up", "down", "flat"]
    fourHourWindow: Literal["unavailable", "not_yet_closed", "observed"]
    summary: str = Field(max_length=1500)
    details: str = Field(max_length=2500)
    references: tuple[MacroReference, ...] = Field(max_length=64)

    @field_validator("scheduledAt")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None

    @model_validator(mode="after")
    def scope(self):
        metrics = {
            f"us_{core}{self.release}_{period}"
            for core in ("", "core_")
            for period in ("mom", "yoy")
        }
        if (
            not set(self.pairedMetrics) <= set(self.actualMetrics) <= metrics
            or len(set(self.actualMetrics)) != len(self.actualMetrics)
            or len(set(self.pairedMetrics)) != len(self.pairedMetrics)
        ):
            raise ValueError("macro_reading_metric_set_invalid")
        return self


class ResearchMacroReleaseReading(ResearchModel):
    version: Literal["research-macro-release-reading-v1"] = "research-macro-release-reading-v1"
    status: Literal["unknown", "observed", "last_known"]
    changeKind: Literal[
        "not_compared",
        "same_cutoff",
        "coverage_changed",
        "same_evidence",
        "release_observation_changed",
        "release_input_revised",
        "expectation_observation_changed",
        "price_window_completed",
        "price_window_input_revised",
    ]
    events: tuple[MacroEventReading, ...] = Field(max_length=4)
    summary: str = Field(max_length=3000)
    details: str = Field(max_length=3000)
    references: tuple[MacroReference, ...] = Field(max_length=128)
