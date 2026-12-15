"""Versioned, read-only EMA/VEGAS confirmation and confirmed-swing price references."""

from decimal import Decimal
from typing import Literal

from pydantic import Field, model_validator

from app.schemas.research import ExactResearchDecimal, ResearchModel

Direction = Literal["bullish_alignment", "bearish_alignment", "mixed", "unavailable", "conflict"]
Maturity = Literal["ready", "warming", "immature", "missing"]


class ResearchSeedSensitivity(ResearchModel):
    status: Literal["converged", "sensitive", "unavailable"]
    max_weight: ExactResearchDecimal | None = Field(
        default=None,
        ge=0,
        le=1,
        description="First-price seed coefficient, not a price-error bound or probability",
    )
    tolerance: ExactResearchDecimal = Decimal("0.000001")
    basis: Literal["first_price"] = "first_price"
    decision_use: Literal["initial_value_diagnostic_only"] = "initial_value_diagnostic_only"


class ResearchSeedDiagnostics(ResearchModel):
    ema: ResearchSeedSensitivity
    vegas: ResearchSeedSensitivity


class ResearchTrendSystems(ResearchModel):
    formula_version: Literal[
        "ema-vegas-confirmation-v1",
        "ema-vegas-confirmation-v2",
        "ema-vegas-arrangement-v3",
        "ema-vegas-arrangement-v4",
    ] = "ema-vegas-confirmation-v2"
    ema_periods: tuple[int, int, int] = (30, 60, 90)
    vegas_reference_period: Literal[12] | None = 12
    ema_direction: Direction
    vegas_direction: Direction
    combined_direction: Direction
    ema_maturity: Maturity = Field(
        description="v3/v4: period sufficiency; v1/v2: original seed policy"
    )
    vegas_maturity: Maturity = Field(
        description="v3/v4: period sufficiency; v1/v2: original seed policy"
    )
    confirmed: bool = Field(
        description=(
            "v3/v4: both arrays ordered with complete periods and contiguous history; "
            "no entry permission"
        )
    )
    fast_lower: Decimal | None = None
    fast_upper: Decimal | None = None
    slow_lower: Decimal | None = None
    slow_upper: Decimal | None = None
    confirmation_basis: Literal["period_complete_arrangement"] | None = None
    price_vs_ema6: Literal["above", "below", "at", "unavailable"] = "unavailable"
    price_vs_ema30: Literal["above", "below", "at", "unavailable"] = "unavailable"
    seed_diagnostics: ResearchSeedDiagnostics | None = None
    history_contiguous: bool | None = None

    @model_validator(mode="after")
    def arrangement_contract(self):
        if self.formula_version not in ("ema-vegas-arrangement-v3", "ema-vegas-arrangement-v4"):
            return self
        version = self.formula_version.rsplit("-", 1)[-1]
        if (
            self.ema_periods != ((6, 24, 52) if version == "v4" else (30, 60, 90))
            or self.confirmation_basis != "period_complete_arrangement"
            or self.seed_diagnostics is None
            or self.history_contiguous is None
            or "warming" in (self.ema_maturity, self.vegas_maturity)
        ):
            raise ValueError(f"research_arrangement_{version}_basis_invalid")
        combined = (
            "unavailable"
            if "unavailable" in (self.ema_direction, self.vegas_direction)
            else self.ema_direction
            if self.ema_direction == self.vegas_direction
            else "mixed"
            if "mixed" in (self.ema_direction, self.vegas_direction)
            else "conflict"
        )
        confirmed = (
            combined in {"bullish_alignment", "bearish_alignment"}
            and self.ema_maturity == self.vegas_maturity == "ready"
            and self.history_contiguous
        )
        if self.combined_direction != combined or self.confirmed != confirmed:
            raise ValueError(f"research_arrangement_{version}_direction_invalid")
        return self


class FibonacciAnchor(ResearchModel):
    key: str
    role: Literal["support", "resistance"]
    price: Decimal
    anchor_open_ms: int
    confirmed_at_ms: int


class FibonacciPrice(ResearchModel):
    kind: Literal["retracement", "extension"]
    ratio: Decimal
    price: Decimal


class ResearchFibonacci(ResearchModel):
    formula_version: Literal["confirmed-swing-fibonacci-v1"] = "confirmed-swing-fibonacci-v1"
    selection: Literal["automatic", "manual"]
    direction: Literal["up", "down"] | None = None
    status: Literal["ready", "invalidated", "insufficient_structure"]
    extension_status: Literal["ready", "invalidated", "insufficient_structure"]
    anchors: tuple[FibonacciAnchor, ...] = ()
    available_anchors: tuple[FibonacciAnchor, ...] = ()
    levels: tuple[FibonacciPrice, ...] = ()
    note: str
    decision_use: Literal["reference_levels_require_structure_and_plan"] = (
        "reference_levels_require_structure_and_plan"
    )


class VegasContact(ResearchModel):
    channel: Literal["fast", "slow"]
    subject: Literal["price_range", "ema12"]
    relation: Literal["range_overlap", "inside", "crossed_between_closes"]
    approach: Literal["above", "below", "inside", "unknown"]
    lower: Decimal
    upper: Decimal


class ResearchVegasObservation(ResearchModel):
    formula_version: Literal["vegas-contact-observation-v1", "vegas-contact-observation-v2"] = (
        "vegas-contact-observation-v1"
    )
    timeframe: Literal["1d", "4h"]
    event_time_ms: int
    status: Literal["available", "history_insufficient", "legacy_profile"]
    maturity: Maturity
    excluded_direction: Literal["long", "short", "none", "unavailable"]
    contacts: tuple[VegasContact, ...] = ()
    decision_use: Literal["potential_stall_or_reversal_requires_confirmation"] = (
        "potential_stall_or_reversal_requires_confirmation"
    )


class ResearchTechnical(ResearchModel):
    systems: ResearchTrendSystems
    fibonacci: ResearchFibonacci
    vegas_observation: ResearchVegasObservation | None = None
