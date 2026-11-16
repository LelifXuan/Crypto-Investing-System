"""Explicit v2 reference contract; v1 continues to use the frozen v23 reader."""

from typing import Literal

from pydantic import Field, model_validator

from app.schemas.research_divergence_evolution import ResearchDivergenceEvolution
from app.schemas.research_reference import ResearchReferenceView


class ResearchReferenceEvolutionView(ResearchReferenceView):
    schema_version: Literal["research-reference-divergence-v2"] = "research-reference-divergence-v2"
    reading_version: Literal["research-reading-v24"] = "research-reading-v24"
    divergence_evolution: ResearchDivergenceEvolution | None = None
    errors: tuple[str, ...] = Field(default=(), max_length=12)

    @model_validator(mode="after")
    def evolution_identity(self):
        value = self.divergence_evolution
        if value is not None and (
            value.current != self.divergences
            or (value.asset, value.product, value.as_of)
            != (self.asset, self.product, self.data.generated_at)
        ):
            raise ValueError("research_reference_evolution_scope_invalid")
        return self
