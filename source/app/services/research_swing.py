"""Independent causal swing kernel. No source reads, DB writes or legacy changes.

Only a provisional tail may be replaced. A later, independently confirmed
opposite fractal must reverse by a threshold frozen at the tail's own bar.
Three ATR strengths are experimental evidence scales, not parent/child claims,
calibrated trading rules, named patterns or a directional vote.
"""

import json
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from hashlib import sha256

from app.schemas.research import (
    ResearchCandle,
    ResearchHistory,
    ResearchSeries,
    bar_open_phase_is_valid,
)
from app.schemas.research_swing import (
    AmbiguousSwingBar,
    ResearchSwingContext,
    ResearchSwingFrame,
    SwingAnchor,
    SwingCandidate,
    SwingLayer,
    SwingLeg,
    SwingPoint,
    SwingProjection,
    SwingRules,
    SwingTransition,
)
from app.schemas.research_swing_checkpoint import (
    SwingBufferedCandle,
    SwingRestartLayer,
    SwingRestartState,
)

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
STRENGTHS = (("local", Decimal(1)), ("intermediate", Decimal(2)), ("major", Decimal(4)))


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _decimal_text(value):
    # Decimal.normalize() depends on the caller's precision. Canonicalization
    # must preserve all supported source digits even under a hostile context.
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _bar_payload(bar):
    return {
        "ts_open": bar.ts_open,
        "closed": bar.closed,
        **{
            name: _decimal_text(getattr(bar, name))
            for name in ("open", "high", "low", "close", "volume", "quote_volume")
        },
    }


def _milliseconds(value):
    elapsed = value - EPOCH
    return (elapsed.days * 86400 + elapsed.seconds) * 1000 + elapsed.microseconds // 1000


def _check_precision(bar):
    for name in ("open", "high", "low", "close", "volume", "quote_volume"):
        value = getattr(bar, name)
        if len(value.as_tuple().digits) > 34 or abs(value.as_tuple().exponent) > 128:
            raise ValueError("swing_source_precision_unsupported")


@dataclass
class _Layer:
    degree: str
    multiple: Decimal
    floor: Decimal
    candidate: SwingCandidate | None = None
    anchors: list[SwingAnchor] = field(default_factory=list)
    same_kind: dict[str, SwingAnchor] = field(default_factory=dict)


