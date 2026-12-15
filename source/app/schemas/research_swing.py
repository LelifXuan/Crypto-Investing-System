"""Causal swing reconstruction; confirmation clocks are not past publications."""

from datetime import datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.research import (
    ExactResearchDecimal,
    ResearchHistory,
    ResearchModel,
    ResearchSeries,
    bar_open_phase_is_valid,
)

SwingDegree = Literal["local", "intermediate", "major"]
SwingKind = Literal["high", "low"]


class SwingRules(ResearchModel):
    version: Literal["causal-swing-atr14-fractal2-v1"] = "causal-swing-atr14-fractal2-v1"
    atr_period: Literal[14] = 14
    fractal_radius: Literal[2] = 2
    decimal_precision: Literal[50] = 50
    decimal_rounding: Literal["ROUND_HALF_EVEN"] = "ROUND_HALF_EVEN"
    strength_atr_multiples: tuple[Literal["1"], Literal["2"], Literal["4"]] = ("1", "2", "4")
    reversal_floor: Literal["4h=0.003;1d=0.002"] = "4h=0.003;1d=0.002"
    atr_seed: Literal["first_14_true_ranges_excluding_first_bar"] = (
        "first_14_true_ranges_excluding_first_bar"
    )
    tie_policy: Literal["unique_extrema_dual_bar_updates_tail_only"] = (
        "unique_extrema_dual_bar_updates_tail_only"
    )
    threshold_policy: Literal["freeze_at_candidate_bar_close"] = "freeze_at_candidate_bar_close"
    qualification: Literal["unvalidated_research_parameters"] = "unvalidated_research_parameters"


class SwingPoint(ResearchModel):
    point_id: str = Field(pattern=r"^swing-point:[0-9a-f]{64}$")
    kind: SwingKind
    open_ms: int = Field(ge=0, strict=True)
    price: ExactResearchDecimal = Field(gt=0)
    atr: ExactResearchDecimal = Field(ge=0)
    local_confirmed_close_ms: int = Field(ge=0, strict=True)
    local_input_chain_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class SwingCandidate(ResearchModel):
    point: SwingPoint
    reversal_threshold: ExactResearchDecimal = Field(gt=0)


class SwingAnchor(ResearchModel):
    anchor_id: str = Field(pattern=r"^swing-anchor:[0-9a-f]{64}$")
    degree: SwingDegree
    point: SwingPoint
    reversal_threshold: ExactResearchDecimal = Field(gt=0)
    confirmed_close_ms: int = Field(ge=0, strict=True)
    confirming_point_id: str = Field(pattern=r"^swing-point:[0-9a-f]{64}$")
    confirmation_input_chain_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    relation: Literal["first_high", "first_low", "HH", "LH", "EH", "HL", "LL", "EL"]
    previous_same_kind_id: str | None = Field(default=None, pattern=r"^swing-anchor:[0-9a-f]{64}$")


class SwingTransition(ResearchModel):
    transition_id: str = Field(pattern=r"^swing-transition:[0-9a-f]{64}$")
    degree: SwingDegree
    kind: Literal["candidate_started", "candidate_replaced", "anchor_confirmed"]
    close_ms: int = Field(ge=0, strict=True)
    point: SwingPoint
    previous_point_id: str | None = Field(default=None, pattern=r"^swing-point:[0-9a-f]{64}$")
    anchor_id: str | None = Field(default=None, pattern=r"^swing-anchor:[0-9a-f]{64}$")
    input_chain_hash: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def shape(self):
        if (
            (self.kind == "candidate_replaced") != (self.previous_point_id is not None)
            or (self.kind == "anchor_confirmed") != (self.anchor_id is not None)
            or self.close_ms < self.point.local_confirmed_close_ms
        ):
            raise ValueError("swing_transition_shape_invalid")
        return self


class AmbiguousSwingBar(ResearchModel):
    open_ms: int = Field(ge=0, strict=True)
    local_confirmed_close_ms: int = Field(ge=0, strict=True)
    high: ExactResearchDecimal = Field(gt=0)
    low: ExactResearchDecimal = Field(gt=0)


