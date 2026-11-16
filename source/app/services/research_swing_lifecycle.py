"""Causal fixed-LH/HL references; no named patterns, trend vote or trade permission.

A protected anchor never moves. Older unbreached references are not necessarily
current trends. The break candle cannot confirm its own retest. Logical clocks
do not establish historical publication. No default consumer uses this module.
"""

import re
from bisect import bisect_left, bisect_right, insort
from collections import defaultdict

from app.schemas.research import ResearchCandle, ResearchHistory
from app.schemas.research_swing_lifecycle import (
    RejectedSwingProof,
    SwingLifecycleFrame,
    SwingLifecycleRules,
    SwingReference,
    SwingReferenceEvent,
    SwingReferenceRevision,
    digest,
    first_breach,
    lifecycle_frame_id,
    proof_id,
    reference_id,
    revision_id,
    sequence_parts,
)
from app.services.research_swing import (
    CausalSwingEngine,
    _bar_payload,
    _check_precision,
    _milliseconds,
)
from app.services.research_swing_continuation import advance_swing_checkpoint


class _PriceIndex:
    """Visit only keys crossed by the bar or its gap from the previous close."""

    def __init__(self):
        self.prices = []
        self.buckets = {}

    def add(self, price, model_id):
        if price not in self.buckets:
            insort(self.prices, price)
            self.buckets[price] = set()
        self.buckets[price].add(model_id)

    def remove(self, price, model_id):
        bucket = self.buckets[price]
        bucket.remove(model_id)
        if not bucket:
            del self.buckets[price]
            self.prices.pop(bisect_left(self.prices, price))

    def between(self, low, high):
        first, last = bisect_left(self.prices, low), bisect_right(self.prices, high)
        return sorted(
            model_id for price in self.prices[first:last] for model_id in self.buckets[price]
        )


def _break_side(direction, close, price):
    return close < price if direction == "up" else close > price


def _original_side(direction, close, price):
    return close > price if direction == "up" else close < price


