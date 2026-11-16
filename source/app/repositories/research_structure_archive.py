"""Root-last immutable chunks for a complete structural research publication.

The same logical budget covers source checkpoint and all structural arrays.
Only the publisher's committed root is a live reference. Failed admission cannot
replace an old root; unreferenced immutable chunks are reusable on retry.
"""

from app.repositories.research_swing_checkpoints import SwingCheckpointStore
from app.schemas.research import ResearchCandle
from app.schemas.research_envelope import (
    EnvelopeEvent,
    EnvelopeFrame,
    EnvelopeModel,
    EnvelopeRelation,
    EnvelopeSeedAssignment,
    RejectedEnvelopeSeed,
)
from app.schemas.research_structure_publication import StructureArchiveRoot, StructureChunk
from app.schemas.research_swing_checkpoint import CHUNK_RECORDS, SwingCheckpointArray
from app.schemas.research_swing_lifecycle import (
    RejectedSwingProof,
    SwingLifecycleFrame,
    SwingReference,
    SwingReferenceEvent,
)

ARRAY_TYPES = {
    "candles": ResearchCandle,
    "references": SwingReference,
    "reference_events": SwingReferenceEvent,
    "rejected_proofs": RejectedSwingProof,
    "models": EnvelopeModel,
    "envelope_events": EnvelopeEvent,
    "rejected_seeds": RejectedEnvelopeSeed,
    "seed_assignments": EnvelopeSeedAssignment,
    "relations": EnvelopeRelation,
}


class _BudgetDocuments:
    def __init__(self, documents, maximum):
        self.documents, self.maximum, self.used = documents, maximum, 0

    def _consume(self, size):
        self.used += size
        if self.used > self.maximum:
            raise ValueError("structure_archive_restore_budget_exceeded")

    def put(self, content):
        self._consume(len(content))
        return self.documents.put(content)

    def get(self, identity):
        content = self.documents.get(identity)
        self._consume(len(content))
        return content


class StructureArchiveStore:
    def __init__(self, documents, *, max_restore_bytes=64 * 1024 * 1024):
        if type(max_restore_bytes) is not int or max_restore_bytes <= 0:
            raise ValueError("structure_archive_budget_invalid")
        self.documents, self.max_restore_bytes = documents, max_restore_bytes

    def put(self, lifecycle, envelope):
        lifecycle = SwingLifecycleFrame.model_validate(lifecycle.model_dump())
        envelope = EnvelopeFrame.model_validate(envelope.model_dump())
        if envelope.source_frame_id != lifecycle.frame_id or (
            envelope.source != lifecycle.source_checkpoint.context
            or envelope.lineage_id != lifecycle.lineage_id
        ):
            raise ValueError("structure_archive_frame_scope_mismatch")
        target = _BudgetDocuments(self.documents, self.max_restore_bytes)
        checkpoint_document = SwingCheckpointStore(
            target, max_restore_bytes=self.max_restore_bytes
        ).put(lifecycle.source_checkpoint)
        arrays = {}
        for kind, record_type in ARRAY_TYPES.items():
            owner, name = (
                (envelope, kind)
                if kind in {"models", "relations", "rejected_seeds", "seed_assignments"}
                else (
                    (envelope, "events")
                    if kind == "envelope_events"
                    else (lifecycle, "events")
                    if kind == "reference_events"
                    else (lifecycle, kind)
                )
            )
            records = getattr(owner, name)
            documents = []
            for start in range(0, len(records), CHUNK_RECORDS):
                chunk = StructureChunk[record_type](
                    series=envelope.source.series,
                    lineage_id=lifecycle.lineage_id,
                    kind=kind,
                    index=start // CHUNK_RECORDS,
                    records=records[start : start + CHUNK_RECORDS],
                )
                documents.append(target.put(chunk.model_dump_json().encode()))
            arrays[kind] = SwingCheckpointArray(records=len(records), documents=tuple(documents))
        root = StructureArchiveRoot(
            source=lifecycle.source_checkpoint.context,
            checkpoint_document=checkpoint_document,
            lineage_id=lifecycle.lineage_id,
            lifecycle_frame_id=lifecycle.frame_id,
            envelope_frame_id=envelope.frame_id,
            lifecycle_rules=lifecycle.rules,
            envelope_rules=envelope.rules,
            arrays=arrays,
        )
        return target.put(root.model_dump_json().encode())

    def get(self, identity, *, expected_checkpoint_document=None):
        source = _BudgetDocuments(self.documents, self.max_restore_bytes)
        root = StructureArchiveRoot.model_validate_json(source.get(identity))
        if (
            expected_checkpoint_document is not None
            and root.checkpoint_document != expected_checkpoint_document
        ):
            raise ValueError("structure_archive_checkpoint_binding_invalid")
        checkpoint = SwingCheckpointStore(source, max_restore_bytes=self.max_restore_bytes).get(
            root.checkpoint_document
        )
        if checkpoint.context != root.source:
            raise ValueError("structure_archive_checkpoint_scope_mismatch")
        arrays = {}
        for kind, record_type in ARRAY_TYPES.items():
            records = []
            reference = root.arrays[kind]
            for index, document in enumerate(reference.documents):
                leaf = StructureChunk[record_type].model_validate_json(source.get(document))
                if (
                    leaf.series != root.source.series
                    or leaf.lineage_id != root.lineage_id
                    or leaf.kind != kind
                    or leaf.index != index
                    or len(leaf.records) != min(CHUNK_RECORDS, reference.records - len(records))
                ):
                    raise ValueError("structure_archive_leaf_identity_invalid")
                records.extend(leaf.records)
            arrays[kind] = tuple(records)
        lifecycle = SwingLifecycleFrame(
            rules=root.lifecycle_rules,
            frame_id=root.lifecycle_frame_id,
            lineage_id=root.lineage_id,
            source_checkpoint=checkpoint,
            candles=arrays["candles"],
            references=arrays["references"],
            events=arrays["reference_events"],
            rejected_proofs=arrays["rejected_proofs"],
        )
        envelope = EnvelopeFrame(
            rules=root.envelope_rules,
            frame_id=root.envelope_frame_id,
            source_frame_id=lifecycle.frame_id,
            source=root.source,
            lineage_id=root.lineage_id,
            models=arrays["models"],
            events=arrays["envelope_events"],
            rejected_seeds=arrays["rejected_seeds"],
            seed_assignments=arrays["seed_assignments"],
            relations=arrays["relations"],
        )
        return lifecycle, envelope
