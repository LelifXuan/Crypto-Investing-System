"""Versioned hypothetical executions, kept separate from actual fills/PnL."""

from datetime import datetime
from decimal import localcontext
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.research import ExactResearchDecimal, ResearchHistory, ResearchModel
from app.schemas.research_momentum import MomentumDecimal
from app.schemas.research_strategy_contract import StrategyCostScenario


class StrategySimulationScenario(ResearchModel):
    version: Literal["closed-bar-market-scenario-v1"] = "closed-bar-market-scenario-v1"
    quantity: MomentumDecimal = Field(gt=0)
    costs: StrategyCostScenario
    levels_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    quantity_basis: Literal["explicit_fixed_research_quantity"] = "explicit_fixed_research_quantity"
    preentry_invalidation: Literal["close_beyond_frozen_stop"] = "close_beyond_frozen_stop"
    trial_confirmation: Literal["close_inside_entry_zone"] = "close_inside_entry_zone"
    entry_zone_basis: Literal["pre_slippage_next_open"] = "pre_slippage_next_open"
    exit_slippage_basis: Literal["all_exits_use_stop_slippage_scenario"] = (
        "all_exits_use_stop_slippage_scenario"
    )
    holding_cost_basis: Literal["fixed_entry_notional_rate_per_exited_quantity"] = (
        "fixed_entry_notional_rate_per_exited_quantity"
    )
    reentry_basis: Literal["same_frozen_levels_after_cooldown_and_fresh_signal"] = (
        "same_frozen_levels_after_cooldown_and_fresh_signal"
    )


class StrategySimulationEvent(ResearchModel):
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
    reference_price: MomentumDecimal | None = Field(default=None, gt=0)
    model_fill_price: ExactResearchDecimal | None = Field(default=None, gt=0)
    quantity: ExactResearchDecimal | None = Field(default=None, gt=0)
    reason: str | None = Field(default=None, max_length=120)


class StrategySimulation(ResearchModel):
    version: Literal["strategy-execution-simulation-v1"] = "strategy-execution-simulation-v1"
    levels_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    scenario_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    history_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    as_of: datetime
    entry_end_at: datetime | None = None
    state: Literal[
        "waiting",
        "pending_entry",
        "open",
        "cooldown",
        "completed",
        "expired",
        "cancelled",
        "invalidated",
        "ambiguous",
        "insufficient_coverage",
        "blocked",
        "version_ended",
    ]
    reason: str | None = Field(default=None, max_length=120)
    attempts: int = Field(ge=0, le=10, strict=True)
    remaining_quantity: ExactResearchDecimal | None = Field(default=None, ge=0)
    evaluated_bars: int = Field(ge=0, le=5000, strict=True)
    events: tuple[StrategySimulationEvent, ...] = Field(max_length=4000)
    gross_pnl_at_model_fills: ExactResearchDecimal | None = None
    fees_scenario: ExactResearchDecimal | None = Field(default=None, ge=0)
    holding_cost_scenario: ExactResearchDecimal | None = Field(default=None, ge=0)
    slippage_cost_attribution: ExactResearchDecimal | None = Field(default=None, ge=0)
    net_pnl_scenario: ExactResearchDecimal | None = None
    actual_pnl_evaluation: Literal["not_evaluated"] = "not_evaluated"
    funding_evaluation: Literal["fixed_scenario_reserve_not_actual_funding"] = (
        "fixed_scenario_reserve_not_actual_funding"
    )
    execution_authority: Literal["none"] = "none"

    @field_validator("as_of", "entry_end_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None

    @model_validator(mode="after")
    def totals(self):
        values = (
            self.gross_pnl_at_model_fills,
            self.fees_scenario,
            self.holding_cost_scenario,
            self.slippage_cost_attribution,
        )
        unknown = self.state in {"ambiguous", "insufficient_coverage", "blocked"}
        if unknown and self.net_pnl_scenario is not None:
            raise ValueError("strategy_unknown_path_cannot_have_total_net_result")
        if self.net_pnl_scenario is not None:
            if any(value is None for value in values):
                raise ValueError("strategy_net_components_missing")
            # Fill prices already include slippage; attribution must not be
            # subtracted again. Validate identically after JSON reload too.
            with localcontext() as context:
                context.prec = 416
                if self.net_pnl_scenario != (
                    self.gross_pnl_at_model_fills - self.fees_scenario - self.holding_cost_scenario
                ):
                    raise ValueError("strategy_net_components_inconsistent")
        return self
