"""Versioned geometric envelopes, not breakout forecasts or trade permission."""

from decimal import Decimal
from fractions import Fraction
from typing import Literal

from pydantic import Field, model_validator

from app.schemas.research import ResearchModel
from app.schemas.research_swing import ResearchSwingContext, SwingDegree
from app.schemas.research_swing_lifecycle import digest

EnvelopeFamily = Literal[
    "rectangle",
    "ascending_channel",
    "descending_channel",
    "ascending_triangle",
    "descending_triangle",
    "symmetric_triangle",
    "rising_wedge",
    "falling_wedge",
    "broadening_triangle",
    "ascending_broadening_wedge",
    "descending_broadening_wedge",
]


class ExactRatio(ResearchModel):
    numerator: str = Field(pattern=r"^-?(0|[1-9][0-9]{0,999})$")
    denominator: str = Field(pattern=r"^[1-9][0-9]{0,999}$")

    @model_validator(mode="after")
    def reduced(self):
        number = self.value()
        if str(number.numerator) != self.numerator or str(number.denominator) != self.denominator:
            raise ValueError("envelope_rational_not_canonical")
        return self

    def value(self):
        return Fraction(int(self.numerator), int(self.denominator))

    @classmethod
    def of(cls, number):
        if isinstance(number, bool) or not isinstance(number, (str, int, Decimal, Fraction)):
            raise ValueError("envelope_rational_requires_exact_input")
        number = Fraction(number)
        return cls(numerator=str(number.numerator), denominator=str(number.denominator))


class EnvelopeRules(ResearchModel):
    version: Literal["confirmed-envelope-six-v1"] = "confirmed-envelope-six-v1"
    seed: Literal["six_latest_confirmed_alternating_anchors_three_each_side"] = (
        "six_latest_confirmed_alternating_anchors_three_each_side"
    )
    arithmetic: Literal["exact_rational_OLS_fixed_at_formation"] = (
        "exact_rational_OLS_fixed_at_formation"
    )
    tolerance: Literal["max_half_max_seed_ATR_or_last_anchor_price_0.001"] = (
        "max_half_max_seed_ATR_or_last_anchor_price_0.001"
    )
    minimum_span_bars: Literal[12] = 12
    minimum_wick_coverage: Literal["9/10"] = "9/10"
    minimum_core_width: Literal["strictly_greater_than_two_tolerances"] = (
        "strictly_greater_than_two_tolerances"
    )
    formation: Literal["all_seed_to_formation_closes_inside_outer_bands"] = (
        "all_seed_to_formation_closes_inside_outer_bands"
    )
    boundary_clock: Literal["bar_open_coordinates_observed_after_close"] = (
        "bar_open_coordinates_observed_after_close"
    )
    extension: Literal["confirmed_touches_append_without_refitting"] = (
        "confirmed_touches_append_without_refitting"
    )
    repeated_geometry: Literal["same_degree_same_affine_live_episode_keeps_first_fit"] = (
        "same_degree_same_affine_live_episode_keeps_first_fit"
    )
    relation_version: Literal["confirmed-envelope-relations-v1"] = "confirmed-envelope-relations-v1"
    nested_minimum_span_ratio: Literal["3/2"] = "3/2"
    nested_minimum_band_width_ratio: Literal["5/4"] = "5/4"
    projection_horizon: Literal["one_seed_span_without_boundary_contact_then_unverified"] = (
        "one_seed_span_without_boundary_contact_then_unverified"
    )
    retest: Literal["later_bar_band_touch_and_strict_new_side_close"] = (
        "later_bar_band_touch_and_strict_new_side_close"
    )
    qualification: Literal["unvalidated_research_geometry_not_a_price_forecast"] = (
        "unvalidated_research_geometry_not_a_price_forecast"
    )


class EnvelopeLine(ResearchModel):
    role: Literal["upper", "lower"]
    origin_open_ms: int = Field(ge=0, strict=True)
    duration_ms: Literal[14400000, 86400000]
    price: ExactRatio
    slope_per_bar: ExactRatio

    def at(self, open_ms):
        return self.price.value() + self.slope_per_bar.value() * (
            Fraction(open_ms - self.origin_open_ms, self.duration_ms)
        )


class EnvelopeModel(ResearchModel):
    model_id: str = Field(pattern=r"^research-envelope:[0-9a-f]{64}$")
    fit_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    geometry_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    family: EnvelopeFamily
    degree: SwingDegree
    seed_anchor_ids: tuple[str, str, str, str, str, str]
    touch_anchor_ids: tuple[str, ...] = Field(min_length=6)
    upper: EnvelopeLine
    lower: EnvelopeLine
    tolerance: ExactRatio
    slope_bias: Literal["up", "down", "flat", "mixed"]
    first_open_ms: int = Field(ge=0, strict=True)
    seed_last_open_ms: int = Field(ge=0, strict=True)
    last_touch_open_ms: int = Field(ge=0, strict=True)
    last_boundary_touch_open_ms: int = Field(ge=0, strict=True)
    projection_span_bars: int = Field(ge=12, strict=True)
    formed_close_ms: int = Field(ge=0, strict=True)
    phase: Literal[
        "valid", "closed_break", "retest_pending", "retest_held", "reclaimed", "ended", "unverified"
    ]
    break_side: Literal["upper", "lower"] | None = None
    break_close_ms: int | None = Field(default=None, ge=0, strict=True)
    retest_touch_close_ms: int | None = Field(default=None, ge=0, strict=True)
    retest_held_close_ms: int | None = Field(default=None, ge=0, strict=True)
    reclaimed_close_ms: int | None = Field(default=None, ge=0, strict=True)
    ended_close_ms: int | None = Field(default=None, ge=0, strict=True)
    end_reason: Literal["boundary_bands_converged_or_nonpositive"] | None = None
    unverified_close_ms: int | None = Field(default=None, ge=0, strict=True)
    verification_gap: Literal["no_boundary_contact_within_seed_span"] | None = None
    interpretation: Literal["geometry_validity_is_not_trend_or_trade_activation"] = (
        "geometry_validity_is_not_trend_or_trade_activation"
    )


