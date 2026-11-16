"""Causal collections of fixed envelope fits, replayed from verified swing input.

Never rank away an older surviving model or move a line to erase a break. A
forming six-touch geometry is not an activated trade. No default caller is
registered; publication and compact projections are separate responsibilities.
"""

from collections import defaultdict
from fractions import Fraction

from app.schemas.research_envelope import (
    EnvelopeEvent,
    EnvelopeFrame,
    EnvelopeModel,
    EnvelopeProjection,
    EnvelopeRules,
    EnvelopeSeedAssignment,
    ExactRatio,
    RejectedEnvelopeSeed,
    envelope_frame_id,
)
from app.schemas.research_swing_lifecycle import digest
from app.services.research_envelope_geometry import (
    band_touch,
    bounds,
    fit_seed,
    geometry_identity,
    usable,
)
from app.services.research_envelope_relations import envelope_relations
from app.services.research_swing import _bar_payload
from app.services.research_swing_lifecycle import CausalSwingLifecycleEngine

TERMINAL = {"reclaimed", "ended", "unverified"}


def _schedule(source, *, after=0):
    schedule = defaultdict(list)
    for layer in source.source_checkpoint.layers:
        for index, anchor in enumerate(layer.anchors):
            if anchor.confirmed_close_ms > after:
                schedule[anchor.confirmed_close_ms].append(
                    (layer.degree, anchor, layer.anchors[max(0, index - 5) : index + 1])
                )
    return schedule


