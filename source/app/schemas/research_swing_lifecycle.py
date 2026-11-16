"""Fixed protected-swing references, not named patterns or a current trend vote."""

import hashlib
import json
from typing import Literal

from pydantic import Field, model_validator

from app.schemas.research import ExactResearchDecimal, ResearchCandle, ResearchModel
from app.schemas.research_swing import SwingDegree
from app.schemas.research_swing_checkpoint import SwingRestartState

ReferenceDirection = Literal["up", "down"]
ReferencePhase = Literal["unbreached", "closed_break", "retest_pending", "retest_held", "reclaimed"]


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


class SwingLifecycleRules(ResearchModel):
    version: Literal["closed-swing-reference-lifecycle-v1"] = "closed-swing-reference-lifecycle-v1"
    proof: Literal["latest_four_confirmed_alternating_hh_hl_or_lh_ll"] = (
        "latest_four_confirmed_alternating_hh_hl_or_lh_ll"
    )
    boundary: Literal["fixed_confirmed_hl_or_lh_never_moved"] = (
        "fixed_confirmed_hl_or_lh_never_moved"
    )
    formation: Literal["reject_any_prior_close_breach_after_key_bar"] = (
        "reject_any_prior_close_breach_after_key_bar"
    )
    retest: Literal["later_bar_touch_then_strict_new_side_close"] = (
        "later_bar_touch_then_strict_new_side_close"
    )
    equality: Literal["no_break_equal_retest_close_is_pending"] = (
        "no_break_equal_retest_close_is_pending"
    )
    contacts: Literal["first_touch_and_first_wick_only"] = "first_touch_and_first_wick_only"
    qualification: Literal["inherits_unvalidated_swing_parameters"] = (
        "inherits_unvalidated_swing_parameters"
    )


class SwingReferenceRevision(ResearchModel):
    revision_id: str = Field(pattern=r"^swing-reference-revision:[0-9a-f]{64}$")
    number: int = Field(ge=1, strict=True)
    anchor_ids: tuple[str, str, str, str]
    observed_close_ms: int = Field(ge=0, strict=True)
    continuation_anchor_id: str = Field(pattern=r"^swing-anchor:[0-9a-f]{64}$")
    continuation_price: ExactResearchDecimal = Field(gt=0)
    first_open_ms: int = Field(ge=0, strict=True)
    last_open_ms: int = Field(ge=0, strict=True)
    range_low: ExactResearchDecimal = Field(gt=0)
    range_high: ExactResearchDecimal = Field(gt=0)


class SwingReference(ResearchModel):
    model_id: str = Field(pattern=r"^swing-reference:[0-9a-f]{64}$")
    family: Literal["confirmed_swing_reference"] = "confirmed_swing_reference"
    degree: SwingDegree
    direction: ReferenceDirection
    protected_anchor_id: str = Field(pattern=r"^swing-anchor:[0-9a-f]{64}$")
    protected_price: ExactResearchDecimal = Field(gt=0)
    formed_close_ms: int = Field(ge=0, strict=True)
    first_open_ms: int = Field(ge=0, strict=True)
    revisions: tuple[SwingReferenceRevision, ...] = Field(min_length=1)
    phase: ReferencePhase
    first_touch_close_ms: int | None = Field(default=None, ge=0, strict=True)
    first_wick_close_ms: int | None = Field(default=None, ge=0, strict=True)
    break_close_ms: int | None = Field(default=None, ge=0, strict=True)
    retest_touch_close_ms: int | None = Field(default=None, ge=0, strict=True)
    retest_held_close_ms: int | None = Field(default=None, ge=0, strict=True)
    reclaimed_close_ms: int | None = Field(default=None, ge=0, strict=True)
    interpretation: Literal["unbreached_key_is_not_a_current_trend_or_trade_permission"] = (
        "unbreached_key_is_not_a_current_trend_or_trade_permission"
    )


class SwingReferenceEvent(ResearchModel):
    event_id: str = Field(pattern=r"^swing-reference-event:[0-9a-f]{64}$")
    model_id: str = Field(pattern=r"^swing-reference:[0-9a-f]{64}$")
    revision_id: str = Field(pattern=r"^swing-reference-revision:[0-9a-f]{64}$")
    kind: Literal[
        "formed",
        "refined",
        "boundary_touch",
        "wick_cross",
        "closed_break",
        "retest_touch",
        "retest_held",
        "break_reclaimed",
        "retest_lost",
    ]
    close_ms: int = Field(ge=0, strict=True)
    candle: ResearchCandle
    previous_close: ExactResearchDecimal | None = Field(default=None, gt=0)
    bar_input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def identity(self):
        if self.event_id != "swing-reference-event:" + digest(
            self.model_dump(mode="json", exclude={"event_id"})
        ):
            raise ValueError("swing_reference_event_identity_invalid")
        return self