class EnvelopeEvent(ResearchModel):
    event_id: str = Field(pattern=r"^envelope-event:[0-9a-f]{64}$")
    model_id: str = Field(pattern=r"^research-envelope:[0-9a-f]{64}$")
    kind: Literal[
        "formed",
        "anchor_extended",
        "boundary_touch",
        "wick_cross",
        "closed_break",
        "retest_touch",
        "retest_held",
        "break_reclaimed",
        "retest_lost",
        "geometry_ended",
        "projection_unverified",
    ]
    close_ms: int = Field(ge=0, strict=True)
    bar_input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    side: Literal["upper", "lower"] | None = None
    anchor_id: str | None = Field(default=None, pattern=r"^swing-anchor:[0-9a-f]{64}$")
    boundary_price: ExactRatio | None = None

    @model_validator(mode="after")
    def identity(self):
        if self.event_id != "envelope-event:" + digest(
            self.model_dump(mode="json", exclude={"event_id"})
        ):
            raise ValueError("envelope_event_identity_invalid")
        return self


class RejectedEnvelopeSeed(ResearchModel):
    seed_id: str = Field(pattern=r"^envelope-seed:[0-9a-f]{64}$")
    degree: SwingDegree
    anchor_ids: tuple[str, str, str, str, str, str]
    observed_close_ms: int = Field(ge=0, strict=True)
    reason: Literal[
        "short_span",
        "touch_fit",
        "unclassified",
        "prebroken",
        "narrow_or_expired",
        "wick_coverage",
        "prior_episode_broken",
        "frozen_geometry_touch_mismatch",
        "projection_horizon_exhausted",
    ]
    first_violation_close_ms: int | None = Field(default=None, ge=0, strict=True)


class EnvelopeSeedAssignment(ResearchModel):
    seed_id: str = Field(pattern=r"^envelope-seed:[0-9a-f]{64}$")
    degree: SwingDegree
    anchor_ids: tuple[str, str, str, str, str, str]
    model_id: str = Field(pattern=r"^research-envelope:[0-9a-f]{64}$")
    observed_close_ms: int = Field(ge=0, strict=True)


class EnvelopeRelation(ResearchModel):
    relation_id: str = Field(pattern=r"^envelope-relation:[0-9a-f]{64}$")
    left_id: str = Field(pattern=r"^research-envelope:[0-9a-f]{64}$")
    right_id: str = Field(pattern=r"^research-envelope:[0-9a-f]{64}$")
    kind: Literal["equivalent", "nested", "contained", "overlap"]
    time_contains: Literal["left", "right", "equal", "none"]
    geometry_contains: Literal["left", "right", "equal", "none"]
    opposing_slope: bool
    observed_close_ms: int = Field(ge=0, strict=True)
    overlap_first_open_ms: ExactRatio
    overlap_last_open_ms: ExactRatio
    interpretation: Literal["same_series_geometry_not_independent_direction_votes"] = (
        "same_series_geometry_not_independent_direction_votes"
    )


class EnvelopeFrame(ResearchModel):
    schema_version: Literal["research-envelope-frame-v1"] = "research-envelope-frame-v1"
    rules: EnvelopeRules = Field(default_factory=EnvelopeRules)
    frame_id: str = Field(pattern=r"^envelope-frame:[0-9a-f]{64}$")
    source_frame_id: str = Field(pattern=r"^swing-reference-frame:[0-9a-f]{64}$")
    source: ResearchSwingContext
    lineage_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    models: tuple[EnvelopeModel, ...]
    events: tuple[EnvelopeEvent, ...]
    rejected_seeds: tuple[RejectedEnvelopeSeed, ...]
    seed_assignments: tuple[EnvelopeSeedAssignment, ...]
    relations: tuple[EnvelopeRelation, ...]
    knowledge_basis: Literal["logical_reconstruction_not_past_publication"] = (
        "logical_reconstruction_not_past_publication"
    )

    @model_validator(mode="after")
    def identity(self):
        if self.frame_id != envelope_frame_id(self.model_dump(mode="json")):
            raise ValueError("envelope_frame_identity_invalid")
        return self


class EnvelopeProjection(ResearchModel):
    frame_id: str = Field(pattern=r"^envelope-frame:[0-9a-f]{64}$")
    source_frame_id: str = Field(pattern=r"^swing-reference-frame:[0-9a-f]{64}$")
    first_open_ms: int = Field(ge=0, strict=True)
    last_open_ms: int = Field(ge=0, strict=True)
    models: tuple[EnvelopeModel, ...]
    relations: tuple[EnvelopeRelation, ...]
    interpretation: Literal["original_coordinates_and_current_lifecycle_without_refitting"] = (
        "original_coordinates_and_current_lifecycle_without_refitting"
    )


def envelope_frame_id(payload):
    body = {key: value for key, value in payload.items() if key != "frame_id"}
    body["source"] = dict(body["source"])
    for key in ("source_available_at", "as_of", "reconstructed_at"):
        body["source"].pop(key, None)
    return "envelope-frame:" + digest(body)
