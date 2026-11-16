"""Versioned experiment contracts; no execution or probability authority."""

from datetime import datetime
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
from app.schemas.research_opportunity_experiment import OpportunityExperimentProtocol
from app.schemas.research_strategy import (
    meaningful_text,
    strategy_identity,
    strategy_payload_hash,
)
from app.schemas.research_strategy_aggregate import StrategyAggregateCost
from app.schemas.research_strategy_contract import (
    StrategyCostScenario,
    StrategyParameters,
)
from app.schemas.research_strategy_sources import StrategyPriceFilters


class ExperimentArm(ResearchModel):
    parameters: StrategyParameters
    filters: StrategyPriceFilters


class ResearchExperimentProtocol(ResearchModel):
    version: Literal["research-experiment-protocol-v1"] = "research-experiment-protocol-v1"
    campaign_id: UUID
    declared_previous_attempts: int = Field(ge=0, strict=True)
    cohort: Literal["prospective_pit", "archive_prefix_diagnostic"]
    universe: tuple[ResearchSeries, ...] = Field(min_length=1, max_length=16)
    development: ExperimentWindow
    validation: ExperimentWindow
    test: ExperimentWindow
    arms: tuple[ExperimentArm, ...] = Field(min_length=3, max_length=3)
    direction: Literal["long", "short"]
    costs: StrategyCostScenario | StrategyAggregateCost
    formation_window_days: Literal[7, 14, 28]
    common_risk_budget_usdt: ExactResearchDecimal = Field(gt=0)
    maximum_outcome_bars: int = Field(ge=1, le=5000, strict=True)
    embargo_bars: int = Field(ge=0, le=5000, strict=True)
    minimum_time_groups: int = Field(ge=1, strict=True)
    primary_result: Literal["paired_market_scenario_net_per_common_risk"] = (
        "paired_market_scenario_net_per_common_risk"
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
            raise ValueError("experiment_windows_overlap_or_unordered")
        if len({value.key for value in self.universe}) != len(self.universe):
            raise ValueError("experiment_universe_duplicate")
        arms = {arm.parameters.family: arm for arm in self.arms}
        if set(arms) != {"price_breakout", "compression_breakout", "left_trial"}:
            raise ValueError("experiment_three_distinct_arms_required")
        baseline = arms["price_breakout"]
        # Entry geometry differs for a left trial. Exit, risk and observation
        # horizons stay common, or a difference cannot be credited to entry selection.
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
                raise ValueError("experiment_common_exit_or_horizon_mismatch")
            if (
                arm.filters.require_trigger_alignment != baseline.filters.require_trigger_alignment
                or arm.filters.maximum_price_lag_bars != baseline.filters.maximum_price_lag_bars
            ):
                raise ValueError("experiment_common_direction_filter_mismatch")
            p = arm.parameters
            required = p.wait_bars + p.max_attempts * (p.holding_bars + p.cooldown_bars + 2)
            if self.maximum_outcome_bars < required:
                raise ValueError("experiment_registered_horizon_too_short")
        compression = arms["compression_breakout"].parameters
        if any(
            getattr(compression, k) != getattr(baseline.parameters, k)
            for k in ("buffer_atr", "max_chase_atr", "zone_fraction")
        ):
            raise ValueError("experiment_breakout_geometry_mismatch")
        return self


class ExperimentRegistration(ResearchModel):
    recorded_at: datetime
    protocol: ResearchExperimentProtocol | OpportunityExperimentProtocol

    @field_validator("recorded_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def clock(self):
        if self.protocol.cohort == "prospective_pit":
            if self.protocol.test.start < self.recorded_at:
                raise ValueError("experiment_test_must_follow_registration")
        elif self.protocol.test.end > self.recorded_at:
            raise ValueError("experiment_diagnostic_window_not_historical")
        return self


class ExperimentOutcome(ResearchModel):
    episode_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    arm: Family
    parameters_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    filters_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    costs_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    direction: Literal["long", "short"]
    common_risk_budget_usdt: ExactResearchDecimal = Field(gt=0)
    simulation_version: Literal[
        "strategy-execution-simulation-v1", "aggregate-strategy-simulation-v1"
    ]
    series: ResearchSeries
    price_snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    decision_at: datetime
    inputs_known_at: datetime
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
    net_pnl_scenario: ExactResearchDecimal | None
    no_trade_reason: Literal["qualification_false", "entry_expired", "entry_cancelled"] | None = (
        None
    )

    @field_validator("decision_at", "inputs_known_at", "outcome_known_at", "outcome_end_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None

    @model_validator(mode="after")
    def result(self):
        if self.outcome_known_at < max(self.decision_at, self.inputs_known_at):
            raise ValueError("experiment_result_precedes_required_inputs")
        if self.outcome_end_at is not None and self.outcome_end_at < self.decision_at:
            raise ValueError("experiment_outcome_precedes_decision")
        if self.status == "completed":
            if self.net_pnl_scenario is None or self.outcome_end_at is None or self.no_trade_reason:
                raise ValueError("experiment_completed_result_incomplete")
        elif self.status == "no_trade":
            if (
                self.net_pnl_scenario != 0
                or self.no_trade_reason is None
                or self.outcome_end_at is None
            ):
                raise ValueError("experiment_no_trade_requires_known_zero_and_reason")
        elif self.net_pnl_scenario is not None or self.no_trade_reason is not None:
            raise ValueError("experiment_unknown_cannot_be_zero_or_completed")
        if self.outcome_end_at is not None and self.outcome_known_at < self.outcome_end_at:
            raise ValueError("experiment_result_not_yet_known")
        return self


class ExperimentWrite(ResearchModel):
    request_id: UUID
    expected_registration_id: str | None = Field(
        default=None, pattern=r"^research-experiment:[0-9a-f]{64}$"
    )
    reason: str = Field(min_length=1, max_length=500)
    protocol: ResearchExperimentProtocol | OpportunityExperimentProtocol

    _reason = field_validator("reason")(meaningful_text)


class OpportunityExperimentWrite(ExperimentWrite):
    """Public registration accepts only the account-free protocol.

    The generic write model remains for exact legacy archive reconstruction;
    new REST callers cannot reintroduce an account/risk-budget requirement.
    """

    protocol: OpportunityExperimentProtocol


class ExperimentRecord(ExperimentRegistration):
    version: Literal[
        "research-experiment-registration-v1", "research-experiment-registration-v2"
    ] = "research-experiment-registration-v1"
    registration_id: str = Field(pattern=r"^research-experiment:[0-9a-f]{64}$")
    previous_registration_id: str | None = Field(pattern=r"^research-experiment:[0-9a-f]{64}$")
    attempt_number: int = Field(ge=1, strict=True)
    tenant_id: str = Field(min_length=1, max_length=100)
    actor_id: str = Field(min_length=1, max_length=100)
    request: ExperimentWrite
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    protocol_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    attempt_audit: Literal["local_registry_plus_user_declared_external_attempts"] = (
        "local_registry_plus_user_declared_external_attempts"
    )

    @model_validator(mode="after")
    def identity(self):
        expected_version = (
            "research-experiment-registration-v2"
            if isinstance(self.protocol, OpportunityExperimentProtocol)
            else "research-experiment-registration-v1"
        )
        if (
            self.version != expected_version
            or self.registration_id
            != "research-experiment:" + strategy_identity(self.tenant_id, self.request.request_id)
            or self.previous_registration_id != self.request.expected_registration_id
            or self.protocol != self.request.protocol
            or self.request_hash != strategy_payload_hash(self.request)
            or self.protocol_hash != strategy_payload_hash(self.protocol)
            or (self.attempt_number == 1) != (self.previous_registration_id is None)
            or self.protocol.declared_previous_attempts < self.attempt_number - 1
        ):
            raise ValueError("experiment_registration_identity_invalid")
        return self


class ExperimentHistoryPage(ResearchModel):
    items: tuple[ExperimentRecord, ...] = Field(max_length=50)
    as_of: datetime
    total_registered_attempts: int = Field(ge=0, strict=True)
    snapshot_registration_id: str | None = Field(pattern=r"^research-experiment:[0-9a-f]{64}$")
    next_cursor: str | None = Field(pattern=r"^research-experiment:[0-9a-f]{64}$")

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)


class ExperimentEpisodeSelection(ResearchModel):
    revision_ids: tuple[str, ...] = Field(min_length=3, max_length=3)
    evaluation_snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")

    @field_validator("revision_ids")
    @classmethod
    def identities(cls, values):
        import re

        if len(set(values)) != 3 or any(
            not re.fullmatch(r"research-strategy-revision:[0-9a-f]{64}", value) for value in values
        ):
            raise ValueError("experiment_three_distinct_revision_ids_required")
        return values
