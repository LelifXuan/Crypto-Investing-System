"""One explicitly bundled round-trip cost; legacy cost/replay bytes stay unchanged."""

from decimal import Decimal, localcontext
from typing import Literal

from pydantic import Field, model_validator

from app.schemas.research import ExactResearchDecimal, ResearchModel
from app.schemas.research_momentum import MomentumDecimal
from app.schemas.research_strategy_simulation import StrategySimulation, StrategySimulationScenario

ZERO = Decimal("0")


class StrategyAggregateCost(ResearchModel):
    version: Literal["aggregate-round-trip-cost-v1"] = "aggregate-round-trip-cost-v1"
    basis: Literal["round_trip_entry_notional"] = "round_trip_entry_notional"
    round_trip_rate: MomentumDecimal = Field(ge=0, lt=1)
    currency: Literal["USDT"] = "USDT"
    recognition: Literal["reserve_once_on_entry"] = "reserve_once_on_entry"
    components_evaluation: Literal["bundled_not_separately_modeled"] = (
        "bundled_not_separately_modeled"
    )

    # Shared execution arithmetic does not separately perturb fills or charge
    # itemized rates in this model. All assumed friction is reserved once below.
    @property
    def entry_fee_rate(self):
        return ZERO

    @property
    def exit_fee_rate(self):
        return ZERO

    @property
    def entry_slippage_rate(self):
        return ZERO

    @property
    def stop_slippage_rate(self):
        return ZERO

    @property
    def holding_cost_rate_reserve(self):
        return ZERO


class StrategyAggregateScenario(StrategySimulationScenario):
    version: Literal["aggregate-market-scenario-v1"] = "aggregate-market-scenario-v1"
    costs: StrategyAggregateCost
    exit_slippage_basis: Literal["included_in_bundled_cost_not_fill_displacement"] = (
        "included_in_bundled_cost_not_fill_displacement"
    )
    holding_cost_basis: Literal["included_in_round_trip_entry_notional_reserve"] = (
        "included_in_round_trip_entry_notional_reserve"
    )


class StrategyAggregateSimulation(StrategySimulation):
    version: Literal["aggregate-strategy-simulation-v1"] = "aggregate-strategy-simulation-v1"
    cost_basis: Literal["round_trip_entry_notional"] = "round_trip_entry_notional"
    round_trip_rate: MomentumDecimal = Field(ge=0, lt=1)
    aggregate_cost_scenario: ExactResearchDecimal | None = Field(default=None, ge=0)
    funding_evaluation: Literal["included_in_bundled_cost_not_actual_funding"] = (
        "included_in_bundled_cost_not_actual_funding"
    )
    components_evaluation: Literal["bundled_not_separately_modeled"] = (
        "bundled_not_separately_modeled"
    )

    @model_validator(mode="after")
    def totals(self):
        # Override the legacy validator, preserving its historical semantics on
        # StrategySimulation. Bundled costs are not relabeled as actual fees.
        if any(
            value is not None
            for value in (
                self.fees_scenario,
                self.holding_cost_scenario,
                self.slippage_cost_attribution,
            )
        ):
            raise ValueError("aggregate_cost_cannot_publish_itemized_components")
        if self.state == "blocked":
            if self.aggregate_cost_scenario is not None or self.net_pnl_scenario is not None:
                raise ValueError("aggregate_blocked_cost_is_unknown")
        elif self.aggregate_cost_scenario is None:
            raise ValueError("aggregate_cost_reserve_missing")
        if self.net_pnl_scenario is not None:
            if (
                self.state
                in {
                    "ambiguous",
                    "insufficient_coverage",
                    "blocked",
                    "open",
                    "pending_entry",
                    "waiting",
                    "cooldown",
                }
                or self.remaining_quantity != 0
                or self.gross_pnl_at_model_fills is None
            ):
                raise ValueError("aggregate_unknown_path_cannot_have_net_result")
            with localcontext() as context:
                context.prec = 416
                if (
                    self.net_pnl_scenario
                    != self.gross_pnl_at_model_fills - self.aggregate_cost_scenario
                ):
                    raise ValueError("aggregate_net_result_must_deduct_reserve_once")
        return self
