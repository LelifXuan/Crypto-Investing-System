"""Immutable leaf chunks and a root published last, over the existing byte store.

No mutable head, network, DB writes or garbage collection. If admission fails,
the previous root stays readable; already admitted unreferenced chunks can be
reused on retry. A trusted root reference supplies integrity, not authentication
of an arbitrary caller-provided checkpoint or its historical publication time.
"""

from app.repositories.research_documents import ResearchDocumentStore
from app.schemas.research_swing import AmbiguousSwingBar, SwingAnchor, SwingTransition
from app.schemas.research_swing_checkpoint import (
    CHUNK_RECORDS,
    CheckpointDigest,
    SwingCheckpointArray,
    SwingCheckpointChunk,
    SwingCheckpointRoot,
    SwingRestartLayer,
    SwingRestartState,
    SwingStoredLayer,
)


class SwingCheckpointStore:
    def __init__(self, documents: ResearchDocumentStore, *, max_restore_bytes=64 * 1024 * 1024):
        if type(max_restore_bytes) is not int or max_restore_bytes <= 0:
            raise ValueError("swing_checkpoint_budget_invalid")
        self.documents = documents
        self.max_restore_bytes = max_restore_bytes

    def put(self, checkpoint: SwingRestartState) -> str:
        # Domain validation belongs to the continuation service. This boundary
        # enforces DTO/chunk integrity, budgets and root-last admission.
        checkpoint = SwingRestartState.model_validate(checkpoint.model_dump())
        context = checkpoint.context
        used = 0

        def put_array(records, kind, record_type, degree=None):
            nonlocal used
            identities = []
            for start in range(0, len(records), CHUNK_RECORDS):
                leaf = SwingCheckpointChunk[record_type](
                    series=context.series,
                    kind=kind,
                    degree=degree,
                    index=start // CHUNK_RECORDS,
                    records=records[start : start + CHUNK_RECORDS],
                )
                content = leaf.model_dump_json().encode()
                used += len(content)
                if used > self.max_restore_bytes:
                    raise ValueError("swing_checkpoint_restore_budget_exceeded")
                identities.append(self.documents.put(content))
            return SwingCheckpointArray(records=len(records), documents=tuple(identities))

        root = SwingCheckpointRoot(
            context=context,
            buffer=checkpoint.buffer,
            atr=checkpoint.atr,
            seed_true_ranges=checkpoint.seed_true_ranges,
            layers=tuple(
                SwingStoredLayer(
                    degree=layer.degree,
                    atr_multiple=layer.atr_multiple,
                    minimum_reversal_ratio=layer.minimum_reversal_ratio,
                    state=layer.state,
                    candidate=layer.candidate,
                    anchors=put_array(layer.anchors, "anchors", SwingAnchor, layer.degree),
                )
                for layer in checkpoint.layers
            ),
            transitions=put_array(checkpoint.transitions, "transitions", SwingTransition),
            ambiguous_bars=put_array(
                checkpoint.ambiguous_bars, "ambiguous_bars", AmbiguousSwingBar
            ),
            bar_hashes=put_array(checkpoint.bar_hashes, "bar_hashes", CheckpointDigest),
        )
        content = root.model_dump_json().encode()
        if used + len(content) > self.max_restore_bytes:
            raise ValueError("swing_checkpoint_restore_budget_exceeded")
        return self.documents.put(content)

    def get(self, identity: str) -> SwingRestartState:
        used = 0

        def read(document):
            nonlocal used
            content = self.documents.get(document)
            used += len(content)
            if used > self.max_restore_bytes:
                raise ValueError("swing_checkpoint_restore_budget_exceeded")
            return content

        root = SwingCheckpointRoot.model_validate_json(read(identity))

        def get_array(reference, kind, record_type, degree=None):
            records = []
            for index, document in enumerate(reference.documents):
                leaf = SwingCheckpointChunk[record_type].model_validate_json(read(document))
                if (
                    leaf.series != root.context.series
                    or leaf.rules_version != root.context.rules.version
                    or leaf.kind != kind
                    or leaf.degree != degree
                    or leaf.index != index
                    or len(leaf.records) != min(CHUNK_RECORDS, reference.records - len(records))
                ):
                    raise ValueError("swing_checkpoint_leaf_identity_invalid")
                records.extend(leaf.records)
            return tuple(records)

        checkpoint = SwingRestartState(
            context=root.context,
            buffer=root.buffer,
            atr=root.atr,
            seed_true_ranges=root.seed_true_ranges,
            layers=tuple(
                SwingRestartLayer(
                    degree=layer.degree,
                    atr_multiple=layer.atr_multiple,
                    minimum_reversal_ratio=layer.minimum_reversal_ratio,
                    state=layer.state,
                    candidate=layer.candidate,
                    anchors=get_array(layer.anchors, "anchors", SwingAnchor, layer.degree),
                )
                for layer in root.layers
            ),
            transitions=get_array(root.transitions, "transitions", SwingTransition),
            ambiguous_bars=get_array(root.ambiguous_bars, "ambiguous_bars", AmbiguousSwingBar),
            bar_hashes=get_array(root.bar_hashes, "bar_hashes", CheckpointDigest),
        )
        return checkpoint