class _EnvelopeLedger:
    def __init__(self, context, lineage):
        self.context, self.lineage = context, lineage
        self.models = {}
        self.events = []
        self.rejections = []
        self.assignments = []
        self.bars = []
        self._active = set()
        self._contacts = set()

    def _event(self, model, kind, bar, *, side=None, anchor=None):
        payload = dict(
            model_id=model.model_id,
            kind=kind,
            close_ms=bar.ts_open + self.context.series.duration_ms,
            bar_input_hash=digest(_bar_payload(bar)),
            side=side,
            anchor_id=anchor,
            boundary_price=ExactRatio.of(getattr(model, side).at(bar.ts_open)).model_dump(
                mode="json"
            )
            if side
            else None,
        )
        self.events.append(EnvelopeEvent(event_id="envelope-event:" + digest(payload), **payload))

    def append(self, bar, confirmations):
        self.bars.append(bar)
        for identity in sorted(self._active):
            self._observe(self.models[identity], bar)
        for degree, anchor, seed in confirmations:
            # Extend only with this model's own confirmed touches, not a fit
            # from another degree. Lines, tolerance and family never change.
            for identity in sorted(self._active):
                model = self.models[identity]
                line = model.upper if anchor.point.kind == "high" else model.lower
                if (
                    model.phase == "valid"
                    and model.degree == degree
                    and anchor.point.open_ms > model.last_touch_open_ms
                    and abs(Fraction(anchor.point.price) - line.at(anchor.point.open_ms))
                    <= model.tolerance.value()
                ):
                    model = model.model_copy(
                        update={
                            "touch_anchor_ids": model.touch_anchor_ids + (anchor.anchor_id,),
                            "last_touch_open_ms": anchor.point.open_ms,
                        }
                    )
                    self.models[identity] = model
                    self._event(model, "anchor_extended", bar, anchor=anchor.anchor_id)
            if len(seed) == 6:
                self._seed(degree, seed, bar)

    def _seed(self, degree, anchors, bar):
        ids = tuple(a.anchor_id for a in anchors)
        identity = digest(
            ["confirmed-envelope-six-v1", self.lineage, self.context.series.key, degree, ids]
        )
        first = (
            anchors[0].point.open_ms - self.context.origin_open_ms
        ) // self.context.series.duration_ms
        fit, reason, violation = fit_seed(
            anchors, self.bars[first:], self.context.series.duration_ms
        )
        if reason:
            self.rejections.append(
                RejectedEnvelopeSeed(
                    seed_id="envelope-seed:" + identity,
                    degree=degree,
                    anchor_ids=ids,
                    observed_close_ms=bar.ts_open + self.context.series.duration_ms,
                    reason=reason,
                    first_violation_close_ms=violation,
                )
            )
            return
        family, bias, upper, lower, tolerance, last_contact = fit
        geometry_id = geometry_identity(upper, lower)
        matching = [
            m for m in self.models.values() if m.degree == degree and m.geometry_id == geometry_id
        ]
        live = next((m for m in matching if m.phase == "valid"), None)
        if live is not None:
            if set(ids).issubset(live.touch_anchor_ids):
                self._assign(identity, degree, ids, live.model_id, bar)
            else:
                self.rejections.append(
                    RejectedEnvelopeSeed(
                        seed_id="envelope-seed:" + identity,
                        degree=degree,
                        anchor_ids=ids,
                        observed_close_ms=bar.ts_open + self.context.series.duration_ms,
                        reason="frozen_geometry_touch_mismatch",
                    )
                )
            return
        broken = next(
            (
                m
                for m in reversed(matching)
                if m.break_close_ms is not None and anchors[0].point.open_ms < m.break_close_ms
            ),
            None,
        )
        if broken is not None:
            self.rejections.append(
                RejectedEnvelopeSeed(
                    seed_id="envelope-seed:" + identity,
                    degree=degree,
                    anchor_ids=ids,
                    observed_close_ms=bar.ts_open + self.context.series.duration_ms,
                    reason="prior_episode_broken",
                    first_violation_close_ms=broken.break_close_ms,
                )
            )
            return
        fit_id = digest([geometry_id, family, tolerance.model_dump(mode="json")])
        model = EnvelopeModel(
            model_id="research-envelope:" + identity,
            fit_id=fit_id,
            geometry_id=geometry_id,
            family=family,
            degree=degree,
            seed_anchor_ids=ids,
            touch_anchor_ids=ids,
            upper=upper,
            lower=lower,
            tolerance=tolerance,
            slope_bias=bias,
            first_open_ms=anchors[0].point.open_ms,
            seed_last_open_ms=anchors[-1].point.open_ms,
            last_touch_open_ms=anchors[-1].point.open_ms,
            last_boundary_touch_open_ms=last_contact,
            projection_span_bars=(anchors[-1].point.open_ms - anchors[0].point.open_ms)
            // self.context.series.duration_ms
            + 1,
            formed_close_ms=bar.ts_open + self.context.series.duration_ms,
            phase="valid",
        )
        self.models[model.model_id] = model
        self._active.add(model.model_id)
        self._event(model, "formed", bar)
        self._assign(identity, degree, ids, model.model_id, bar)

    def _assign(self, identity, degree, ids, model_id, bar):
        self.assignments.append(
            EnvelopeSeedAssignment(
                seed_id="envelope-seed:" + identity,
                degree=degree,
                anchor_ids=ids,
                model_id=model_id,
                observed_close_ms=bar.ts_open + self.context.series.duration_ms,
            )
        )

    def _observe(self, model, bar):
        high, low, tol = bounds(model, bar.ts_open)
        duration = self.context.series.duration_ms
        at = bar.ts_open + duration
        verified_at = max(
            model.last_boundary_touch_open_ms,
            model.break_close_ms - duration if model.break_close_ms is not None else 0,
        )
        if not usable(high, low, tol):
            self._event(model, "geometry_ended", bar)
            model = model.model_copy(
                update={
                    "phase": "ended",
                    "ended_close_ms": at,
                    "end_reason": "boundary_bands_converged_or_nonpositive",
                }
            )
        elif bar.ts_open - verified_at > model.projection_span_bars * duration:
            self._event(model, "projection_unverified", bar)
            model = model.model_copy(
                update={
                    "phase": "unverified",
                    "unverified_close_ms": at,
                    "verification_gap": "no_boundary_contact_within_seed_span",
                }
            )
        elif model.phase == "valid":
            side = "upper" if bar.close > high + tol else "lower" if bar.close < low - tol else None
            if side:
                self._event(model, "closed_break", bar, side=side)
                model = model.model_copy(
                    update={"phase": "closed_break", "break_side": side, "break_close_ms": at}
                )
            else:
                for side, price in (("upper", high), ("lower", low)):
                    if bar.high >= price - tol and bar.low <= price + tol:
                        for kind, condition in (
                            ("boundary_touch", True),
                            (
                                "wick_cross",
                                bar.high > price + tol
                                if side == "upper"
                                else bar.low < price - tol,
                            ),
                        ):
                            key = (model.model_id, side, kind)
                            if condition and key not in self._contacts:
                                self._contacts.add(key)
                                self._event(model, kind, bar, side=side)
        else:
            side = model.break_side
            price = high if side == "upper" else low
            new_side = bar.close > price + tol if side == "upper" else bar.close < price - tol
            old_side = bar.close < price - tol if side == "upper" else bar.close > price + tol
            touches = bar.low <= price + tol and bar.high >= price - tol
            if old_side:
                self._event(
                    model,
                    "retest_lost" if model.phase == "retest_held" else "break_reclaimed",
                    bar,
                    side=side,
                )
                model = model.model_copy(update={"phase": "reclaimed", "reclaimed_close_ms": at})
            elif model.phase in {"closed_break", "retest_pending"}:
                if model.phase == "closed_break" and touches:
                    self._event(model, "retest_touch", bar, side=side)
                    model = model.model_copy(
                        update={"phase": "retest_pending", "retest_touch_close_ms": at}
                    )
                if model.phase == "retest_pending" and new_side:
                    self._event(model, "retest_held", bar, side=side)
                    model = model.model_copy(
                        update={"phase": "retest_held", "retest_held_close_ms": at}
                    )
        if model.phase not in {"ended", "unverified"} and (
            band_touch(bar, high, tol) or band_touch(bar, low, tol)
        ):
            model = model.model_copy(update={"last_boundary_touch_open_ms": bar.ts_open})
        self.models[model.model_id] = model
        if model.phase in TERMINAL:
            self._active.remove(model.model_id)

    def frame(self, source):
        models = tuple(self.models.values())
        payload = dict(
            schema_version="research-envelope-frame-v1",
            rules=EnvelopeRules().model_dump(mode="json"),
            frame_id="envelope-frame:" + "0" * 64,
            source_frame_id=source.frame_id,
            source=source.source_checkpoint.context.model_dump(mode="json"),
            lineage_id=self.lineage,
            models=[m.model_dump(mode="json") for m in models],
            events=[e.model_dump(mode="json") for e in self.events],
            rejected_seeds=[r.model_dump(mode="json") for r in self.rejections],
            seed_assignments=[a.model_dump(mode="json") for a in self.assignments],
            relations=[
                r.model_dump(mode="json")
                for r in envelope_relations(models, source.source_checkpoint.context)
            ],
            knowledge_basis="logical_reconstruction_not_past_publication",
        )
        payload["frame_id"] = envelope_frame_id(payload)
        return EnvelopeFrame.model_validate(payload)


