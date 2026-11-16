"""One published structural contract over confirmed swings, keys and envelopes."""

from typing import Generic, Literal, TypeVar

from pydantic import Field, model_validator

from app.schemas.research import ResearchModel, ResearchSeries
from app.schemas.research_envelope import EnvelopeModel, EnvelopeRelation, EnvelopeRules
from app.schemas.research_swing import ResearchSwingContext, SwingDegree
from app.schemas.research_swing_checkpoint import SwingCheckpointArray
from app.schemas.research_swing_lifecycle import SwingLifecycleRules, SwingReference

StructureArrayKind = Literal[
    "candles",
    "references",
    "reference_events",
    "rejected_proofs",
    "models",
    "envelope_events",
    "rejected_seeds",
    "seed_assignments",
    "relations",
]
STRUCTURE_ARRAYS = (
    "candles",
    "references",
    "reference_events",
    "rejected_proofs",
    "models",
    "envelope_events",
    "rejected_seeds",
    "seed_assignments",
    "relations",
)
T = TypeVar("T")


class StructureChunk(ResearchModel, Generic[T]):
    schema_version: Literal["research-structure-chunk-v1"] = "research-structure-chunk-v1"
    series: ResearchSeries
    lineage_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    kind: StructureArrayKind
    index: int = Field(ge=0, strict=True)
    records: tuple[T, ...] = Field(min_length=1, max_length=64)


class StructureArchiveRoot(ResearchModel):
    schema_version: Literal["research-structure-root-v1"] = "research-structure-root-v1"
    source: ResearchSwingContext
    checkpoint_document: str = Field(pattern=r"^[0-9a-f]{64}$")
    lineage_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    lifecycle_frame_id: str = Field(pattern=r"^swing-reference-frame:[0-9a-f]{64}$")
    envelope_frame_id: str = Field(pattern=r"^envelope-frame:[0-9a-f]{64}$")
    lifecycle_rules: SwingLifecycleRules
    envelope_rules: EnvelopeRules
    arrays: dict[StructureArrayKind, SwingCheckpointArray]

    @model_validator(mode="after")
    def array_shape(self):
        if set(self.arrays) != set(STRUCTURE_ARRAYS) or (
            self.arrays["candles"].records != self.source.closed_bars
        ):
            raise ValueError("structure_archive_arrays_invalid")
        return self


class PublishedReferenceScope(ResearchModel):
    degree: SwingDegree
    sequence_anchor_ids: tuple[str, ...] = Field(max_length=4)
    sequence_direction: Literal["up", "down"] | None
    sequence_reference: SwingReference | None
    latest_up_reference: SwingReference | None
    latest_down_reference: SwingReference | None


class PublishedStructureEvidence(ResearchModel):
    version: Literal["published-structure-evidence-v1"] = "published-structure-evidence-v1"
    archive_document: str = Field(pattern=r"^[0-9a-f]{64}$")
    lifecycle_frame_id: str = Field(pattern=r"^swing-reference-frame:[0-9a-f]{64}$")
    envelope_frame_id: str = Field(pattern=r"^envelope-frame:[0-9a-f]{64}$")
    lifecycle_rules: SwingLifecycleRules
    envelope_rules: EnvelopeRules
    reference_scopes: tuple[
        PublishedReferenceScope, PublishedReferenceScope, PublishedReferenceScope
    ]
    models: tuple[EnvelopeModel, ...]
    relations: tuple[EnvelopeRelation, ...]
    interpretation: Literal["structural_observations_not_trade_permission"] = (
        "structural_observations_not_trade_permission"
    )

    @model_validator(mode="after")
    def compact_scope(self):
        if tuple(scope.degree for scope in self.reference_scopes) != (
            "local",
            "intermediate",
            "major",
        ):
            raise ValueError("structure_publication_scopes_invalid")
        ids = {m.model_id for m in self.models}
        if (
            len(ids) != len(self.models)
            or any(
                m.phase not in {"valid", "closed_break", "retest_pending", "retest_held"}
                for m in self.models
            )
            or any(r.left_id not in ids or r.right_id not in ids for r in self.relations)
        ):
            raise ValueError("structure_publication_current_models_invalid")
        for scope in self.reference_scopes:
            if len(set(scope.sequence_anchor_ids)) != len(scope.sequence_anchor_ids) or (
                scope.sequence_direction is not None and len(scope.sequence_anchor_ids) != 4
            ):
                raise ValueError("structure_publication_sequence_invalid")
            for ref in (
                scope.sequence_reference,
                scope.latest_up_reference,
                scope.latest_down_reference,
            ):
                if ref is not None and ref.degree != scope.degree:
                    raise ValueError("structure_publication_reference_degree_invalid")
            if (
                scope.sequence_reference is not None
                and scope.sequence_reference.direction != scope.sequence_direction
            ):
                raise ValueError("structure_publication_reference_direction_invalid")
        if len(self.model_dump_json().encode()) > 1024 * 1024:
            raise ValueError("structure_publication_compact_budget_exceeded")
        return self
