"""Planned complete fills ignore market-gap/depth mechanics, preserving strategy exits."""

from decimal import Decimal, localcontext

import pytest
from pydantic import ValidationError
from test_research_strategy_aggregate import aggregate_path
from test_research_strategy_levels import formation, instrument, levels, parameters
from test_research_strategy_simulation import run_path

from app.schemas.research_strategy_aggregate import StrategyAggregateCost
from app.schemas.research_strategy_liquid import LiquidStrategyParameters, LiquidStrategyScenario
from app.services.research_strategy_levels import _digest
from app.services.research_strategy_simulation import simulate_strategy


def liquid_parameters(**changes):
    body = parameters(**changes).model_dump(mode="json")
    body.pop("entry_model")
    body.pop("small_partial_policy")
    body["version"] = "liquid-strategy-parameters-v1"
    return LiquidStrategyParameters.model_validate(body)


def liquid_path(rows, *, terms=None, **options):
    _, inputs = run_path(rows, terms=terms or liquid_parameters(), **options)
    price, terms, spec, _, history, at = inputs
    scenario = LiquidStrategyScenario(
        quantity="1",
        costs=StrategyAggregateCost(round_trip_rate="0.01"),
        levels_hash=_digest(price),
    )
    return simulate_strategy(price, terms, spec, scenario, history, as_of=at)


def test_entry_gap_is_not_a_new_cancel_or_a_different_fill_price():
    rows = [(100, 104, 99, 102), (120, 125, 119, 122)]
    old = aggregate_path(rows)
    new = liquid_path(rows)
    assert old.state == "cancelled" and old.attempts == 0
    assert new.state == "completed" and new.attempts == 1
    assert [(e.model_fill_price, e.quantity) for e in new.events if e.model_fill_price] == [
        (102, 1),
        (108, Decimal("0.5")),
        (113, Decimal("0.5")),
    ]
    assert new.net_pnl_scenario == Decimal("7.48")
    assert new.gap_evaluation == "not_modeled_planned_levels_assumed"


def test_stop_gap_uses_planned_stop_and_keeps_legacy_open_price_rule():
    rows = [(100, 104, 99, 102), (102, 104, 100, 103), (90, 95, 89, 92)]
    old, new = aggregate_path(rows), liquid_path(rows)
    assert old.events[-1].model_fill_price == 90
    assert new.events[-1].model_fill_price == 98
    assert new.gross_pnl_at_model_fills == -4 and new.net_pnl_scenario == Decimal("-5.02")
    with localcontext() as context:
        context.prec = 416
        assert new.net_return_percent == Decimal("-5.02") / 102 * 100


def test_planned_partial_exit_is_preserved_even_without_order_lot_or_depth_checks():
    spec = instrument(
        lot_size="10",
        minimum_quantity="10",
        maximum_market_quantity=None,
        minimum_notional="100000",
    )
    result = liquid_path(
        [(100, 104, 99, 102), (102, 109, 100, 107), (108, 114, 107, 113)], spec=spec
    )
    assert result.state == "completed"
    assert [e.quantity for e in result.events if e.kind in {"partial_target", "final_target"}] == [
        Decimal("0.5"),
        Decimal("0.5"),
    ]
    assert result.entry_notional_total == 102 and result.aggregate_cost_scenario == Decimal("1.02")


def test_time_exit_uses_previous_close_as_planned_reference():
    result = liquid_path(
        [(100, 104, 99, 102), (102, 104, 100, 103), (200, 205, 199, 201)],
        terms=liquid_parameters(holding_bars=1),
    )
    assert result.events[-1].kind == "time_exit" and result.events[-1].model_fill_price == 103
    assert result.net_pnl_scenario == Decimal("-0.02")


def test_strategy_chase_boundary_still_applies_to_signal_close():
    result = liquid_path([(100, 122, 99, 120), (120, 125, 119, 124)])
    assert result.state == "cancelled" and result.attempts == 0
    assert result.reason == "signal_close_outside_entry_or_chase_zone"


def test_intrabar_order_unknown_and_missing_data_are_not_price_gap_models():
    both = liquid_path([(100, 104, 99, 102), (102, 114, 97, 110)])
    assert both.state == "ambiguous" and both.net_return_percent is None
    missing = liquid_path(
        [(100, 104, 99, 102), (102, 105, 100, 104), (104, 110, 102, 109)], missing=(1,)
    )
    assert missing.state == "insufficient_coverage" and missing.net_return_percent is None


def test_short_normalized_model_is_symmetric_and_uses_exact_planned_fractions():
    terms = liquid_parameters()
    spec = instrument(
        instrument_id="BTC-USDT-SWAP",
        product="SWAP",
        contract_type="linear",
        base_units_per_quantity="0.01",
        max_leverage="10",
    )
    price = levels(
        "short",
        terms=terms,
        spec=spec,
        root=formation(series=dict(asset="BTC", product="SWAP", timeframe="4h")),
    )
    result = liquid_path(
        [(90, 91, 87, 88), (88, 90, 81, 83), (82, 83, 76, 77)],
        terms=terms,
        spec=spec,
        price=price,
        direction="short",
    )
    assert result.state == "completed" and result.net_return_percent > 0
    assert result.aggregate_cost_scenario == Decimal("0.0088")


def test_return_normalization_does_not_accept_an_account_order_quantity():
    with pytest.raises(ValidationError, match="one_native_unit"):
        LiquidStrategyScenario(
            quantity="100",
            costs=StrategyAggregateCost(round_trip_rate="0.01"),
            levels_hash="a" * 64,
        )