def _build(source):
    # Verify the entire source tape and its lifecycle ledger before fitting.
    verified = CausalSwingLifecycleEngine.restore(source)
    schedule = _schedule(source)
    ledger = _EnvelopeLedger(source.source_checkpoint.context, source.lineage_id)
    for bar in verified._ledger.candles:
        ledger.append(bar, schedule.get(bar.ts_open + ledger.context.series.duration_ms, ()))
    return ledger


def build_envelope_frame(source):
    return _build(source).frame(source)


def restore_envelope_frame(frame, source):
    frame = EnvelopeFrame.model_validate(frame.model_dump())
    ledger = _build(source)
    if ledger.frame(source) != frame:
        raise ValueError("envelope_source_or_lifecycle_replay_mismatch")
    return ledger


def advance_envelope_frame(frame, previous_source, source):
    old, new = previous_source.source_checkpoint.context, source.source_checkpoint.context
    if (
        source.lineage_id != previous_source.lineage_id
        or old.series != new.series
        or old.origin_open_ms != new.origin_open_ms
        or old.source_url != new.source_url
        or new.closed_bars < old.closed_bars
        or source.source_checkpoint.bar_hashes[: old.closed_bars]
        != previous_source.source_checkpoint.bar_hashes
        or new.as_of < old.as_of
        or new.source_available_at < old.source_available_at
        or new.reconstructed_at < old.reconstructed_at
    ):
        raise ValueError("envelope_continuation_source_mismatch")
    CausalSwingLifecycleEngine.restore(source)
    old_checkpoint, new_checkpoint = previous_source.source_checkpoint, source.source_checkpoint
    if (
        new_checkpoint.transitions[: len(old_checkpoint.transitions)] != old_checkpoint.transitions
        or source.events[: len(previous_source.events)] != previous_source.events
        or source.rejected_proofs[: len(previous_source.rejected_proofs)]
        != previous_source.rejected_proofs
        or any(
            new_layer.anchors[: len(old_layer.anchors)] != old_layer.anchors
            for old_layer, new_layer in zip(
                old_checkpoint.layers, new_checkpoint.layers, strict=True
            )
        )
    ):
        raise ValueError("envelope_continuation_confirmed_history_changed")
    ledger = restore_envelope_frame(frame, previous_source)
    schedule = _schedule(source, after=old.event_time_ms)
    for bar in source.candles[old.closed_bars :]:
        ledger.append(bar, schedule.get(bar.ts_open + new.series.duration_ms, ()))
    return ledger.frame(source)


def project_envelope_frame(frame, *, first_open_ms, last_open_ms):
    """Display windows only filter original models; they do not retime evidence."""
    context = frame.source
    duration = context.series.duration_ms
    if (
        not isinstance(first_open_ms, int)
        or isinstance(first_open_ms, bool)
        or not isinstance(last_open_ms, int)
        or isinstance(last_open_ms, bool)
        or first_open_ms % duration
        or last_open_ms % duration
        or not context.origin_open_ms <= first_open_ms <= last_open_ms <= context.last_open_ms
    ):
        raise ValueError("envelope_projection_window_invalid")
    models = tuple(
        m
        for m in frame.models
        if m.first_open_ms <= last_open_ms
        and (
            (
                m.reclaimed_close_ms
                or m.ended_close_ms
                or m.unverified_close_ms
                or context.event_time_ms
            )
            - duration
            >= first_open_ms
        )
    )
    ids = {m.model_id for m in models}
    return EnvelopeProjection(
        frame_id=frame.frame_id,
        source_frame_id=frame.source_frame_id,
        first_open_ms=first_open_ms,
        last_open_ms=last_open_ms,
        models=models,
        relations=tuple(r for r in frame.relations if r.left_id in ids and r.right_id in ids),
    )
