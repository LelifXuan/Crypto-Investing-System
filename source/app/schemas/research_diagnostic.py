"""Retrospective price-prefix diagnostics; incompatible with live plan contracts."""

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
from app.schemas.research_experiment_common import Family
from app.schemas.research_momentum import MomentumDecimal, _epoch_ms
from app.schemas.research_opportunity_experiment import OpportunityExperimentProtocol


class DiagnosticReferenceGrid(ResearchModel):
    series: ResearchSeries
    tick_size: MomentumDecimal | None = Field(default=None, gt=0)
    basis: Literal["unrounded_price_reference", "fixed_tick_counterfactual_assumption"] = (
        "unrounded_price_reference"
    )
    historical_execution_specification: Literal["not_verified"] = "not_verified"

    @model_validator(mode="after")
    def consistent(self):
        if (self.tick_size is None) != (self.basis == "unrounded_price_reference"):
            raise ValueError("diagnostic_reference_grid_basis_mismatch")
        return self


class DiagnosticProtocol(OpportunityExperimentProtocol):
    version: Literal["historical-price-diagnostic-protocol-v1"] = (
        "historical-price-diagnostic-protocol-v1"
    )
    cohort: Literal["archive_prefix_diagnostic"] = "archive_prefix_diagnostic"
    reference_grids: tuple[DiagnosticReferenceGrid, ...] = Field(default=(), max_length=16)
    candidate_inventory: Literal["all_registered_native_utc_closes"] = (
        "all_registered_native_utc_closes"
    )
    formation_basis: Literal["prefix_trailing_high_low_and_original_atr14"] = (
        "prefix_trailing_high_low_and_original_atr14"
    )
    point_in_time_claim: Literal[False] = False
    overlap_policy: Literal["fixed_horizon_grid_subsample_keeps_full_inventory"] = (
        "fixed_horizon_grid_subsample_keeps_full_inventory"
    )
    bar_availability_assumption: Literal["at_native_close_counterfactual_only"] = (
        "at_native_close_counterfactual_only"
    )
    observation_basis: Literal["fixed_horizon_range_atr_and_close_runs_outside_frozen_box"] = (
        "fixed_horizon_range_atr_and_close_runs_outside_frozen_box"
    )

    @model_validator(mode="after")
    def registered_grid(self):
        keys = [item.series.key for item in self.reference_grids]
        if len(keys) != len(set(keys)) or not set(keys) <= {s.key for s in self.universe}:
            raise ValueError("diagnostic_reference_grid_scope_invalid")
        for series in self.universe:
            for window in (self.development, self.validation, self.test):
                if any(
                    _epoch_ms(value) % series.duration_ms for value in (window.start, window.end)
                ):
                    raise ValueError("diagnostic_split_must_align_native_utc_closes")
        count = sum(
            (_epoch_ms(window.end) - _epoch_ms(window.start)) // series.duration_ms
            for series in self.universe
            for window in (self.development, self.validation, self.test)
        )
        if count > 250000:
            raise ValueError("diagnostic_grid_exceeds_250000_candidates")
        return self


class DiagnosticSourceSelection(ResearchModel):
    series: ResearchSeries
    snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")


class DiagnosticRequest(ResearchModel):
    request_id: UUID
    protocol: DiagnosticProtocol
    sources: tuple[DiagnosticSourceSelection, ...] = Field(default=(), max_length=16)

    @model_validator(mode="after")
    def scopes(self):
        needed = {s.key for s in self.protocol.universe} | {
            s.model_copy(update={"timeframe": "1d"}).key for s in self.protocol.universe
        }
        keys = [s.series.key for s in self.sources]
        if len(keys) != len(set(keys)) or not set(keys) <= needed:
            raise ValueError("diagnostic_request_source_scope_invalid")
        return self