class RejectedSwingProof(ResearchModel):
    proof_id: str = Field(pattern=r"^swing-reference-proof:[0-9a-f]{64}$")
    degree: SwingDegree
    direction: ReferenceDirection
    anchor_ids: tuple[str, str, str, str]
    protected_anchor_id: str = Field(pattern=r"^swing-anchor:[0-9a-f]{64}$")
    observed_close_ms: int = Field(ge=0, strict=True)
    first_breach_close_ms: int = Field(ge=0, strict=True)
    reason: Literal["protected_level_prebroken"] = "protected_level_prebroken"


def reference_id(lineage, series_key, degree, direction, key):
    return "swing-reference:" + digest(
        ["closed-swing-reference-lifecycle-v1", lineage, series_key, degree, direction, key]
    )


def revision_id(model_id, number, anchors, observed_close_ms):
    return "swing-reference-revision:" + digest(
        [model_id, number, list(anchors), observed_close_ms]
    )


def proof_id(lineage, degree, anchors):
    return "swing-reference-proof:" + digest([lineage, degree, list(anchors)])


def sequence_parts(anchors):
    """Strict two-high/two-low comparison; an equal or mixed pair is no trend proof."""
    if len(anchors) != 4 or any(
        a.point.kind == b.point.kind for a, b in zip(anchors, anchors[1:], strict=False)
    ):
        return None
    highs = [a for a in anchors if a.point.kind == "high"]
    lows = [a for a in anchors if a.point.kind == "low"]
    if len(highs) != 2 or len(lows) != 2:
        return None
    if highs[-1].point.price > highs[0].point.price and lows[-1].point.price > lows[0].point.price:
        return "up", lows[-1], highs[-1]
    if highs[-1].point.price < highs[0].point.price and lows[-1].point.price < lows[0].point.price:
        return "down", highs[-1], lows[-1]
    return None


def first_breach(closes, origin, duration, key, direction, through_close_ms):
    start = (key.point.open_ms - origin) // duration + 1
    end = (through_close_ms - origin) // duration
    for index in range(start, end):
        beyond = (
            closes[index] < key.point.price
            if direction == "up"
            else closes[index] > key.point.price
        )
        if beyond:
            return origin + (index + 1) * duration
    return None


class SwingLifecycleFrame(ResearchModel):
    schema_version: Literal["swing-reference-frame-v1"] = "swing-reference-frame-v1"
    rules: SwingLifecycleRules = Field(default_factory=SwingLifecycleRules)
    frame_id: str = Field(pattern=r"^swing-reference-frame:[0-9a-f]{64}$")
    lineage_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_checkpoint: SwingRestartState
    # Close-only tapes cannot be checked against the source's OHLCV hashes.
    # Keep canonical source bars until an authenticated range-proof archive
    # exists. This restart frame is not a compact read/API response.
    candles: tuple[ResearchCandle, ...] = Field(min_length=1)
    references: tuple[SwingReference, ...]
    events: tuple[SwingReferenceEvent, ...]
    rejected_proofs: tuple[RejectedSwingProof, ...]
    knowledge_basis: Literal["logical_reconstruction_not_past_publication"] = (
        "logical_reconstruction_not_past_publication"
    )
    interpretation: Literal["reference_lifecycles_not_named_patterns_or_direction_votes"] = (
        "reference_lifecycles_not_named_patterns_or_direction_votes"
    )

    @model_validator(mode="after")
    def source_and_identity(self):
        source = self.source_checkpoint
        if len(self.candles) != source.context.closed_bars:
            raise ValueError("swing_reference_source_tape_invalid")
        for item in source.buffer:
            index = (
                item.candle.ts_open - source.context.origin_open_ms
            ) // source.context.series.duration_ms
            if self.candles[index] != item.candle:
                raise ValueError("swing_reference_source_tail_mismatch")
        if self.frame_id != lifecycle_frame_id(self.model_dump(mode="json")):
            raise ValueError("swing_reference_frame_identity_invalid")
        return self


def lifecycle_frame_id(payload):
    body = {key: value for key, value in payload.items() if key != "frame_id"}
    body["source_checkpoint"] = dict(body["source_checkpoint"])
    context = dict(body["source_checkpoint"]["context"])
    for key in ("source_available_at", "as_of", "reconstructed_at"):
        context.pop(key, None)
    body["source_checkpoint"]["context"] = context
    return "swing-reference-frame:" + digest(body)