class _ReferenceLedger:
    """Pure lifecycle reducer, also replayable from confirmed source anchors.

    Replaying does not recompute ATR or fit source swings. It checks completeness
    too: deleting a transient break/reclaim cannot restore an unbreached state.
    """

    def __init__(self, series, lineage_id):
        self.series, self.lineage_id = series, lineage_id
        self.models = {}
        self.events = []
        self.rejections = []
        self.candles = []
        self.closes = []
        self.proofs = set()
        self.index = _PriceIndex()
        self.observation_checks = 0  # Diagnostic only; excluded from evidence identity.

    def append(self, bar, proofs):
        previous = self.closes[-1] if self.closes else None
        self.candles.append(bar)
        self.closes.append(bar.close)
        low = min(bar.low, previous) if previous is not None else bar.low
        high = max(bar.high, previous) if previous is not None else bar.high
        for identity in self.index.between(low, high):
            self.observation_checks += 1
            self._observe(self.models[identity], bar, previous)
        for degree, anchors in proofs:
            self._proof(degree, anchors, bar, previous)

    def _event(self, model, kind, bar, previous):
        payload = dict(
            model_id=model.model_id,
            revision_id=model.revisions[-1].revision_id,
            kind=kind,
            close_ms=bar.ts_open + self.series.duration_ms,
            candle=bar.model_dump(mode="json"),
            previous_close=str(previous) if previous is not None else None,
            bar_input_hash=digest(_bar_payload(bar)),
        )
        self.events.append(
            SwingReferenceEvent(event_id="swing-reference-event:" + digest(payload), **payload)
        )

    def _observe(self, model, bar, previous):
        price, direction = model.protected_price, model.direction
        at = bar.ts_open + self.series.duration_ms
        touches = bar.low <= price <= bar.high
        if model.phase == "unbreached":
            if _break_side(direction, bar.close, price):
                self._event(model, "closed_break", bar, previous)
                model = model.model_copy(update={"phase": "closed_break", "break_close_ms": at})
            elif touches:
                if model.first_touch_close_ms is None:
                    self._event(model, "boundary_touch", bar, previous)
                    model = model.model_copy(update={"first_touch_close_ms": at})
                wick = bar.low < price if direction == "up" else bar.high > price
                if wick and model.first_wick_close_ms is None:
                    self._event(model, "wick_cross", bar, previous)
                    model = model.model_copy(update={"first_wick_close_ms": at})
        elif _original_side(direction, bar.close, price):
            kind = "retest_lost" if model.phase == "retest_held" else "break_reclaimed"
            self._event(model, kind, bar, previous)
            model = model.model_copy(update={"phase": "reclaimed", "reclaimed_close_ms": at})
            self.index.remove(price, model.model_id)
        elif model.phase in {"closed_break", "retest_pending"}:
            if model.phase == "closed_break" and touches:
                self._event(model, "retest_touch", bar, previous)
                model = model.model_copy(
                    update={"phase": "retest_pending", "retest_touch_close_ms": at}
                )
            if model.phase == "retest_pending" and _break_side(direction, bar.close, price):
                self._event(model, "retest_held", bar, previous)
                model = model.model_copy(
                    update={"phase": "retest_held", "retest_held_close_ms": at}
                )
        self.models[model.model_id] = model

    def _proof(self, degree, anchors, bar, previous):
        parts = sequence_parts(anchors)
        if parts is None:
            return
        direction, key, continuation = parts
        identities = tuple(a.anchor_id for a in anchors)
        proof = proof_id(self.lineage_id, degree, identities)
        if proof in self.proofs:
            return
        self.proofs.add(proof)
        at = bar.ts_open + self.series.duration_ms
        breached = first_breach(
            self.closes, self.candles[0].ts_open, self.series.duration_ms, key, direction, at
        )
        if breached is not None:
            self.rejections.append(
                RejectedSwingProof(
                    proof_id=proof,
                    degree=degree,
                    direction=direction,
                    anchor_ids=identities,
                    protected_anchor_id=key.anchor_id,
                    observed_close_ms=at,
                    first_breach_close_ms=breached,
                )
            )
            return
        identity = reference_id(self.lineage_id, self.series.key, degree, direction, key.anchor_id)
        old = self.models.get(identity)
        if old and old.phase != "unbreached":
            raise ValueError("swing_reference_prebreak_invariant_invalid")
        number = len(old.revisions) + 1 if old else 1
        revision = SwingReferenceRevision(
            revision_id=revision_id(identity, number, identities, at),
            number=number,
            anchor_ids=identities,
            observed_close_ms=at,
            continuation_anchor_id=continuation.anchor_id,
            continuation_price=continuation.point.price,
            first_open_ms=anchors[0].point.open_ms,
            last_open_ms=anchors[-1].point.open_ms,
            range_low=min(a.point.price for a in anchors),
            range_high=max(a.point.price for a in anchors),
        )
        if old:
            model = old.model_copy(update={"revisions": old.revisions + (revision,)})
        else:
            model = SwingReference(
                model_id=identity,
                degree=degree,
                direction=direction,
                protected_anchor_id=key.anchor_id,
                protected_price=key.point.price,
                formed_close_ms=at,
                first_open_ms=revision.first_open_ms,
                revisions=(revision,),
                phase="unbreached",
            )
            self.index.add(model.protected_price, identity)
        self.models[identity] = model
        self._event(model, "refined" if old else "formed", bar, previous)


class CausalSwingLifecycleEngine:
    def __init__(self, series, *, lineage_id):
        if not isinstance(lineage_id, str) or re.fullmatch(r"[0-9a-f]{64}", lineage_id) is None:
            raise ValueError("swing_reference_lineage_invalid")
        self.source = CausalSwingEngine(series)
        self.lineage_id = lineage_id
        self.rules = SwingLifecycleRules()
        self._ledger = _ReferenceLedger(self.source.series, lineage_id)

    @property
    def observation_checks(self):
        return self._ledger.observation_checks

    def append(self, candle):
        bar = ResearchCandle.model_validate(
            _bar_payload(ResearchCandle.model_validate(dict(candle)))
        )
        counts = [len(layer.anchors) for layer in self.source.layers]
        self.source.append(bar)  # Validate input before mutating lifecycle state.
        proofs = [
            (layer.degree, layer.anchors[-4:])
            for count, layer in zip(counts, self.source.layers, strict=True)
            if len(layer.anchors) > count
        ]
        self._ledger.append(bar, proofs)

    def frame(self, **clocks):
        source = self.source.checkpoint(**clocks)
        ledger = self._ledger
        payload = dict(
            schema_version="swing-reference-frame-v1",
            rules=self.rules.model_dump(mode="json"),
            frame_id="swing-reference-frame:" + "0" * 64,
            lineage_id=self.lineage_id,
            source_checkpoint=source.model_dump(mode="json"),
            candles=[bar.model_dump(mode="json") for bar in ledger.candles],
            references=[model.model_dump(mode="json") for model in ledger.models.values()],
            events=[event.model_dump(mode="json") for event in ledger.events],
            rejected_proofs=[proof.model_dump(mode="json") for proof in ledger.rejections],
            knowledge_basis="logical_reconstruction_not_past_publication",
            interpretation="reference_lifecycles_not_named_patterns_or_direction_votes",
        )
        payload["frame_id"] = lifecycle_frame_id(payload)
        result = SwingLifecycleFrame.model_validate(payload)
        _restore_ledger(result)
        return result

    @classmethod
    def restore(cls, frame):
        frame = SwingLifecycleFrame.model_validate(frame.model_dump())
        ledger = _restore_ledger(frame)
        engine = cls(frame.source_checkpoint.context.series, lineage_id=frame.lineage_id)
        engine.source = CausalSwingEngine.restore(frame.source_checkpoint)
        engine._ledger = ledger
        return engine


