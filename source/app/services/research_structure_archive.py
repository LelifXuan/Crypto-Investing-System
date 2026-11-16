"""Domain-validated structural archives and their compact, source-bound projection."""

from app.schemas.research_structure_publication import (
    PublishedReferenceScope,
    PublishedStructureEvidence,
)
from app.schemas.research_swing_lifecycle import reference_id, sequence_parts
from app.services.research_envelope import restore_envelope_frame


def compact_structure(lifecycle, envelope, document):
    refs = {model.model_id: model for model in lifecycle.references}
    scopes = []
    for layer in lifecycle.source_checkpoint.layers:
        latest = layer.anchors[-4:]
        parts = sequence_parts(latest)
        current = None
        if parts is not None:
            direction, key, _ = parts
            current = refs.get(
                reference_id(
                    lifecycle.lineage_id,
                    envelope.source.series.key,
                    layer.degree,
                    direction,
                    key.anchor_id,
                )
            )
        scopes.append(
            PublishedReferenceScope(
                degree=layer.degree,
                sequence_anchor_ids=tuple(a.anchor_id for a in latest),
                sequence_direction=parts[0] if parts else None,
                sequence_reference=current,
                latest_up_reference=next(
                    (
                        r
                        for r in reversed(lifecycle.references)
                        if r.degree == layer.degree and r.direction == "up"
                    ),
                    None,
                ),
                latest_down_reference=next(
                    (
                        r
                        for r in reversed(lifecycle.references)
                        if r.degree == layer.degree and r.direction == "down"
                    ),
                    None,
                ),
            )
        )
    return PublishedStructureEvidence(
        archive_document=document,
        lifecycle_frame_id=lifecycle.frame_id,
        envelope_frame_id=envelope.frame_id,
        lifecycle_rules=lifecycle.rules,
        envelope_rules=envelope.rules,
        reference_scopes=tuple(scopes),
        models=tuple(
            m
            for m in envelope.models
            if m.phase in {"valid", "closed_break", "retest_pending", "retest_held"}
        ),
        relations=envelope.relations,
    )


def save_structure_archive(store, lifecycle, envelope):
    restore_envelope_frame(envelope, lifecycle)
    return store.put(lifecycle, envelope)


def load_structure_archive(store, document, *, checkpoint_document=None):
    lifecycle, envelope = store.get(document, expected_checkpoint_document=checkpoint_document)
    restore_envelope_frame(envelope, lifecycle)
    return lifecycle, envelope


def validate_structure_archive(publication, lifecycle, envelope):
    from app.schemas.research_swing_publication import validate_swing_checkpoint

    validate_swing_checkpoint(publication, lifecycle.source_checkpoint)
    if (
        publication.structure is None
        or lifecycle.lineage_id != publication.lineage_id
        or (
            publication.structure
            != compact_structure(lifecycle, envelope, publication.structure.archive_document)
        )
    ):
        raise ValueError("structure_archive_publication_mismatch")
