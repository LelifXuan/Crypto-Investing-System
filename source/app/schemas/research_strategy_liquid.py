"""Versioned liquid-market assumptions; never reinterpret old execution records."""

from decimal import Decimal, localcontext
from typing import Literal

from pydantic import Field, model_validator

from app.schemas.research import ExactResearchDecimal
from app.schemas.research_strategy_aggregate import (
    StrategyAggregateScenario,
    StrategyAggregateSimulation,
)
from app.schemas.research_strategy_contract import StrategyParameters


class LiquidStrategyParameters(StrategyParameters):
    version: Literal["liquid-strategy-parameters-v1"] = "liquid-strategy-parameters-v1"
    entry_model: Literal["next_complete_bar_at_signal_close"] = "next_complete_bar_at_signal_close"
    execution_assumption: Literal["full_planned_quantity_continuous_deep_market"] = (
        "full_planned_quantity_continuous_deep_market"
    )
    small_partial_policy: Literal["exact_planned_fraction"] = "exact_planned_fraction"


class LiquidStrategyScenario(StrategyAggregateScenario):
    version: Literal["liquid-aggregate-market-scenario-v1"] = "liquid-aggregate-market-scenario-v1"
    quantity_basis: Literal["one_native_unit_return_normalization_not_order"] = (
        "one_native_unit_return_normalization_not_order"
    )
    partial_fill_evaluation: Literal["not_modeled_full_quantity_assumed"] = (
        "not_modeled_full_quantity_assumed"
    )
    gap_evaluation: Literal["not_modeled_planned_levels_assumed"] = (
        "not_modeled_planned_levels_assumed"
    )
    depth_evaluation: Literal["not_modeled_sufficient_depth_assumed"] = (
        "not_modeled_sufficient_depth_assumed"
    )

    @model_validator(mode="after")
    def normalized_quantity(self):
        if self.quantity != 1:
            raise ValueError("liquid_return_normalization_requires_one_native_unit")
        return self


class LiquidStrategySimulation(StrategyAggregateSimulation):
    version: Literal["liquid-aggregate-strategy-simulation-v1"] = (
        "liquid-aggregate-strategy-simulation-v1"
    )
    partial_fill_evaluation: Literal["not_modeled_full_quantity_assumed"] = (
        "not_modeled_full_quantity_assumed"
    )
    gap_evaluation: Literal["not_modeled_planned_levels_assumed"] = (
        "not_modeled_planned_levels_assumed"
    )
    depth_evaluation: Literal["not_modeled_sufficient_depth_assumed"] = (
        "not_modeled_sufficient_depth_assumed"
    )
    quantity_basis: Literal["one_native_unit_return_normalization_not_order"] = (
        "one_native_unit_return_normalization_not_order"
    )
    entry_notional_total: ExactResearchDecimal = Field(ge=0)
    net_return_percent: ExactResearchDecimal | None
    net_return_basis: Literal["total_modeled_entry_notional_without_leverage"] = (
        "total_modeled_entry_notional_without_leverage"
    )

    @model_validator(mode="after")
    def normalized_return(self):
        with localcontext() as context:
            context.prec = 416
            expected = (
                self.net_pnl_scenario / self.entry_notional_total * Decimal(100)
                if self.net_pnl_scenario is not None and self.entry_notional_total > 0
                else None
            )
        if self.net_return_percent != expected:
            raise ValueError("liquid_normalized_return_invalid")
        return self