class CausalSwingEngine:
    """Single-owner in-memory reconstruction; failed input leaves state intact.

    Input origin is part of identity. A shifted source history is a different
    reconstruction, never a continuation. Use project_swing_frame for display
    windows; historical corrections require a separate engine and new lineage.
    """

    def __init__(self, series: ResearchSeries):
        self.series = ResearchSeries.model_validate(series.model_dump())
        self.rules = SwingRules()
        floor = Decimal("0.003" if self.series.timeframe == "4h" else "0.002")
        self.layers = [_Layer(degree, multiple, floor) for degree, multiple in STRENGTHS]
        self.transitions = []
        self.ambiguous_bars = []
        self._window = deque(maxlen=5)
        self._ranges = deque(maxlen=14)
        self._atr = None
        self._previous = None
        self._origin = None
        self._bars = 0
        self._bar_hashes = []
        self._chain = _digest(
            {"series": self.series.model_dump(), "rules": self.rules.model_dump()}
        )

    def append(self, candle: ResearchCandle):
        # Revalidate even model_copy-created input before touching state.
        bar = ResearchCandle.model_validate(dict(candle))
        bar = ResearchCandle.model_validate(_bar_payload(bar))
        _check_precision(bar)
        duration = self.series.duration_ms
        if (
            not bar.closed
            # B1/PD1a（2026-11-28）：对齐改用已登记开盘相位（唯一出处
            # schemas.research.bar_open_phase_is_valid）——epoch 是周四，周线的
            # 真实相位非零，零相位假设会把合法周 K 全部拒绝。
            or not bar_open_phase_is_valid(bar.ts_open, self.series.timeframe)
            or self._previous is not None
            and bar.ts_open != self._previous.ts_open + duration
        ):
            raise ValueError("swing_requires_contiguous_closed_utc_bars")
        with localcontext(Context(prec=self.rules.decimal_precision, rounding=ROUND_HALF_EVEN)):
            self._append(bar)

    def _append(self, bar):
        if self._previous is not None:
            true_range = max(
                bar.high - bar.low,
                abs(bar.high - self._previous.close),
                abs(bar.low - self._previous.close),
            )
            if self._atr is None:
                self._ranges.append(true_range)
                if len(self._ranges) == 14:
                    self._atr = sum(self._ranges, Decimal(0)) / 14
            else:
                self._atr = (self._atr * 13 + true_range) / 14
        self._chain = _digest({"previous": self._chain, "bar": _bar_payload(bar)})
        self._bar_hashes.append(_digest(_bar_payload(bar)))
        self._origin = bar.ts_open if self._origin is None else self._origin
        self._previous = bar
        self._bars += 1
        self._window.append((bar, self._atr))
        if len(self._window) < 5:
            return
        middle, atr = self._window[2]
        highs = [item.high for item, _ in self._window]
        lows = [item.low for item, _ in self._window]
        high = middle.high == max(highs) and highs.count(middle.high) == 1
        low = middle.low == min(lows) and lows.count(middle.low) == 1
        close_ms = bar.ts_open + self.series.duration_ms
        if high and low:
            # OHLC cannot reveal which extreme occurred first. Neither is
            # allowed to confirm the other or impose an invented intrabar path.
            self.ambiguous_bars.append(
                AmbiguousSwingBar(
                    open_ms=middle.ts_open,
                    local_confirmed_close_ms=close_ms,
                    high=middle.high,
                    low=middle.low,
                )
            )
            if atr is not None:
                points = {
                    kind: self._point(middle, atr, kind, close_ms) for kind in ("high", "low")
                }
                for layer in self.layers:
                    if layer.candidate is not None:
                        # Retain a newly observed larger extreme on the already
                        # selected side. Ignoring both sides could leave a false
                        # smaller extreme as the supposed end of the swing.
                        self._consume(layer, points[layer.candidate.point.kind])
            return
        if atr is None or not (high or low):
            return
        point = self._point(middle, atr, "high" if high else "low", close_ms)
        for layer in self.layers:
            self._consume(layer, point)

    def _point(self, middle, atr, kind, close_ms):
        payload = dict(
            kind=kind,
            open_ms=middle.ts_open,
            price=middle.high if kind == "high" else middle.low,
            atr=atr,
            local_confirmed_close_ms=close_ms,
            local_input_chain_hash=self._chain,
        )
        return SwingPoint(
            point_id="swing-point:"
            + _digest({**payload, "price": _decimal_text(payload["price"]), "atr": str(atr)}),
            **payload,
        )

    def _transition(self, layer, kind, point, *, previous=None, anchor=None):
        payload = dict(
            degree=layer.degree,
            kind=kind,
            close_ms=self._previous.ts_open + self.series.duration_ms,
            point=point.model_dump(mode="json"),
            previous_point_id=previous.point_id if previous else None,
            anchor_id=anchor.anchor_id if anchor else None,
            input_chain_hash=self._chain,
        )
        self.transitions.append(
            SwingTransition(transition_id="swing-transition:" + _digest(payload), **payload)
        )

    def _candidate(self, layer, point):
        return SwingCandidate(
            point=point,
            reversal_threshold=max(point.atr * layer.multiple, point.price * layer.floor),
        )

    def _consume(self, layer, point):
        candidate = layer.candidate
        if candidate is None:
            layer.candidate = self._candidate(layer, point)
            self._transition(layer, "candidate_started", point)
            return
        old = candidate.point
        if point.kind == old.kind:
            more_extreme = (
                point.price > old.price if point.kind == "high" else point.price < old.price
            )
            if more_extreme:
                layer.candidate = self._candidate(layer, point)
                self._transition(layer, "candidate_replaced", point, previous=old)
            return
        reversal = old.price - point.price if old.kind == "high" else point.price - old.price
        if reversal < candidate.reversal_threshold:
            return
        previous = layer.same_kind.get(old.kind)
        relation = (
            "first_" + old.kind
            if previous is None
            else ("HH" if old.kind == "high" else "HL")
            if old.price > previous.point.price
            else ("LH" if old.kind == "high" else "LL")
            if old.price < previous.point.price
            else ("EH" if old.kind == "high" else "EL")
        )
        payload = dict(
            degree=layer.degree,
            point=old.model_dump(mode="json"),
            reversal_threshold=str(candidate.reversal_threshold),
            confirmed_close_ms=point.local_confirmed_close_ms,
            confirming_point_id=point.point_id,
            confirmation_input_chain_hash=self._chain,
            relation=relation,
            previous_same_kind_id=previous.anchor_id if previous else None,
        )
        anchor = SwingAnchor(anchor_id="swing-anchor:" + _digest(payload), **payload)
        layer.anchors.append(anchor)
        layer.same_kind[old.kind] = anchor
        self._transition(layer, "anchor_confirmed", old, anchor=anchor)
        layer.candidate = self._candidate(layer, point)
        self._transition(layer, "candidate_started", point)

    def frame(
        self,
        *,
        source_url: str,
        source_available_at: datetime,
        as_of: datetime,
        reconstructed_at: datetime,
    ):
        if not self._bars:
            raise ValueError("swing_no_closed_bars")
        layers = []
        for layer in self.layers:
            legs = []
            for left, right in zip(layer.anchors, layer.anchors[1:], strict=False):
                with localcontext(
                    Context(prec=self.rules.decimal_precision, rounding=ROUND_HALF_EVEN)
                ):
                    change = right.point.price - left.point.price
                legs.append(
                    SwingLeg(
                        leg_id="swing-leg:" + _digest([left.anchor_id, right.anchor_id]),
                        degree=layer.degree,
                        from_anchor_id=left.anchor_id,
                        to_anchor_id=right.anchor_id,
                        direction="up" if change > 0 else "down",
                        first_open_ms=left.point.open_ms,
                        last_open_ms=right.point.open_ms,
                        span_bars=(right.point.open_ms - left.point.open_ms)
                        // self.series.duration_ms
                        + 1,
                        price_change=change,
                        confirmed_close_ms=right.confirmed_close_ms,
                    )
                )
            layers.append(
                SwingLayer(
                    degree=layer.degree,
                    atr_multiple=layer.multiple,
                    minimum_reversal_ratio=layer.floor,
                    state="confirmed_swings"
                    if layer.anchors
                    else "atr_warming"
                    if self._atr is None
                    else "awaiting_turn",
                    candidate=layer.candidate,
                    anchors=tuple(layer.anchors),
                    legs=tuple(legs),
                )
            )
        return ResearchSwingFrame(
            frame_id="swing-frame:" + self._chain,
            series=self.series,
            source_url=source_url,
            source_available_at=source_available_at,
            as_of=as_of,
            reconstructed_at=reconstructed_at,
            origin_open_ms=self._origin,
            last_open_ms=self._previous.ts_open,
            event_time_ms=self._previous.ts_open + self.series.duration_ms,
            closed_bars=self._bars,
            input_chain_hash=self._chain,
            layers=tuple(layers),
            transitions=tuple(self.transitions),
            ambiguous_bars=tuple(self.ambiguous_bars),
        )

    def checkpoint(self, **clocks) -> SwingRestartState:
        frame = self.frame(**clocks)
        return SwingRestartState(
            context=ResearchSwingContext.model_validate(
                {name: getattr(frame, name) for name in ResearchSwingContext.model_fields}
            ),
            buffer=tuple(SwingBufferedCandle(candle=b, atr=atr) for b, atr in self._window),
            atr=self._atr,
            seed_true_ranges=tuple(self._ranges) if self._bars < 20 else (),
            layers=tuple(
                SwingRestartLayer(
                    degree=layer.degree,
                    atr_multiple=layer.atr_multiple,
                    minimum_reversal_ratio=layer.minimum_reversal_ratio,
                    state=layer.state,
                    candidate=layer.candidate,
                    anchors=layer.anchors,
                )
                for layer in frame.layers
            ),
            transitions=frame.transitions,
            ambiguous_bars=frame.ambiguous_bars,
            bar_hashes=tuple(self._bar_hashes),
        )

    @classmethod
    def restore(cls, checkpoint: SwingRestartState):
        checkpoint = SwingRestartState.model_validate(checkpoint.model_dump())
        context = checkpoint.context
        engine = cls(context.series)
        for target, layer in zip(engine.layers, checkpoint.layers, strict=True):
            if (
                target.multiple != layer.atr_multiple
                or target.floor != layer.minimum_reversal_ratio
            ):
                raise ValueError("swing_checkpoint_profile_invalid")
            target.anchors = list(layer.anchors)
            target.candidate = layer.candidate
            target.same_kind = {anchor.point.kind: anchor for anchor in layer.anchors}
        engine.transitions = list(checkpoint.transitions)
        engine.ambiguous_bars = list(checkpoint.ambiguous_bars)
        engine._window = deque(((b.candle, b.atr) for b in checkpoint.buffer), maxlen=5)
        engine._ranges = deque(checkpoint.seed_true_ranges, maxlen=14)
        engine._atr = checkpoint.atr
        engine._previous = checkpoint.buffer[-1].candle
        engine._origin = context.origin_open_ms
        engine._bars = context.closed_bars
        engine._chain = context.input_chain_hash
        engine._bar_hashes = list(checkpoint.bar_hashes)
        for item in checkpoint.buffer:
            bar = item.candle
            _check_precision(bar)
            index = (bar.ts_open - engine._origin) // context.series.duration_ms
            if not 0 <= index < engine._bars or engine._bar_hashes[index] != _digest(
                _bar_payload(bar)
            ):
                raise ValueError("swing_checkpoint_buffer_hash_invalid")
        with localcontext(Context(prec=50, rounding=ROUND_HALF_EVEN)):
            first = checkpoint.buffer[0]
            if (first.candle.ts_open - engine._origin) // context.series.duration_ms == 14:
                if first.atr != sum(checkpoint.seed_true_ranges, Decimal(0)) / 14:
                    raise ValueError("swing_checkpoint_atr_seed_invalid")
            for previous, current in zip(checkpoint.buffer, checkpoint.buffer[1:], strict=False):
                bar = current.candle
                index = (bar.ts_open - engine._origin) // context.series.duration_ms
                true_range = max(
                    bar.high - bar.low,
                    abs(bar.high - previous.candle.close),
                    abs(bar.low - previous.candle.close),
                )
                if index <= 14 and true_range != checkpoint.seed_true_ranges[index - 1]:
                    raise ValueError("swing_checkpoint_seed_range_invalid")
                expected = (
                    sum(checkpoint.seed_true_ranges, Decimal(0)) / 14
                    if index == 14
                    else (previous.atr * 13 + true_range) / 14
                    if index > 14
                    else None
                )
                if current.atr != expected:
                    raise ValueError("swing_checkpoint_atr_recurrence_invalid")
        # Re-derive legs and validate the complete evidence ledger before any
        # caller can append to this independent restored instance.
        frame = engine.frame(
            source_url=context.source_url,
            source_available_at=context.source_available_at,
            as_of=context.as_of,
            reconstructed_at=context.reconstructed_at,
        )
        if any(
            expected.state != actual.state
            for expected, actual in zip(checkpoint.layers, frame.layers, strict=True)
        ):
            raise ValueError("swing_checkpoint_layer_state_invalid")
        if any(
            getattr(frame, name) != getattr(context, name)
            for name in ResearchSwingContext.model_fields
        ):
            raise ValueError("swing_checkpoint_context_invalid")
        return engine


