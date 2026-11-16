"""Actual fitting inputs, separate from display endpoints and candidate IDs."""

import hashlib
import json
from datetime import datetime
from fractions import Fraction
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.research import ExactResearchDecimal, ResearchHistory, ResearchModel
from app.schemas.research_classic import ResearchClassicFrame

Digest = str


def model_digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def rational(value):
    """Exact numeric identity, unaffected by trailing zero text or Decimal context."""
    value = Fraction(value)
    return str(value.numerator), str(value.denominator)


class ClassicFitAnchor(ResearchModel):
    open_ms: int = Field(ge=0, strict=True)
    kind: Literal["high", "low"]
    price: ExactResearchDecimal = Field(gt=0)


class ClassicFitEquation(ResearchModel):
    role: Literal["upper", "lower"]
    reference_open_ms: int = Field(ge=0, strict=True)
    price_numerator: str = Field(pattern=r"^-?[0-9]{1,1000}$")
    price_denominator: str = Field(pattern=r"^[1-9][0-9]{0,999}$")
    slope_numerator: str = Field(pattern=r"^-?[0-9]{1,1000}$")
    slope_denominator: str = Field(pattern=r"^[1-9][0-9]{0,999}$")

    def price_at(self, open_ms):
        return Fraction(int(self.price_numerator), int(self.price_denominator)) + Fraction(
            int(self.slope_numerator), int(self.slope_denominator)
        ) * (open_ms - self.reference_open_ms)


def boundary_equations(frame, anchors):
    reference = min(p.open_ms for p in anchors)
    result = []
    for line in frame.primary.lines:
        first, last = line.points
        slope = (Fraction(last.price) - Fraction(first.price)) / (last.open_ms - first.open_ms)
        price = Fraction(first.price) + slope * (reference - first.open_ms)
        result.append(
            ClassicFitEquation(
                role=line.role,
                reference_open_ms=reference,
                price_numerator=str(price.numerator),
                price_denominator=str(price.denominator),
                slope_numerator=str(slope.numerator),
                slope_denominator=str(slope.denominator),
            )
        )
    return tuple(result)


class ClassicFitBasis(ResearchModel):
    version: Literal["classic-fit-basis-v1"] = "classic-fit-basis-v1"
    family: str = Field(min_length=1, max_length=64)
    anchors: tuple[ClassicFitAnchor, ...] = Field(min_length=4, max_length=48)
    equations: tuple[ClassicFitEquation, ClassicFitEquation]
    model_id: Digest = Field(pattern=r"^[0-9a-f]{64}$")
    fit_id: Digest = Field(pattern=r"^[0-9a-f]{64}$")


def basis_ids(frame, family, anchors, equations):
    # No publication ID, fit price, display window edge, rank, phase or label in
    # model_id. A price revision is diagnosed separately using overlap OHLC.
    identity = model_digest(
        {
            "version": "classic-fit-basis-v1",
            "series": frame.series.model_dump(),
            "method": (frame.formula_version, frame.detector_version, frame.geometry_version),
            "family": family,
            "anchors": [(p.open_ms, p.kind) for p in anchors],
        }
    )
    fit = model_digest(
        {
            "model_id": identity,
            "prices": [rational(p.price) for p in anchors],
            "equations": [line.model_dump() for line in equations],
        }
    )
    return identity, fit


class ClassicPriceStamp(ResearchModel):
    open_ms: int = Field(ge=0, strict=True)
    ohlc_hash: Digest = Field(pattern=r"^[0-9a-f]{64}$")


class ResearchClassicModelFrame(ResearchModel):
    classic: ResearchClassicFrame
    history_document: Digest = Field(pattern=r"^[0-9a-f]{64}$")
    last_close: ExactResearchDecimal = Field(gt=0)
    samples: tuple[ClassicPriceStamp, ...] = Field(min_length=1, max_length=180)
    status: Literal["ready", "frame_unavailable", "no_unique_fit", "unsupported_anchor"]
    basis: ClassicFitBasis | None = None

    @model_validator(mode="after")
    def identity(self):
        f, b = self.classic, self.basis
        opens = [p.open_ms for p in self.samples]
        if (
            (b is not None) != (self.status == "ready")
            or opens != sorted(set(opens))
            or len(opens) != f.window_bars
            or opens[0] != f.window_first_open_ms
            or opens[-1] + f.series.duration_ms != f.event_time_ms
        ):
            raise ValueError("research_classic_model_window_invalid")
        if b:
            keys = [(p.open_ms, p.kind) for p in b.anchors]
            family = (
                "rectangle"
                if f.primary and f.primary.pattern.startswith("rectangle_")
                else (f.primary.pattern if f.primary else None)
            )
            if (
                f.status != "ready"
                or b.family != family
                or keys != sorted(set(keys))
                or any(p.open_ms not in opens for p in b.anchors)
                or min(sum(p.kind == side for p in b.anchors) for side in ("high", "low")) < 2
                or b.equations != boundary_equations(f, b.anchors)
                or (b.model_id, b.fit_id) != basis_ids(f, b.family, b.anchors, b.equations)
                or f.primary.current
                and self.last_close != f.primary.boundary_close
            ):
                raise ValueError("research_classic_model_fit_identity_invalid")
        return self


class ClassicModelChange(ResearchModel):
    kind: Literal[
        "not_compared",
        "scope_changed",
        "method_changed",
        "input_revised",
        "same_close",
        "late_knowledge",
        "nonadjacent",
        "coverage_changed",
        "model_ended",
        "same_model_advanced",
        "same_model_refit",
        "rolling_reselection",
        "model_reselected",
    ]
    price_event: Literal[
        "none",
        "inside_held",
        "crossed_above",
        "crossed_below",
        "returned_inside",
        "held_above",
        "held_below",
        "touched_upper",
        "touched_lower",
    ] = "none"
    previous_position: Literal["above", "at_upper", "inside", "at_lower", "below"] | None = None
    current_position: Literal["above", "at_upper", "inside", "at_lower", "below"] | None = None
    price_basis: Literal["previous_frozen_model"] | None = None
    summary: str = Field(max_length=1000)

    @model_validator(mode="after")
    def comparable(self):
        if self.price_event != "none" and (
            self.kind not in {"same_model_advanced", "same_model_refit"}
            or self.previous_position is None
            or self.current_position is None
            or self.price_basis != "previous_frozen_model"
        ):
            raise ValueError("research_classic_model_uncomparable_event")
        return self


class ResearchClassicModelComparison(ResearchModel):
    schema_version: Literal["research-classic-model-comparison-v1"] = (
        "research-classic-model-comparison-v1"
    )
    as_of: datetime
    previous_as_of: datetime | None = None
    current: ResearchClassicModelFrame
    previous: ResearchClassicModelFrame | None = None
    change: ClassicModelChange

    @field_validator("as_of", "previous_as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None

    @model_validator(mode="after")
    def known_clocks(self):
        if (self.previous is None) != (self.previous_as_of is None):
            raise ValueError("research_classic_model_previous_clock_missing")
        for frame, cutoff in ((self.current, self.as_of), (self.previous, self.previous_as_of)):
            if frame and (
                max(frame.classic.source_available_at, frame.classic.source_published_at) > cutoff
                or frame.classic.event_time_ms > int(cutoff.timestamp() * 1000)
            ):
                raise ValueError("research_classic_model_input_not_known")
        if self.previous_as_of and self.previous_as_of > self.as_of:
            raise ValueError("research_classic_model_previous_cutoff_invalid")
        return self
