"""Account-free opportunity allocation; the owner decides the actual trade."""

from datetime import datetime
from decimal import Decimal, localcontext
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.research import ExactResearchDecimal, ResearchHistory, ResearchModel
from app.schemas.research_momentum import MomentumDecimal
from app.schemas.research_strategy_aggregate import StrategyAggregateCost
from app.schemas.research_strategy_contract import StrategyLevels
from app.schemas.research_strategy_instrument import (
    StrategyInstrumentProjection,
    StrategyInstrumentRequest,
)
from app.schemas.research_strategy_liquid import LiquidStrategyParameters
from app.schemas.research_strategy_sources import (
    StrategyPriceFilters,
    StrategyPriceQualification,
    StrategySourceSelection,
)

ALLOCATION_FRACTIONS = {
    "left_trial": Decimal("0.25"),
    "price_breakout": Decimal("0.5"),
    "compression_breakout": Decimal("1"),
}


class OpportunityAllocationPolicy(ResearchModel):
    version: Literal["opportunity-allocation-policy-v1"] = "opportunity-allocation-policy-v1"
    cap_percent: MomentumDecimal = Field(ge=0, le=20)
    basis: Literal["capital_or_margin_fraction_of_total_assets"] = (
        "capital_or_margin_fraction_of_total_assets"
    )
    calibration: Literal["rule_based_not_backtest_optimized"] = "rule_based_not_backtest_optimized"


class ResearchOpportunityTerms(ResearchModel):
    version: Literal["research-opportunity-terms-v1"] = "research-opportunity-terms-v1"
    sources: StrategySourceSelection
    instrument: StrategyInstrumentRequest
    filters: StrategyPriceFilters
    parameters: LiquidStrategyParameters
    direction: Literal["long", "short"]
    costs: StrategyAggregateCost
    allocation_policy: OpportunityAllocationPolicy
    thesis: str = Field(min_length=1, max_length=2000)

    @field_validator("thesis")
    @classmethod
    def text(cls, value):
        if not value.strip():
            raise ValueError("strategy_meaningful_text_required")
        return value

    @model_validator(mode="after")
    def scope(self):
        if (
            self.sources.series != self.instrument.series
            or self.sources.as_of != self.instrument.as_of
        ):
            raise ValueError("strategy_price_and_instrument_scope_or_cutoff_mismatch")
        return self


class OpportunityAllocation(ResearchModel):
    version: Literal["opportunity-allocation-v1"] = "opportunity-allocation-v1"
    status: Literal["conditional", "no_allocation", "unavailable"]
    recommended_percent: ExactResearchDecimal | None = Field(ge=0, le=20)
    policy: OpportunityAllocationPolicy
    family: Literal["left_trial", "price_breakout", "compression_breakout"]
    activation: Literal["only_after_registered_entry_conditions"] = (
        "only_after_registered_entry_conditions"
    )
    account_data: Literal["not_read"] = "not_read"
    leverage: Literal["user_decides_not_inferred"] = "user_decides_not_inferred"

    @model_validator(mode="after")
    def percentage(self):
        with localcontext() as context:
            context.prec = 416
            expected = (
                self.policy.cap_percent * ALLOCATION_FRACTIONS[self.family]
                if self.status == "conditional"
                else Decimal(0)
                if self.status == "no_allocation"
                else None
            )
        if self.recommended_percent != expected:
            raise ValueError("opportunity_allocation_percentage_invalid")
        return self


class ResearchOpportunityProposal(ResearchModel):
    version: Literal["research-opportunity-proposal-v1"] = "research-opportunity-proposal-v1"
    terms: ResearchOpportunityTerms
    generated_at: datetime
    status: Literal["ready_for_opportunity_decision", "blocked", "source_unavailable"]
    system_availability: Literal["ready", "stale", "unavailable"]
    blockers: tuple[str, ...] = Field(max_length=40)
    price_qualification: StrategyPriceQualification
    instrument_projection: StrategyInstrumentProjection
    levels: StrategyLevels | None
    allocation: OpportunityAllocation
    auxiliary_qualification: Literal["not_evaluated"] = "not_evaluated"
    execution_authority: Literal["none"] = "none"

    @field_validator("generated_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def binding(self):
        if (
            self.price_qualification.selection != self.terms.sources
            or self.price_qualification.filters != self.terms.filters
            or self.instrument_projection.request != self.terms.instrument
            or self.allocation.policy != self.terms.allocation_policy
            or self.allocation.family != self.terms.parameters.family
        ):
            raise ValueError("opportunity_proposal_input_binding_invalid")
        if self.levels is not None and (
            self.levels.series != self.terms.sources.series
            or self.levels.price_snapshot_id != self.terms.sources.snapshot_id
            or self.levels.direction != self.terms.direction
            or self.instrument_projection.instrument is None
            or self.levels.instrument_source_document
            != self.instrument_projection.instrument.source_document
        ):
            raise ValueError("opportunity_level_scope_or_direction_invalid")
        if self.status == "ready_for_opportunity_decision":
            if (
                self.blockers
                or self.levels is None
                or self.system_availability != "ready"
                or self.price_qualification.status != "price_qualified"
                or self.instrument_projection.status != "available"
                or self.allocation.status != "conditional"
            ):
                raise ValueError("opportunity_ready_proposal_incomplete")
        elif not self.blockers or self.allocation.status == "conditional":
            raise ValueError("opportunity_blocked_requires_reason")
        if self.system_availability != "ready" and self.allocation.recommended_percent is not None:
            raise ValueError("opportunity_source_failure_is_not_zero_allocation")
        return self
