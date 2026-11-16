from datetime import datetime, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError
from test_research_strategy_levels import NOW, budget, instrument, levels, parameters
from test_research_strategy_simulation import run_path

from app.schemas.research_strategy_aggregate import (
    StrategyAggregateCost,
    StrategyAggregateScenario,
    StrategyAggregateSimulation,
)
from app.schemas.research_strategy_simulation import StrategySimulation
from app.services.research_strategy_levels import _digest, size_research_scenario
from app.services.research_strategy_simulation import simulate_strategy


def payload(**changes):
    return (
        dict(
            levels_hash="a" * 64,
            scenario_hash="b" * 64,
            history_hash="c" * 64,
            as_of=datetime(2026, 10, 23, tzinfo=timezone.utc),
            state="completed",
            remaining_quantity="0",
            evaluated_bars=2,
            events=(),
            attempts=1,
            gross_pnl_at_model_fills="200",
            fees_scenario=None,
            holding_cost_scenario=None,
            slippage_cost_attribution=None,
            net_pnl_scenario="100",
            aggregate_cost_scenario="100",
            round_trip_rate="0.01",
        )
        | changes
    )


def test_single_bundled_rate_and_components_are_explicit_not_fake_actual_fees():
    costs = StrategyAggregateCost(round_trip_rate="0.01")
    assert costs.round_trip_rate == Decimal("0.01")
    assert "entry_fee_rate" not in costs.model_dump()
    assert costs.components_evaluation == "bundled_not_separately_modeled"
    report = StrategyAggregateSimulation(**payload())
    assert report.net_pnl_scenario == 100 and report.fees_scenario is None
    assert StrategyAggregateSimulation.model_validate_json(report.model_dump_json()) == report


def test_double_deduction_unknown_path_and_fake_component_breakdown_are_rejected():
    for changes in (dict(net_pnl_scenario="0"), dict(state="ambiguous"), dict(fees_scenario="100")):
        with pytest.raises(ValidationError):
            StrategyAggregateSimulation(**payload(**changes))


def test_zero_cost_is_an_explicit_assumption_and_float_money_is_rejected():
    assert StrategyAggregateCost(round_trip_rate="0").round_trip_rate == 0
    with pytest.raises(ValidationError):
        StrategyAggregateCost(round_trip_rate=0.01)


def test_legacy_simulation_remains_separate_and_keeps_its_old_net_identity():
    legacy = payload(
        net_pnl_scenario="190",
        fees_scenario="10",
        holding_cost_scenario="0",
        slippage_cost_attribution="4",
    )
    legacy.pop("aggregate_cost_scenario")
    legacy.pop("round_trip_rate")
    report = StrategySimulation(**legacy)
    assert report.version == "strategy-execution-simulation-v1"
    assert report.net_pnl_scenario == 190
    assert StrategySimulation.model_validate_json(report.model_dump_json()) == report


def aggregate_path(rows, **options):
    _, inputs = run_path(rows, **options)
    price, terms, spec, _, history, as_of = inputs
    scenario = StrategyAggregateScenario(
        quantity="1",
        costs=StrategyAggregateCost(round_trip_rate="0.01"),
        levels_hash=_digest(price),
    )
    return simulate_strategy(price, terms, spec, scenario, history, as_of=as_of)


def test_one_percent_charged_once_on_entry_not_once_per_partial_or_exit():
    result = aggregate_path([(100, 104, 99, 102), (102, 109, 100, 107), (108, 114, 107, 113)])
    assert result.state == "completed" and result.gross_pnl_at_model_fills == Decimal("8.5")
    assert result.aggregate_cost_scenario == Decimal("1.02")
    assert result.net_pnl_scenario == Decimal("7.48")
    assert (
        result.fees_scenario
        is result.holding_cost_scenario
        is result.slippage_cost_attribution
        is None
    )


def test_fresh_reentry_reserves_one_new_round_trip_and_ambiguous_path_stays_unknown():
    result = aggregate_path(
        [
            (100, 104, 99, 102),
            (102, 104, 97, 102),
            (102, 105, 100, 104),
            (102, 105, 100, 104),
            (102, 114, 100, 113),
        ],
        terms=parameters(max_attempts=2, cooldown_bars=1, wait_bars=8),
    )
    assert result.attempts == 2 and result.aggregate_cost_scenario == Decimal("2.04")
    assert result.gross_pnl_at_model_fills == Decimal("4.5")
    assert result.net_pnl_scenario == Decimal("2.46")
    unknown = aggregate_path([(100, 104, 99, 102), (102, 115, 90, 103)])
    assert unknown.state == "ambiguous" and unknown.net_pnl_scenario is None
    assert unknown.aggregate_cost_scenario == Decimal("1.02")


def test_bundled_cost_is_included_once_in_risk_and_available_capital_reserves():
    result = size_research_scenario(
        levels(), instrument(), StrategyAggregateCost(round_trip_rate="0.01"), budget(), as_of=NOW
    )
    assert result.quantity == Decimal("16.58")
    assert result.reserved_loss == Decimal("99.9774")
    assert result.capital_required == Decimal("1724.8174")
    assert result.formula_version == "linear-aggregate-cost-risk-reserve-v1"