class SwingLeg(ResearchModel):
    leg_id: str = Field(pattern=r"^swing-leg:[0-9a-f]{64}$")
    degree: SwingDegree
    from_anchor_id: str = Field(pattern=r"^swing-anchor:[0-9a-f]{64}$")
    to_anchor_id: str = Field(pattern=r"^swing-anchor:[0-9a-f]{64}$")
    direction: Literal["up", "down"]
    first_open_ms: int = Field(ge=0, strict=True)
    last_open_ms: int = Field(ge=0, strict=True)
    span_bars: int = Field(ge=2, strict=True)
    price_change: ExactResearchDecimal
    confirmed_close_ms: int = Field(ge=0, strict=True)


class SwingLayer(ResearchModel):
    degree: SwingDegree
    atr_multiple: ExactResearchDecimal = Field(gt=0)
    minimum_reversal_ratio: ExactResearchDecimal = Field(gt=0, lt=1)
    state: Literal["atr_warming", "awaiting_turn", "confirmed_swings"]
    candidate: SwingCandidate | None
    anchors: tuple[SwingAnchor, ...]
    legs: tuple[SwingLeg, ...]

    @model_validator(mode="after")
    def sequence(self):
        if (self.state == "confirmed_swings") != bool(self.anchors):
            raise ValueError("swing_layer_state_invalid")
        if self.state == "atr_warming" and self.candidate is not None:
            raise ValueError("swing_warming_candidate_invalid")
        ids = [a.anchor_id for a in self.anchors]
        if len(ids) != len(set(ids)) or len(self.legs) != max(0, len(ids) - 1):
            raise ValueError("swing_layer_identity_invalid")
        same_kind = {}
        for anchor in self.anchors:
            previous = same_kind.get(anchor.point.kind)
            relation = (
                "first_" + anchor.point.kind
                if previous is None
                else ("HH" if anchor.point.kind == "high" else "HL")
                if anchor.point.price > previous.point.price
                else ("LH" if anchor.point.kind == "high" else "LL")
                if anchor.point.price < previous.point.price
                else ("EH" if anchor.point.kind == "high" else "EL")
            )
            if (
                anchor.degree != self.degree
                or anchor.relation != relation
                or anchor.previous_same_kind_id != (previous.anchor_id if previous else None)
            ):
                raise ValueError("swing_anchor_comparison_invalid")
            same_kind[anchor.point.kind] = anchor
        for left, right, leg in zip(self.anchors, self.anchors[1:], self.legs, strict=False):
            if (
                left.point.open_ms >= right.point.open_ms
                or left.point.kind == right.point.kind
                or left.confirmed_close_ms >= right.confirmed_close_ms
                or (leg.from_anchor_id, leg.to_anchor_id) != (left.anchor_id, right.anchor_id)
                or leg.degree != self.degree
                or leg.first_open_ms != left.point.open_ms
                or leg.last_open_ms != right.point.open_ms
                or leg.confirmed_close_ms != right.confirmed_close_ms
            ):
                raise ValueError("swing_leg_sequence_invalid")
        if self.anchors and (
            self.candidate is None
            or self.candidate.point.open_ms <= self.anchors[-1].point.open_ms
            or self.candidate.point.kind == self.anchors[-1].point.kind
        ):
            raise ValueError("swing_tail_sequence_invalid")
        return self


