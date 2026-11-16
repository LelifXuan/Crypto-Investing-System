"""Versioned account-free experiment contracts; no execution authority."""

from datetime import datetime
from decimal import localcontext
from typing import Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from app.schemas.research import (
    ExactResearchDecimal,
    ResearchHistory,
    ResearchModel,
    ResearchSeries,
)
from app.schemas.research_experiment_common import ExperimentWindow, Family
from app.schemas.research_opportunity import ALLOCATION_FRACTIONS, OpportunityAllocationPolicy
from app.schemas.research_strategy_aggregate import StrategyAggregateCost
from app.schemas.research_strategy_liquid import LiquidStrategyParameters
from app.schemas.research_strategy_sources import StrategyPriceFilters


class OpportunityExperimentArm(ResearchModel):
    parameters: LiquidStrategyParameters
    filters: StrategyPriceFilters


class OpportunityExperimentProtocol(ResearchModel):
    version: Literal["opportunity-experiment-protocol-v1"] = "opportunity-experiment-protocol-v1"
    campaign_id: UUID
    declared_previous_attempts: int = Field(ge=0, strict=True)
    cohort: Literal["prospective_pit", "archive_prefix_diagnostic"]
    universe: tuple[ResearchSeries, ...] = Field(min_length=1, max_length=16)
    development: ExperimentWindow
    validation: ExperimentWindow
    test: ExperimentWindow
    arms: tuple[OpportunityExperimentArm, ...] = Field(min_length=3, max_length=3)
    direction: Literal["long", "short"]
    costs: StrategyAggregateCost
    allocation_policy: OpportunityAllocationPolicy
    formation_window_days: Literal[7, 14, 28]
    maximum_outcome_bars: int = Field(ge=1, le=5000, strict=True)
    embargo_bars: int = Field(ge=0, le=5000, strict=True)
    minimum_time_groups: int = Field(ge=1, strict=True)
    primary_result: Literal["paired_unlevered_normalized_net_return_percent"] = (
        "paired_unlevered_normalized_net_return_percent"
    )
    return_basis: Literal["total_modeled_entry_notional_without_leverage"] = (
        "total_modeled_entry_notional_without_leverage"
    )
    allocation_effect: Literal["not_evaluated_user_leverage_unknown"] = (
        "not_evaluated_user_leverage_unknown"
    )
    probability_evaluation: Literal["not_calibrated"] = "not_calibrated"
    authority: Literal["none"] = "none"

    @model_validator(mode="after")
    def comparable(self):
        if (
            not self.development.end
            <= self.validation.start
            < self.validation.end
            <= self.test.start
        ):
            raise ValueError("opportunity_experiment_windows_overlap_or_unordered")
        if len({value.key for value in self.universe}) != len(self.universe):
            raise ValueError("opportunity_experiment_universe_duplicate")
        arms = {arm.parameters.family: arm for arm in self.arms}
        if set(arms) != {"price_breakout", "compression_breakout", "left_trial"}:
            raise ValueError("opportunity_experiment_three_distinct_arms_required")
        baseline = arms["price_breakout"]
        shared = (
            "stop_atr",
            "wait_bars",
            "holding_bars",
            "first_target_r",
            "final_target_r",
            "first_exit_fraction",
            "trail_atr",
            "cooldown_bars",
            "max_attempts",
        )
        for arm in self.arms:
            if any(getattr(arm.parameters, k) != getattr(baseline.parameters, k) for k in shared):
                raise ValueError("opportunity_experiment_common_exit_or_horizon_mismatch")
            if any(
                getattr(arm.filters, k) != getattr(baseline.filters, k)
                for k in ("require_trigger_alignment", "maximum_price_lag_bars")
            ):
                raise ValueError("opportunity_experiment_common_direction_filter_mismatch")
            p = arm.parameters
            required = p.wait_bars + p.max_attempts * (p.holding_bars + p.cooldown_bars + 2)
            if self.maximum_outcome_bars < required:
                raise ValueError("opportunity_experiment_registered_horizon_too_short")
        compression = arms["compression_breakout"].parameters
        if any(
            getattr(compression, k) != getattr(baseline.parameters, k)
            for k in ("buffer_atr", "max_chase_atr", "zone_fraction")
        ):
            raise ValueError("opportunity_experiment_breakout_geometry_mismatch")
        return self


class OpportunityExperimentRegistration(ResearchModel):
    recorded_at: datetime
    protocol: OpportunityExperimentProtocol

    @field_validator("recorded_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def clock(self):
        if self.protocol.cohort == "prospective_pit":
            if self.protocol.test.start < self.recorded_at:
                raise ValueError("opportunity_experiment_test_must_follow_registration")
        elif self.protocol.test.end > self.recorded_at:
            raise ValueError("opportunity_experiment_diagnostic_window_not_historical")
        return self


class OpportunityExperimentEpisode(ResearchModel):
    episode_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    series: ResearchSeries
    price_snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    decision_at: datetime
    inputs_known_at: datetime

    @field_validator("decision_at", "inputs_known_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)


class OpportunityExperimentOutcome(OpportunityExperimentEpisode):
    arm: Family
    parameters_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    filters_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    costs_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    allocation_policy: OpportunityAllocationPolicy
    recommended_percent: ExactResearchDecimal | None = Field(ge=0, le=20)
    direction: Literal["long", "short"]
    simulation_version: Literal["liquid-aggregate-strategy-simulation-v1"] = (
        "liquid-aggregate-strategy-simulation-v1"
    )
    outcome_known_at: datetime
    outcome_end_at: datetime | None
    status: Literal[
        "completed",
        "no_trade",
        "open",
        "waiting",
        "source_unavailable",
        "ambiguous",
        "coverage_gap",
        "unexecutable",
    ]
    net_return_percent: ExactResearchDecimal | None
    no_trade_reason: Literal["qualification_false", "entry_expired", "entry_cancelled"] | None = (
        None
    )

    @field_validator("outcome_known_at", "outcome_end_at")
    @classmethod
    def utc_result(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None

    @model_validator(mode="after")
    def result(self):
        if self.outcome_known_at < max(self.decision_at, self.inputs_known_at):
            raise ValueError("opportunity_experiment_result_precedes_required_inputs")
        if (
            self.outcome_end_at is not None
            and not self.decision_at <= self.outcome_end_at <= self.outcome_known_at
        ):
            raise ValueError("opportunity_experiment_result_clock_invalid")
        with localcontext() as context:
            context.prec = 416
            tier = self.allocation_policy.cap_percent * ALLOCATION_FRACTIONS[self.arm]
        if self.recommended_percent not in (None, 0, tier):
            raise ValueError("opportunity_experiment_allocation_not_registered_tier")
        if self.status == "completed":
            if (
                self.net_return_percent is None
                or self.outcome_end_at is None
                or self.no_trade_reason
            ):
                raise ValueError("opportunity_experiment_completed_result_incomplete")
            if self.recommended_percent != tier:
                raise ValueError("opportunity_experiment_completed_allocation_mismatch")
        elif self.status == "no_trade":
            if (
                self.net_return_percent != 0
                or self.no_trade_reason is None
                or self.outcome_end_at is None
            ):
                raise ValueError("opportunity_experiment_no_trade_requires_known_zero_and_reason")
            expected = 0 if self.no_trade_reason == "qualification_false" else tier
            if self.recommended_percent != expected:
                raise ValueError("opportunity_experiment_no_trade_allocation_mismatch")
        elif self.net_return_percent is not None or self.no_trade_reason is not None:
            raise ValueError("opportunity_experiment_unknown_cannot_be_zero_or_completed")
        return self