class DiagnosticInputReceipt(ResearchModel):
    selection: DiagnosticSourceSelection
    status: Literal["verified", "unavailable"]
    reason: str | None = None
    history_document: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    source_known_at: datetime | None = None

    @field_validator("source_known_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None

    @model_validator(mode="after")
    def evidence(self):
        if self.status == "verified":
            if (
                self.reason is not None
                or self.history_document is None
                or self.source_known_at is None
            ):
                raise ValueError("diagnostic_verified_receipt_requires_archive_and_clock")
        elif (
            not self.reason or self.history_document is not None or self.source_known_at is not None
        ):
            raise ValueError("diagnostic_unavailable_receipt_requires_reason_only")
        return self


class DiagnosticSource(ResearchModel):
    """Verified archive adapters populate this object, never browser measurements."""

    snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    history_document: str = Field(pattern=r"^[0-9a-f]{64}$")
    # Legacy diagnostic inputs may omit the original (v2) default.
    price_formula_version: Literal["crypto-price-v1", "crypto-price-v2", "crypto-price-v3"] = (
        "crypto-price-v2"
    )
    published_at: datetime
    ingested_at: datetime
    history: ResearchHistory

    @field_validator("published_at", "ingested_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def clocks_and_budget(self):
        if len(self.history.candles) > 5000:
            raise ValueError("diagnostic_source_exceeds_5000_bars")
        if self.published_at < self.history.received_at or self.ingested_at < self.published_at:
            raise ValueError("diagnostic_source_clock_order_invalid")
        if any(
            row.closed
            and row.ts_open + self.history.series.duration_ms > _epoch_ms(self.history.received_at)
            for row in self.history.candles
        ):
            raise ValueError("diagnostic_source_claims_future_complete_bar")
        return self


class DiagnosticFeature(ResearchModel):
    value: ExactResearchDecimal | None = None
    rank: MomentumDecimal | None = Field(default=None, ge=0, le=1)
    reference_status: str
    reference_actual: int = Field(ge=0, strict=True)
    reference_expected: int = Field(ge=0, strict=True)


class DiagnosticFormation(ResearchModel):
    prefix_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    first_open_ms: int = Field(ge=0, strict=True)
    decision_close_ms: int = Field(ge=0, strict=True)
    lower: MomentumDecimal = Field(gt=0)
    upper: MomentumDecimal = Field(gt=0)
    atr: MomentumDecimal = Field(gt=0)
    trigger_alignment: str
    primary_alignment: str
    range_width: DiagnosticFeature
    mean_relative_tr: DiagnosticFeature
    quote_volume_ratio: ExactResearchDecimal | None = Field(default=None, ge=0)
    volume_reference_status: str
    volume_reference_blocks: int = Field(ge=0, strict=True)
    compression_eligibility: Literal["eligible", "ineligible", "unknown"]


class DiagnosticGeometry(ResearchModel):
    version: Literal["historical-price-diagnostic-geometry-v1"] = (
        "historical-price-diagnostic-geometry-v1"
    )
    series: ResearchSeries
    prefix_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    direction: Literal["long", "short"]
    frozen_atr: MomentumDecimal = Field(gt=0)
    entry_low: ExactResearchDecimal = Field(gt=0)
    entry_high: ExactResearchDecimal = Field(gt=0)
    trigger_price: ExactResearchDecimal | None = Field(default=None, gt=0)
    worst_entry: ExactResearchDecimal = Field(gt=0)
    stop_price: ExactResearchDecimal = Field(gt=0)
    first_target: ExactResearchDecimal = Field(gt=0)
    final_target: ExactResearchDecimal = Field(gt=0)
    activation_open_ms: int = Field(ge=0, strict=True)
    expires_close_ms: int = Field(ge=0, strict=True)
    reference_grid: DiagnosticReferenceGrid
    execution_authority: Literal["none"] = "none"

    @model_validator(mode="after")
    def geometry(self):
        if self.series != self.reference_grid.series:
            raise ValueError("diagnostic_geometry_grid_scope_mismatch")
        if self.entry_low > self.entry_high or self.activation_open_ms >= self.expires_close_ms:
            raise ValueError("diagnostic_entry_or_horizon_invalid")
        if any(
            value % self.series.duration_ms
            for value in (
                self.activation_open_ms,
                self.expires_close_ms,
            )
        ):
            raise ValueError("diagnostic_geometry_must_align_native_utc")
        if self.direction == "long":
            valid = self.stop_price < self.entry_low <= self.entry_high == self.worst_entry
            valid = valid and self.worst_entry < self.first_target < self.final_target
        else:
            valid = self.entry_low == self.worst_entry <= self.entry_high < self.stop_price
            valid = valid and self.final_target < self.first_target < self.worst_entry
        if not valid:
            raise ValueError("diagnostic_exit_geometry_invalid")
        return self


class DiagnosticExcursion(ResearchModel):
    attempt: int = Field(ge=1, le=10, strict=True)
    status: Literal["bounded", "unavailable"]
    reason: str | None = None
    adverse_return_lower_percent: ExactResearchDecimal | None
    adverse_return_upper_percent: ExactResearchDecimal | None
    favorable_return_lower_percent: ExactResearchDecimal | None
    favorable_return_upper_percent: ExactResearchDecimal | None
    basis: Literal["entry_exit_segment_ohlc_bounds_without_intrabar_path"] = (
        "entry_exit_segment_ohlc_bounds_without_intrabar_path"
    )
    return_basis: Literal["unlevered_price_move_before_costs_not_portfolio"] = (
        "unlevered_price_move_before_costs_not_portfolio"
    )

    @model_validator(mode="after")
    def bounds(self):
        values = (
            self.adverse_return_lower_percent,
            self.adverse_return_upper_percent,
            self.favorable_return_lower_percent,
            self.favorable_return_upper_percent,
        )
        if self.status == "unavailable":
            if any(value is not None for value in values) or not self.reason:
                raise ValueError("diagnostic_unavailable_excursion_must_remain_unknown")
        elif (
            any(value is None for value in values)
            or not values[0] <= values[1] <= 0 <= values[2] <= values[3]
        ):
            raise ValueError("diagnostic_excursion_bounds_invalid")
        return self


class DiagnosticPathEvent(ResearchModel):
    kind: Literal[
        "signal",
        "entry",
        "partial_target",
        "final_target",
        "protective_stop",
        "time_exit",
        "trailing_update",
        "small_partial_retained",
        "entry_cancelled",
        "preentry_invalidated",
        "ambiguous_exit",
        "coverage_gap",
        "unexecutable_exit",
    ]
    attempt: int = Field(ge=0, le=10, strict=True)
    bar_open_ms: int = Field(ge=0, strict=True)
    observed_at_ms: int = Field(ge=0, strict=True)
    reference_price: ExactResearchDecimal | None = Field(default=None, gt=0)
    model_fill_price: ExactResearchDecimal | None = Field(default=None, gt=0)
    quantity: ExactResearchDecimal | None = Field(default=None, gt=0)
    reason: str | None = None


class DiagnosticArmResult(ResearchModel):
    family: Family
    status: Literal[
        "completed",
        "no_trade",
        "open",
        "waiting",
        "source_unavailable",
        "ambiguous",
        "coverage_gap",
        "unexecutable",
        "filtered",
        "purged",
    ]
    reason: str | None = None
    geometry: DiagnosticGeometry | None = None
    net_return_percent: ExactResearchDecimal | None = None
    recommended_percent: MomentumDecimal | None = Field(default=None, ge=0, le=20)
    events: tuple[DiagnosticPathEvent, ...] = Field(default=(), max_length=4000)
    excursions: tuple[DiagnosticExcursion, ...] = Field(default=(), max_length=10)
    actual_pnl_evaluation: Literal["not_evaluated"] = "not_evaluated"
    execution_authority: Literal["none"] = "none"

    @model_validator(mode="after")
    def return_status(self):
        if self.status in {"completed", "no_trade", "filtered"}:
            if self.net_return_percent is None:
                raise ValueError("diagnostic_known_outcome_requires_net_return")
            if self.status != "completed" and self.net_return_percent != 0:
                raise ValueError("diagnostic_nontrade_cannot_have_profit")
        elif self.net_return_percent is not None:
            raise ValueError("diagnostic_unknown_outcome_cannot_have_net_return")
        if self.status == "completed" and (self.geometry is None or not self.events):
            raise ValueError("diagnostic_trade_requires_geometry_and_events")
        return self


class DiagnosticPriceOutcome(ResearchModel):
    """Forward observation of a frozen box; distinct from a held trade's MAE/MFE."""

    expected_bars: int = Field(ge=1, le=5000, strict=True)
    actual_bars: int = Field(ge=0, le=5000, strict=True)
    status: Literal["complete", "coverage_gap"]
    high_low_range_over_frozen_atr: ExactResearchDecimal | None = Field(default=None, ge=0)
    maximum_absolute_close_change_over_frozen_atr: ExactResearchDecimal | None = Field(
        default=None, ge=0
    )
    longest_upper_close_run: int | None = Field(default=None, ge=0, le=5000, strict=True)
    longest_lower_close_run: int | None = Field(default=None, ge=0, le=5000, strict=True)
    terminal_close_location: Literal["above", "inside", "below"] | None = None
    basis: Literal["observation_window_not_position_path"] = "observation_window_not_position_path"

    @model_validator(mode="after")
    def coverage(self):
        values = (
            self.high_low_range_over_frozen_atr,
            self.maximum_absolute_close_change_over_frozen_atr,
            self.longest_upper_close_run,
            self.longest_lower_close_run,
            self.terminal_close_location,
        )
        if self.actual_bars > self.expected_bars:
            raise ValueError("diagnostic_outcome_bar_count_invalid")
        if self.status == "complete":
            if self.actual_bars != self.expected_bars or any(v is None for v in values):
                raise ValueError("diagnostic_complete_outcome_requires_full_observation")
            if max(self.longest_upper_close_run, self.longest_lower_close_run) > self.expected_bars:
                raise ValueError("diagnostic_outcome_run_exceeds_horizon")
        elif self.actual_bars == self.expected_bars or any(v is not None for v in values):
            raise ValueError("diagnostic_gap_cannot_publish_complete_outcome")
        return self


class DiagnosticCandidate(ResearchModel):
    candidate_id: str = Field(pattern=r"^diagnostic-candidate:[0-9a-f]{64}$")
    offset: int = Field(ge=0, strict=True)
    series: ResearchSeries
    split: Literal["development", "validation", "test"]
    primary_selection: Literal["selected", "overlapping", "purged"]
    decision_at: datetime
    outcome_horizon_at: datetime
    source_snapshot_id: str | None = Field(default=None, pattern=r"^research-price:[0-9a-f]{64}$")
    source_known_at: datetime | None = None
    formation: DiagnosticFormation | None = None
    price_outcome: DiagnosticPriceOutcome | None = None
    arms: tuple[DiagnosticArmResult, ...] = Field(min_length=3, max_length=3)
    cohort: Literal["retrospective_archive_prefix_not_pit"] = "retrospective_archive_prefix_not_pit"

    @field_validator("decision_at", "outcome_horizon_at", "source_known_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None

    @model_validator(mode="after")
    def paired(self):
        if {v.family for v in self.arms} != {
            "price_breakout",
            "compression_breakout",
            "left_trial",
        }:
            raise ValueError("diagnostic_three_distinct_arms_required")
        if self.outcome_horizon_at <= self.decision_at:
            raise ValueError("diagnostic_candidate_horizon_invalid")
        if self.price_outcome is not None and (
            self.formation is None
            or self.price_outcome.expected_bars * self.series.duration_ms
            != _epoch_ms(self.outcome_horizon_at) - _epoch_ms(self.decision_at)
        ):
            raise ValueError("diagnostic_observation_candidate_horizon_invalid")
        for arm in self.arms:
            if arm.geometry is not None and (
                self.formation is None
                or arm.geometry.series != self.series
                or arm.geometry.prefix_hash != self.formation.prefix_hash
                or arm.geometry.activation_open_ms != _epoch_ms(self.decision_at)
                or arm.geometry.expires_close_ms > _epoch_ms(self.outcome_horizon_at)
            ):
                raise ValueError("diagnostic_geometry_candidate_identity_invalid")
        return self


class DiagnosticBatch(ResearchModel):
    version: Literal["historical-price-diagnostic-batch-v1"] = (
        "historical-price-diagnostic-batch-v1"
    )
    protocol_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    dataset_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    evaluated_at: datetime
    offset: int = Field(ge=0, strict=True)
    total_candidates: int = Field(ge=0, strict=True)
    next_offset: int | None = Field(default=None, ge=0)
    candidates: tuple[DiagnosticCandidate, ...] = Field(max_length=128)
    point_in_time_claim: Literal[False] = False
    authority: Literal["none"] = "none"

    @field_validator("evaluated_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def complete_interval(self):
        end = self.offset + len(self.candidates)
        if not 0 <= self.offset <= end <= self.total_candidates:
            raise ValueError("diagnostic_batch_interval_invalid")
        if end < self.total_candidates and not self.candidates:
            raise ValueError("diagnostic_batch_cannot_skip_remaining_grid")
        if self.next_offset != (end if end < self.total_candidates else None):
            raise ValueError("diagnostic_batch_next_offset_invalid")
        if tuple(v.offset for v in self.candidates) != tuple(range(self.offset, end)):
            raise ValueError("diagnostic_batch_grid_must_be_contiguous")
        return self


class DiagnosticArmMetrics(ResearchModel):
    opportunities: int = Field(ge=0)
    known: int = Field(ge=0)
    unknown: int = Field(ge=0)
    trades: int = Field(ge=0)
    winning_trades: int = Field(ge=0)
    entry_attempts: int = Field(ge=0)
    trade_count_basis: Literal["completed_candidate_paths_not_entry_attempts"] = (
        "completed_candidate_paths_not_entry_attempts"
    )
    status_counts: dict[str, int]
    known_mean_net_return_percent: ExactResearchDecimal | None
    all_opportunity_mean_net_return_percent: ExactResearchDecimal | None
    excursion_attempts: int = Field(ge=0)
    unavailable_excursion_attempts: int = Field(ge=0)
    known_mean_adverse_bounds_percent: tuple[ExactResearchDecimal, ExactResearchDecimal] | None
    known_mean_favorable_bounds_percent: tuple[ExactResearchDecimal, ExactResearchDecimal] | None


class DiagnosticComparisonMetrics(ResearchModel):
    complete_pairs: int = Field(ge=0)
    unknown_pairs: int = Field(ge=0)
    known_mean_delta_percentage_points: ExactResearchDecimal | None
    all_opportunity_mean_delta_percentage_points: ExactResearchDecimal | None


class DiagnosticPriceOutcomeMetrics(ResearchModel):
    known: int = Field(ge=0)
    unknown: int = Field(ge=0)
    known_mean_high_low_range_over_frozen_atr: ExactResearchDecimal | None
    known_mean_maximum_absolute_close_change_over_frozen_atr: ExactResearchDecimal | None
    known_mean_longest_upper_close_run: ExactResearchDecimal | None
    known_mean_longest_lower_close_run: ExactResearchDecimal | None
    terminal_close_location_counts: dict[Literal["above", "inside", "below"], int]
    basis: Literal["observation_window_not_position_path"] = "observation_window_not_position_path"


class DiagnosticCohortMetrics(ResearchModel):
    expected_candidates: int = Field(ge=0)
    received_candidates: int = Field(ge=0)
    price_outcomes: DiagnosticPriceOutcomeMetrics
    arms: dict[Family, DiagnosticArmMetrics]
    comparisons: dict[Family, DiagnosticComparisonMetrics]
    dependence: Literal["overlapping_not_independent", "independence_not_established"]


class DiagnosticSplitMetrics(ResearchModel):
    grid_candidates: int = Field(ge=0)
    received_candidates: int = Field(ge=0)
    missing_candidates: int = Field(ge=0)
    purged_candidates: int = Field(ge=0)
    primary_time_groups: int = Field(ge=0)
    status: Literal[
        "inventory_incomplete",
        "coverage_incomplete",
        "insufficient_sample",
        "insufficient_trades",
        "descriptive_only",
    ]
    all_nonpurged: DiagnosticCohortMetrics
    primary_subsample: DiagnosticCohortMetrics


class DiagnosticReport(ResearchModel):
    version: Literal["historical-price-diagnostic-report-v1"] = (
        "historical-price-diagnostic-report-v1"
    )
    protocol_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    dataset_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    evaluated_at: datetime
    grid_candidates: int = Field(ge=0)
    received_candidates: int = Field(ge=0)
    splits: dict[Literal["development", "validation", "test"], DiagnosticSplitMetrics]
    cohort: Literal["retrospective_archive_prefix_not_pit"] = "retrospective_archive_prefix_not_pit"
    probability_evaluation: Literal["not_calibrated"] = "not_calibrated"
    portfolio_pnl_evaluation: Literal["not_evaluated"] = "not_evaluated"
    actual_pnl_evaluation: Literal["not_evaluated"] = "not_evaluated"
    allocation_effect: Literal["not_evaluated_user_leverage_unknown"] = (
        "not_evaluated_user_leverage_unknown"
    )
    authority: Literal["none"] = "none"

    @field_validator("evaluated_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)


class DiagnosticLocalManifest(ResearchModel):
    version: Literal["historical-price-diagnostic-local-run-v1"] = (
        "historical-price-diagnostic-local-run-v1"
    )
    request_id: UUID
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    protocol_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    dataset_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    evaluated_at: datetime
    generated_at: datetime
    grid_candidates: int = Field(ge=0, le=250000, strict=True)
    batch_limit: int = Field(ge=1, le=128, strict=True)
    files: dict[str, str]
    registration: Literal["local_rebuildable_diagnostic_not_registered_event"] = (
        "local_rebuildable_diagnostic_not_registered_event"
    )
    point_in_time_claim: Literal[False] = False
    authority: Literal["none"] = "none"

    @field_validator("evaluated_at", "generated_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def file_inventory(self):
        import re

        required = {"request.json", "inputs.json", "report.json"}
        if not required <= self.files.keys() or len(self.files) > 250003:
            raise ValueError("diagnostic_local_file_inventory_invalid")
        if any(
            not re.fullmatch(r"(?:request|inputs|report|batch-[0-9]{6})\.json", name)
            or not re.fullmatch(r"[0-9a-f]{64}", digest)
            for name, digest in self.files.items()
        ):
            raise ValueError("diagnostic_local_file_identity_invalid")
        return self
