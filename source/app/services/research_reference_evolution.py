"""v2 augments immutable v1 reference roots, retaining the original on failure."""

from sqlalchemy.exc import SQLAlchemyError

from app.schemas.research_reference_evolution import ResearchReferenceEvolutionView
from app.services.research_divergence_evolution import ResearchDivergenceEvolutionService
from app.services.research_reference import ResearchReferenceService


class ResearchReferenceEvolutionService(ResearchReferenceService):
    async def read(self, *, asset, product):
        base = await super().read(asset=asset, product=product)
        evolution, errors = None, set(base.errors)
        if base.divergences is not None:
            try:
                evolution = await ResearchDivergenceEvolutionService(
                    self.workbench.publications, clock=lambda: base.data.generated_at
                ).read(
                    asset=asset,
                    product=product,
                    as_of=base.data.generated_at,
                    four_hour_snapshot_id=base.divergences.four_hour.snapshot_id,
                    day_snapshot_id=base.divergences.day_snapshot_id,
                    _verified_current=base.divergences,
                )
                if evolution.current != base.divergences:
                    raise ValueError("research_reference_evolution_current_changed")
                errors.update(evolution.errors)
            except (SQLAlchemyError, ValueError, TypeError, OSError):
                evolution = None
                errors.add("research_reference_evolution_unreadable")
        status = base.status
        if base.divergences is not None and (evolution is None or errors):
            status = "partial"
        return ResearchReferenceEvolutionView.model_validate(
            {
                **base.model_dump(mode="python"),
                "schema_version": "research-reference-divergence-v2",
                "status": status,
                "divergence_evolution": evolution,
                "errors": tuple(sorted(errors)),
            }
        )
