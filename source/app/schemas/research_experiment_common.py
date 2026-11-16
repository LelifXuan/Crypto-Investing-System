"""Shared clocks/family identity without account or outcome units."""

from datetime import datetime
from typing import Literal

from pydantic import field_validator, model_validator

from app.schemas.research import ResearchHistory, ResearchModel

Family = Literal["price_breakout", "compression_breakout", "left_trial"]


class ExperimentWindow(ResearchModel):
    start: datetime
    end: datetime

    @field_validator("start", "end")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def interval(self):
        if self.start >= self.end:
            raise ValueError("experiment_window_must_be_nonempty")
        return self