def analyze_swing_lifecycles(history, *, lineage_id, as_of, reconstructed_at):
    history = ResearchHistory.model_validate(history.model_dump())
    as_of, reconstructed_at = (
        ResearchHistory.aware_utc(as_of),
        ResearchHistory.aware_utc(reconstructed_at),
    )
    if not history.received_at <= as_of <= reconstructed_at:
        raise ValueError("swing_reference_known_time_invalid")
    engine = CausalSwingLifecycleEngine(history.series, lineage_id=lineage_id)
    forming = False
    for bar in history.candles:
        if not bar.closed:
            forming = True
            continue
        if forming or bar.ts_open + history.series.duration_ms > _milliseconds(as_of):
            raise ValueError("swing_reference_unclosed_or_future_input")
        engine.append(bar)
    return engine.frame(
        source_url=history.source_url,
        source_available_at=history.received_at,
        as_of=as_of,
        reconstructed_at=reconstructed_at,
    )


def advance_swing_lifecycles(frame, history, *, as_of, reconstructed_at):
    # Existing continuation owns scope, full-overlap, clock and gap validation.
    result = advance_swing_checkpoint(
        frame.source_checkpoint, history, as_of=as_of, reconstructed_at=reconstructed_at
    )
    engine = CausalSwingLifecycleEngine.restore(frame)
    for bar in history.candles:
        if bar.closed and bar.ts_open > frame.source_checkpoint.context.last_open_ms:
            engine.append(bar)
    updated = engine.frame(
        source_url=history.source_url,
        source_available_at=history.received_at,
        as_of=as_of,
        reconstructed_at=reconstructed_at,
    )
    if updated.source_checkpoint != result.checkpoint:
        raise ValueError("swing_reference_source_continuation_mismatch")
    return updated


def _restore_ledger(frame):
    """Check all canonical bars and replay lifecycles from known source anchors.

    No source reads, fitting, DB writes or publication clocks are invented.
    Full bars are intentional: close-only data cannot prove an unbreached key
    against a source OHLCV hash. This is not a compact read-path operation.
    """
    source = frame.source_checkpoint
    CausalSwingEngine.restore(source)
    context = source.context
    proofs = defaultdict(list)
    for layer in source.layers:
        for index, anchor in enumerate(layer.anchors):
            if index >= 3:
                proofs[anchor.confirmed_close_ms].append(
                    (layer.degree, layer.anchors[index - 3 : index + 1])
                )
    ledger = _ReferenceLedger(context.series, frame.lineage_id)
    duration, origin = context.series.duration_ms, context.origin_open_ms
    for index, bar in enumerate(frame.candles):
        _check_precision(bar)
        if (
            not bar.closed
            or bar.ts_open != origin + index * duration
            or digest(_bar_payload(bar)) != source.bar_hashes[index]
            or bar.model_dump(mode="json") != _bar_payload(bar)
        ):
            raise ValueError("swing_reference_source_tape_invalid")
        ledger.append(bar, proofs.get(bar.ts_open + duration, ()))
    if (
        tuple(ledger.models.values()) != frame.references
        or tuple(ledger.events) != frame.events
        or tuple(ledger.rejections) != frame.rejected_proofs
    ):
        raise ValueError("swing_reference_ledger_replay_mismatch")
    return ledger