class ResearchSwingContext(ResearchModel):
    schema_version: Literal["research-swing-frame-v1"] = "research-swing-frame-v1"
    rules: SwingRules = Field(default_factory=SwingRules)
    frame_id: str = Field(pattern=r"^swing-frame:[0-9a-f]{64}$")
    series: ResearchSeries
    source_url: str
    source_available_at: datetime
    as_of: datetime
    reconstructed_at: datetime
    knowledge_basis: Literal["historical_reconstruction_not_past_publications"] = (
        "historical_reconstruction_not_past_publications"
    )
    interpretation: Literal["swing_evidence_not_patterns_or_trade_permission"] = (
        "swing_evidence_not_patterns_or_trade_permission"
    )
    origin_open_ms: int = Field(ge=0, strict=True)
    last_open_ms: int = Field(ge=0, strict=True)
    event_time_ms: int = Field(ge=0, strict=True)
    closed_bars: int = Field(ge=1, strict=True)
    input_chain_hash: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("source_available_at", "as_of", "reconstructed_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)


class ResearchSwingFrame(ResearchSwingContext):
    layers: tuple[SwingLayer, SwingLayer, SwingLayer]
    transitions: tuple[SwingTransition, ...]
    ambiguous_bars: tuple[AmbiguousSwingBar, ...]

    @model_validator(mode="after")
    def clocks(self):
        duration = self.series.duration_ms
        epoch = datetime(1970, 1, 1, tzinfo=self.reconstructed_at.tzinfo)
        elapsed = self.as_of - epoch
        known_ms = (elapsed.days * 86400 + elapsed.seconds) * 1000 + elapsed.microseconds // 1000
        received = self.source_available_at - epoch
        received_ms = (received.days * 86400 + received.seconds) * 1000 + (
            received.microseconds // 1000
        )
        if (
            # B1/PD1a（2026-11-28）：对齐判定用已登记开盘相位（唯一出处
            # schemas.research.bar_open_phase_is_valid）——epoch 是周四，周线的真实
            # 相位非零，零相位假设会把合法周线帧全部拒绝。
            not bar_open_phase_is_valid(self.origin_open_ms, self.series.timeframe)
            or self.last_open_ms != self.origin_open_ms + (self.closed_bars - 1) * duration
            or self.event_time_ms != self.last_open_ms + duration
            or self.event_time_ms > known_ms
            or self.event_time_ms > received_ms
            or not self.source_available_at <= self.as_of <= self.reconstructed_at
            or tuple(layer.degree for layer in self.layers) != ("local", "intermediate", "major")
            or self.frame_id != "swing-frame:" + self.input_chain_hash
        ):
            raise ValueError("swing_frame_clock_invalid")

        def check_point(point):
            if (
                point.open_ms < self.origin_open_ms + 2 * duration
                or not bar_open_phase_is_valid(point.open_ms, self.series.timeframe)
                or point.local_confirmed_close_ms != point.open_ms + 3 * duration
                or point.local_confirmed_close_ms > self.event_time_ms
            ):
                raise ValueError("swing_point_clock_invalid")

        for index, layer in enumerate(self.layers):
            if (
                layer.atr_multiple != Decimal(self.rules.strength_atr_multiples[index])
                or layer.minimum_reversal_ratio
                != Decimal("0.003" if self.series.timeframe == "4h" else "0.002")
                or (layer.state == "atr_warming") != (self.closed_bars < 15)
            ):
                raise ValueError("swing_layer_profile_invalid")
            for anchor in layer.anchors:
                point = anchor.point
                check_point(point)
                if (
                    anchor.confirmed_close_ms <= point.local_confirmed_close_ms
                    or anchor.confirmed_close_ms > self.event_time_ms
                    # B1/PD1a：收盘时刻 = 下一根开盘时刻，同一相位表（零相位假设
                    # 对周线不成立）。
                    or not bar_open_phase_is_valid(anchor.confirmed_close_ms, self.series.timeframe)
                ):
                    raise ValueError("swing_anchor_clock_invalid")
            for item in (*layer.anchors, *((layer.candidate,) if layer.candidate else ())):
                check_point(item.point)
                with localcontext(Context(prec=50, rounding=ROUND_HALF_EVEN)):
                    threshold = max(
                        item.point.atr * layer.atr_multiple,
                        item.point.price * layer.minimum_reversal_ratio,
                    )
                if item.reversal_threshold != threshold:
                    raise ValueError("swing_threshold_profile_invalid")
            for left, right, leg in zip(layer.anchors, layer.anchors[1:], layer.legs, strict=False):
                with localcontext(Context(prec=50, rounding=ROUND_HALF_EVEN)):
                    difference = right.point.price - left.point.price
                if (
                    leg.price_change != difference
                    or leg.direction != ("up" if difference > 0 else "down")
                    or leg.span_bars != (leg.last_open_ms - leg.first_open_ms) // duration + 1
                ):
                    raise ValueError("swing_leg_geometry_invalid")
        times = [t.close_ms for t in self.transitions]
        identities = [t.transition_id for t in self.transitions]
        if (
            times != sorted(times)
            or len(identities) != len(set(identities))
            # B1/PD1a：转移收盘时刻同用相位表。
            or any(
                t > self.event_time_ms or not bar_open_phase_is_valid(t, self.series.timeframe)
                for t in times
            )
        ):
            raise ValueError("swing_transition_future_invalid")
        for transition in self.transitions:
            check_point(transition.point)
        for bar in self.ambiguous_bars:
            if (
                bar.open_ms < self.origin_open_ms + 2 * duration
                or not bar_open_phase_is_valid(bar.open_ms, self.series.timeframe)
                or bar.local_confirmed_close_ms != bar.open_ms + 3 * duration
                or bar.local_confirmed_close_ms > self.event_time_ms
                or bar.high < bar.low
            ):
                raise ValueError("swing_ambiguous_bar_invalid")
        return self

    @model_validator(mode="after")
    def transition_ledger(self):
        for layer in self.layers:
            anchors = {a.anchor_id: a for a in layer.anchors}
            confirmed = []
            tail = pending = None
            for event in self.transitions:
                if event.degree != layer.degree:
                    continue
                if event.kind == "candidate_started":
                    if (
                        tail is not None
                        or pending
                        and (
                            pending.confirming_point_id != event.point.point_id
                            or pending.confirmed_close_ms != event.close_ms
                            or pending.point.kind == event.point.kind
                            or pending.point.open_ms >= event.point.open_ms
                        )
                    ):
                        raise ValueError("swing_candidate_start_invalid")
                    tail, pending = event.point, None
                elif event.kind == "candidate_replaced":
                    if (
                        tail is None
                        or event.previous_point_id != tail.point_id
                        or tail.kind != event.point.kind
                        or tail.open_ms >= event.point.open_ms
                        or (
                            event.point.price <= tail.price
                            if tail.kind == "high"
                            else event.point.price >= tail.price
                        )
                    ):
                        raise ValueError("swing_candidate_replacement_invalid")
                    tail = event.point
                else:
                    anchor = anchors.get(event.anchor_id)
                    if (
                        tail is None
                        or anchor is None
                        or tail != event.point
                        or anchor.point != tail
                        or anchor.confirmed_close_ms != event.close_ms
                        or anchor.confirmation_input_chain_hash != event.input_chain_hash
                    ):
                        raise ValueError("swing_anchor_transition_invalid")
                    confirmed.append(anchor.anchor_id)
                    pending, tail = anchor, None
            if (
                pending is not None
                or confirmed != list(anchors)
                or tail != (layer.candidate.point if layer.candidate else None)
            ):
                raise ValueError("swing_transition_ledger_incomplete")
        return self


class SwingProjection(ResearchModel):
    frame_id: str = Field(pattern=r"^swing-frame:[0-9a-f]{64}$")
    first_open_ms: int = Field(ge=0, strict=True)
    last_open_ms: int = Field(ge=0, strict=True)
    anchors: tuple[SwingAnchor, ...]
    legs: tuple[SwingLeg, ...]
    candidates: tuple[SwingCandidate, ...]
    interpretation: Literal["unclipped_evidence_coordinates_viewport_clips_only"] = (
        "unclipped_evidence_coordinates_viewport_clips_only"
    )


class VerifiedSwingReconstruction(ResearchModel):
    source_snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    source_input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_document: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_published_at: datetime
    publication_metadata: Literal["supplied_snapshot_not_independently_authenticated"] = (
        "supplied_snapshot_not_independently_authenticated"
    )
    frame: ResearchSwingFrame

    @field_validator("source_published_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def known_source(self):
        if not self.frame.source_available_at <= self.source_published_at <= self.frame.as_of:
            raise ValueError("swing_publication_clock_invalid")
        return self
