"""Small display projection of verified model comparisons, not a direction vote."""

from typing import Annotated, Literal

from pydantic import Field, model_validator

from app.schemas.research import ResearchModel


class ModelPeriodReading(ResearchModel):
    status: Literal["unknown", "observed"]
    kind: str = Field(min_length=1, max_length=64)
    priceEvent: str = Field(min_length=1, max_length=64)
    summary: str = Field(max_length=1000)
    references: tuple[Annotated[str, Field(pattern=r"^research-price:[0-9a-f]{64}$")], ...] = Field(
        max_length=2
    )

    @model_validator(mode="after")
    def unknown(self):
        if self.status == "unknown" and (
            self.kind != "not_compared"
            or self.priceEvent != "none"
            or self.summary != "—"
            or self.references
        ):
            raise ValueError("research_model_unknown_projection_invalid")
        return self


class ResearchModelContext(ResearchModel):
    version: Literal["research-classic-model-context-v1"] = "research-classic-model-context-v1"
    fourHour: ModelPeriodReading
    daily: ModelPeriodReading
    summary: str = Field(max_length=3000)
    notice: str = Field(max_length=1500)
