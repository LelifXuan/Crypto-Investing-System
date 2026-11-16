"""Finite descriptive context; no execution, confidence or monetary fields."""

from typing import Annotated, Literal

from pydantic import Field, model_validator

from app.schemas.research import ResearchModel

Text = Annotated[str, Field(max_length=3000)]
Direction = Literal["up", "down", "mixed", "unknown"]


class PrimarySystemContext(ResearchModel):
    version: Literal["research-primary-context-v1"]
    state: Literal[
        "aligned_up",
        "aligned_down",
        "rebound_in_bearish_background",
        "pullback_in_bullish_background",
        "upside_transition",
        "downside_transition",
        "fast_consolidation_in_uptrend",
        "fast_consolidation_in_downtrend",
        "two_system_transition",
        "incomplete",
    ]
    ema: Direction
    vegas: Direction
    title: Text
    explanation: Text
    known: bool
    filter: Literal["no_short", "no_long", "none"]

    @model_validator(mode="after")
    def consistent_filter(self):
        expected = {"up": "no_short", "down": "no_long"}.get(self.vegas, "none")
        if self.filter != expected or self.known != ("unknown" not in (self.ema, self.vegas)):
            raise ValueError("primary_context_filter_or_coverage_invalid")
        return self


class PrimaryTechnicalContext(ResearchModel):
    state: Literal["unknown", "with", "against", "conflicting", "partial"]
    text: Text
    family: Literal["same_price_volume_input"]


class PrimaryPathContext(ResearchModel):
    state: Literal[
        "invalidated",
        "vegas_filtered",
        "structure_and_participation",
        "structure_observed",
        "price_and_participation",
        "participation_observed",
        "challenged",
        "conditions_incomplete",
    ]
    role: Literal["continuation", "reversal", "directional_probe"]
    direction: Literal["up", "down"]
    technical: PrimaryTechnicalContext
    flow: Literal["with", "against", "divergent_or_balanced", "unknown"]
    evidence: Annotated[tuple[Text, ...], Field(max_length=5)]


class PrimaryPath(PrimaryPathContext):
    side: Literal["long", "short"]


class PrimaryPriceContext(ResearchModel):
    state: Literal[
        "weak_position_repair",
        "strong_position_retreat",
        "upside_price_agreement",
        "downside_price_agreement",
        "position_momentum_conflict",
        "partial_price_context",
        "unknown",
    ]
    title: Text
    text: Text
    family: Literal["same_price_volume_input"]


class ResearchPrimaryContext(ResearchModel):
    version: Literal["research-primary-context-v1"]
    availability: Literal["current", "unavailable"]
    fourHour: PrimarySystemContext
    daily: PrimarySystemContext
    paths: Annotated[tuple[PrimaryPath, ...], Field(min_length=2, max_length=2)] | None = None
    priceContext: PrimaryPriceContext | None = None
    focus: Literal["long", "short", "unresolved"] | None = None
    classification: (
        Literal[
            "structure_priority",
            "reversal_evidence",
            "continuation_evidence",
            "two_paths_unresolved",
            "directional_evidence",
        ]
        | None
    ) = None