def build_swing_frame(
    history: ResearchHistory, *, as_of: datetime, reconstructed_at: datetime
) -> ResearchSwingFrame:
    history = ResearchHistory.model_validate(history.model_dump())
    as_of = ResearchHistory.aware_utc(as_of)
    reconstructed_at = ResearchHistory.aware_utc(reconstructed_at)
    if reconstructed_at < as_of:
        raise ValueError("swing_reconstruction_clock_invalid")
    if history.received_at > as_of:
        raise ValueError("swing_history_not_known")
    engine = CausalSwingEngine(history.series)
    end_ms = _milliseconds(as_of)
    for bar in history.candles:
        # Do not compress an unfinished interior bar into an equal-time input.
        if not bar.closed:
            if any(other.closed and other.ts_open > bar.ts_open for other in history.candles):
                raise ValueError("swing_unfinished_interior_bar")
            break
        if bar.ts_open + history.series.duration_ms > end_ms:
            raise ValueError("swing_future_closed_bar")
        engine.append(bar)
    return engine.frame(
        source_url=history.source_url,
        source_available_at=history.received_at,
        as_of=as_of,
        reconstructed_at=reconstructed_at,
    )


def project_swing_frame(frame, *, first_open_ms, last_open_ms):
    """Select evidence, without rerunning thresholds, clipping anchors or refitting."""
    if (
        not isinstance(first_open_ms, int)
        or isinstance(first_open_ms, bool)
        or not isinstance(last_open_ms, int)
        or isinstance(last_open_ms, bool)
        # B1/PD1a：窗口边界同用相位表（零相位假设对周线不成立）。
        or not bar_open_phase_is_valid(first_open_ms, frame.series.timeframe)
        or not bar_open_phase_is_valid(last_open_ms, frame.series.timeframe)
        or not frame.origin_open_ms <= first_open_ms <= last_open_ms <= frame.last_open_ms
    ):
        raise ValueError("swing_projection_window_invalid")
    legs = tuple(
        leg
        for layer in frame.layers
        for leg in layer.legs
        if leg.first_open_ms <= last_open_ms and leg.last_open_ms >= first_open_ms
    )
    needed = {key for leg in legs for key in (leg.from_anchor_id, leg.to_anchor_id)}
    anchors = tuple(
        anchor
        for layer in frame.layers
        for anchor in layer.anchors
        if anchor.anchor_id in needed or first_open_ms <= anchor.point.open_ms <= last_open_ms
    )
    return SwingProjection(
        frame_id=frame.frame_id,
        first_open_ms=first_open_ms,
        last_open_ms=last_open_ms,
        anchors=anchors,
        legs=legs,
        candidates=tuple(
            layer.candidate
            for layer in frame.layers
            if layer.candidate and first_open_ms <= layer.candidate.point.open_ms <= last_open_ms
        ),
    )
