"""Immutable report snapshots; returns never imply account or allocation performance."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from app.schemas.research import ExactResearchDecimal, ResearchHistory, ResearchModel
from app.schemas.research_experiment_opportunity import OPPORTUNITY_ID, REGISTRATION_ID
from app.schemas.research_experiment_results import EVALUATION_ID
from app.schemas.research_opportunity import OpportunityAllocationPolicy
from app.schemas.research_strategy import meaningful_text, strategy_identity, strategy_payload_hash
from app.schemas.research_strategy_aggregate import StrategyAggregateCost

REPORT_ID = r"^research-experiment-report:[0-9a-f]{64}$"
Count = Annotated[int, Field(ge=0, strict=True)]


class ExperimentArmMetrics(ResearchModel):
    opportunities: Count = Field(ge=0, strict=True)
    known: Count = Field(ge=0, strict=True)
    unknown: Count = Field(ge=0, strict=True)
    trades: Count = Field(ge=0, strict=True)
    no_trade: Count = Field(ge=0, strict=True)
    winning_trades: Count = Field(ge=0, strict=True)
    outcome_status_counts: dict[
        Literal[
            "completed",
            "no_trade",
            "open",
            "waiting",
            "source_unavailable",
            "ambiguous",
            "coverage_gap",
            "unexecutable",
            "missing_arm",
        ],
        Count,
    ]
    known_mean_net_return_percent: ExactResearchDecimal | None
    all_opportunity_mean_net_return_percent: ExactResearchDecimal | None

    @model_validator(mode="after")
    def coverage(self):
        statuses = {
            "completed",
            "no_trade",
            "open",
            "waiting",
            "source_unavailable",
            "ambiguous",
            "coverage_gap",
            "unexecutable",
            "missing_arm",
        }
        if (
            set(self.outcome_status_counts) != statuses
            or self.outcome_status_counts.get("completed") != self.trades
            or self.outcome_status_counts.get("no_trade") != self.no_trade
            or self.known + self.unknown != self.opportunities
            or self.trades + self.no_trade != self.known
            or self.winning_trades > self.trades
            or any(type(n) is not int or n < 0 for n in self.outcome_status_counts.values())
            or sum(self.outcome_status_counts.values()) != self.opportunities
            or (self.known_mean_net_return_percent is None) != (self.known == 0)
            or (self.all_opportunity_mean_net_return_percent is None)
            != (self.opportunities == 0 or self.unknown > 0)
            or (
                self.unknown == 0
                and self.known_mean_net_return_percent
                != self.all_opportunity_mean_net_return_percent
            )
        ):
            raise ValueError("experiment_report_arm_coverage_invalid")
        return self


class ExperimentPairMetrics(ResearchModel):
    complete_pairs: Count = Field(ge=0, strict=True)
    unknown_pairs: Count = Field(ge=0, strict=True)
    mean_delta_on_complete_pairs_percentage_points: ExactResearchDecimal | None
    all_opportunity_mean_delta_percentage_points: ExactResearchDecimal | None

    @model_validator(mode="after")
    def coverage(self):
        if (
            (self.mean_delta_on_complete_pairs_percentage_points is None)
            != (self.complete_pairs == 0)
            or (self.all_opportunity_mean_delta_percentage_points is None)
            != (self.complete_pairs == 0 or self.unknown_pairs > 0)
            or (
                self.unknown_pairs == 0
                and self.mean_delta_on_complete_pairs_percentage_points
                != self.all_opportunity_mean_delta_percentage_points
            )
        ):
            raise ValueError("experiment_report_pair_coverage_invalid")
        return self


class ExperimentSplitMetrics(ResearchModel):
    episodes: Count = Field(ge=0, strict=True)
    purged_by_registered_clock: Count = Field(ge=0, strict=True)
    non_overlapping_time_groups: Count = Field(ge=0, strict=True)
    statistical_independence: Literal["not_established"]
    status: Literal[
        "incomplete_window", "insufficient_sample", "coverage_incomplete", "descriptive_only"
    ]
    arms: dict[
        Literal["price_breakout", "compression_breakout", "left_trial"], ExperimentArmMetrics
    ]
    paired_comparisons: dict[Literal["compression_breakout", "left_trial"], ExperimentPairMetrics]

    @model_validator(mode="after")
    def paired(self):
        if (
            set(self.arms) != {"price_breakout", "compression_breakout", "left_trial"}
            or set(self.paired_comparisons) != {"compression_breakout", "left_trial"}
            or any(a.opportunities != self.episodes for a in self.arms.values())
            or any(
                p.complete_pairs + p.unknown_pairs != self.episodes
                for p in self.paired_comparisons.values()
            )
            or self.non_overlapping_time_groups > self.episodes
        ):
            raise ValueError("experiment_report_split_coverage_invalid")
        return self


class RegisteredOpportunityMetrics(ResearchModel):
    version: Literal["registered-opportunity-descriptive-metrics-v1"]
    cohort: Literal["prospective_pit"]
    as_of: datetime
    registered_at: datetime
    splits: dict[Literal["development", "validation", "test"], ExperimentSplitMetrics]
    return_unit: Literal["percent_of_total_modeled_entry_notional_without_leverage"]
    weighting: Literal["each_opportunity_equal_not_allocation_weighted"]
    allocation_policy: OpportunityAllocationPolicy
    costs: StrategyAggregateCost
    simulation_version: Literal["liquid-aggregate-strategy-simulation-v1"]
    probability_evaluation: Literal["not_calibrated"]
    actual_pnl_evaluation: Literal["not_evaluated"]
    portfolio_pnl_evaluation: Literal["not_evaluated"]
    allocation_effect: Literal["not_evaluated_user_leverage_unknown"]
    compression_comparison: Literal["compression_and_confirmation_joint_condition"]
    authority: Literal["none"]
    cohort_inventory: Literal["immutable_registered_opportunities"]
    parameter_search_audit: Literal["local_registry_plus_declared_external_unverified"]

    @field_validator("as_of", "registered_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def splits_complete(self):
        if (
            set(self.splits) != {"development", "validation", "test"}
            or self.registered_at > self.as_of
        ):
            raise ValueError("experiment_report_required_splits_or_clock_invalid")
        return self


class ExperimentReportWrite(ResearchModel):
    request_id: UUID
    registration_id: str = Field(pattern=REGISTRATION_ID)
    reason: str = Field(min_length=1, max_length=500)

    _reason = field_validator("reason")(meaningful_text)


class ExperimentReportBinding(ResearchModel):
    opportunity_id: str = Field(pattern=OPPORTUNITY_ID)
    opportunity_number: int = Field(ge=1, strict=True)
    evaluation_id: str | None = Field(pattern=EVALUATION_ID)


class ExperimentReportRecord(ResearchModel):
    version: Literal["research-experiment-report-v1"] = "research-experiment-report-v1"
    report_id: str = Field(pattern=REPORT_ID)
    previous_report_id: str | None = Field(pattern=REPORT_ID)
    report_number: int = Field(ge=1, strict=True)
    registration_id: str = Field(pattern=REGISTRATION_ID)
    protocol_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    input_manifest_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    report_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    tenant_id: str = Field(min_length=1, max_length=100)
    actor_id: str = Field(min_length=1, max_length=100)
    recorded_at: datetime
    request: ExperimentReportWrite
    inventory_snapshot_opportunity_id: str | None = Field(pattern=OPPORTUNITY_ID)
    total_registered_opportunities: int = Field(ge=0, le=5000, strict=True)
    evaluated_opportunities: int = Field(ge=0, le=5000, strict=True)
    bindings: tuple[ExperimentReportBinding, ...] = Field(max_length=5000)
    local_attempts_known: int = Field(ge=1, strict=True)
    parameter_attempt_number: int = Field(ge=1, strict=True)
    declared_previous_attempts: int = Field(ge=0, strict=True)
    metrics: RegisteredOpportunityMetrics
    market_universe_completeness: Literal["not_established"] = "not_established"

    @field_validator("recorded_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def identity(self):
        if (
            self.report_id
            != "research-experiment-report:"
            + strategy_identity(self.tenant_id, self.request.request_id)
            or self.registration_id != self.request.registration_id
            or self.request_hash != strategy_payload_hash(self.request)
            or (self.report_number == 1) != (self.previous_report_id is None)
            or self.metrics.as_of != self.recorded_at
            or self.total_registered_opportunities != len(self.bindings)
            or self.evaluated_opportunities
            != sum(b.evaluation_id is not None for b in self.bindings)
            or len({b.opportunity_id for b in self.bindings}) != len(self.bindings)
            or [b.opportunity_number for b in self.bindings]
            != list(range(1, len(self.bindings) + 1))
            or self.inventory_snapshot_opportunity_id
            != (self.bindings[-1].opportunity_id if self.bindings else None)
            or not self.parameter_attempt_number <= self.local_attempts_known
            or self.declared_previous_attempts < self.parameter_attempt_number - 1
        ):
            raise ValueError("experiment_report_identity_inventory_or_clock_invalid")
        if (
            sum(s.episodes + s.purged_by_registered_clock for s in self.metrics.splits.values())
            != self.total_registered_opportunities
        ):
            raise ValueError("experiment_report_inventory_split_coverage_invalid")
        manifest = [b.model_dump(mode="json") for b in self.bindings]
        if self.input_manifest_hash != strategy_payload_hash(manifest):
            raise ValueError("experiment_report_input_manifest_invalid")
        if self.report_hash != strategy_payload_hash(
            dict(
                metrics=self.metrics.model_dump(mode="json"),
                bindings=manifest,
                registration_id=self.registration_id,
                protocol_hash=self.protocol_hash,
            )
        ):
            raise ValueError("experiment_report_hash_invalid")
        return self


class ExperimentReportPage(ResearchModel):
    items: tuple[ExperimentReportRecord, ...] = Field(max_length=50)
    as_of: datetime
    total_reports: Count
    snapshot_report_id: str | None = Field(pattern=REPORT_ID)
    next_cursor: str | None = Field(pattern=REPORT_ID)

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)
