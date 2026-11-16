"""Hand-authored paths distinguish modeled fills from unknowable OHLC order."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext

import pytest
from test_research_strategy_levels import NOW, costs, formation, instrument, levels, parameters

from app.schemas.research import ResearchHistory
from app.schemas.research_strategy_simulation import StrategySimulation, StrategySimulationScenario
from app.services.research_strategy_levels import _digest
from app.services.research_strategy_simulation import simulate_strategy

DURATION = 4 * 3600 * 1000
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def run_path(
    rows,
    *,
    terms=None,
    spec=None,
    price=None,
    direction="long",
    quantity="1",
    scenario_costs=None,
    missing=(),
    cutoff=None,
):
    terms, spec = terms or parameters(), spec or instrument()
    price = price or levels(direction, terms=terms, spec=spec)
    scenario = StrategySimulationScenario(
        quantity=quantity,
        costs=scenario_costs or costs(),
        levels_hash=_digest(price),
    )
    candles = []
    for index, (opening, high, low, close) in enumerate(rows):
        if index in missing:
            continue
        candles.append(
            dict(
                ts_open=price.activation_open_ms + index * DURATION,
                open=str(opening),
                high=str(high),
                low=str(low),
                close=str(close),
                volume="10",
                quote_volume="1000",
                closed=True,
            )
        )
    as_of = cutoff or EPOCH + timedelta(
        milliseconds=price.activation_open_ms + len(rows) * DURATION
    )
    history = ResearchHistory(
        series=price.series,
        candles=tuple(candles),
        received_at=as_of,
        source_url="https://www.okx.com/api/v5/market/history-candles",
    )
    result = simulate_strategy(price, terms, spec, scenario, history, as_of=as_of)
    return result, (price, terms, spec, scenario, history, as_of)


def test_confirmation_close_never_fills_same_close_and_partial_then_final():
    result, inputs = run_path(
        [
            (100, 104, 99, 102),  # close signal; the high is irrelevant to entry.
            (102, 109, 100, 107),  # enter at next open, half at target108, trail104.
            (108, 114, 107, 113),  # remainder at target113, no stop touch.
        ]
    )
    assert result.state == "completed" and result.attempts == 1
    assert [e.kind for e in result.events] == [
        "signal",
        "entry",
        "partial_target",
        "trailing_update",
        "final_target",
    ]
    fills = [e for e in result.events if e.model_fill_price is not None]
    assert [(e.model_fill_price, e.quantity) for e in fills] == [
        (102, 1),
        (108, Decimal("0.5")),
        (113, Decimal("0.5")),
    ]
    assert result.events[1].bar_open_ms == result.events[0].observed_at_ms
    assert result.gross_pnl_at_model_fills == Decimal("8.5")
    assert result.net_pnl_scenario == Decimal("8.5") and result.remaining_quantity == 0
    assert result.actual_pnl_evaluation == "not_evaluated"
    assert result.execution_authority == "none"
    # Reload and recompute under a hostile ambient precision, no outcome drift.
    with localcontext() as context:
        context.prec = 4
        assert StrategySimulation.model_validate_json(result.model_dump_json()) == result
        assert simulate_strategy(*inputs[:5], as_of=inputs[5]) == result


def test_same_bar_stop_and_first_target_remains_unknown_without_favorable_fill():
    result, _ = run_path([(100, 104, 99, 102), (102, 109, 97, 106)])
    assert result.state == "ambiguous" and result.net_pnl_scenario is None
    assert [e.kind for e in result.events] == ["signal", "entry", "ambiguous_exit"]
    assert result.remaining_quantity == 1 and result.gross_pnl_at_model_fills == 0


def test_gap_stop_uses_open_not_ideal_protection_price_and_charges_slippage_once():
    scenario = costs(
        entry_slippage_rate="0.001",
        stop_slippage_rate="0.002",
        entry_fee_rate="0.001",
        exit_fee_rate="0.001",
        holding_cost_rate_reserve="0.003",
    )
    result, _ = run_path(
        [
            (100, 104, 99, 102),
            (102, 105, 100, 103),
            (90, 95, 85, 92),
        ],
        scenario_costs=scenario,
    )
    assert result.state == "completed"
    stop = next(e for e in result.events if e.kind == "protective_stop")
    assert stop.reference_price == 90 and stop.model_fill_price == Decimal("89.820")
    assert result.gross_pnl_at_model_fills == Decimal("-12.282")
    assert result.fees_scenario == Decimal("0.191922")
    assert result.holding_cost_scenario == Decimal("0.306")
    assert result.slippage_cost_attribution == Decimal("0.282")
    assert result.net_pnl_scenario == Decimal("-12.779922")


def test_open_first_target_then_intrabar_stop_has_known_order_and_next_bar_trail():
    result, _ = run_path(
        [
            (100, 104, 99, 102),
            (102, 105, 100, 103),
            (109, 110, 97, 99),
        ]
    )
    assert result.state == "completed" and result.net_pnl_scenario == Decimal("1.5")
    assert [
        e.model_fill_price for e in result.events if e.kind in {"partial_target", "protective_stop"}
    ] == [109, 98]
    # No close-based trailing stop is retrospectively activated inside this bar.
    assert all(e.kind != "trailing_update" for e in result.events)


def test_open_first_target_then_stop_and_final_intrabar_is_unknown_for_remainder():
    result, _ = run_path(
        [
            (100, 104, 99, 102),
            (102, 105, 100, 103),
            (109, 114, 97, 110),
        ]
    )
    assert result.state == "ambiguous" and result.net_pnl_scenario is None
    assert result.remaining_quantity == Decimal("0.5")
    assert result.gross_pnl_at_model_fills == Decimal("3.5")


def test_chase_limit_cancels_next_open_and_never_moves_frozen_levels():
    result, _ = run_path([(100, 104, 99, 102), (110, 115, 109, 114)])
    assert result.state == "cancelled" and result.attempts == 0
    assert result.net_pnl_scenario == 0
    assert result.events[-1].reason == "next_open_outside_entry_or_chase_zone"
    assert all(e.kind != "entry" for e in result.events)


def test_small_partial_is_retained_until_final_not_rounded_up_or_repeated():
    spec = instrument(lot_size="1", minimum_quantity="1")
    result, _ = run_path(
        [
            (100, 104, 99, 102),
            (102, 109, 100, 107),
            (109, 110, 100, 109),
            (110, 114, 109, 113),
        ],
        spec=spec,
    )
    assert result.state == "completed" and result.net_pnl_scenario == 11
    assert sum(e.kind == "small_partial_retained" for e in result.events) == 1
    assert all(e.kind not in {"partial_target", "trailing_update"} for e in result.events)
    assert sum(e.quantity or 0 for e in result.events if e.kind == "final_target") == 1


def test_history_gap_cannot_be_skipped_to_create_later_profitable_outcome():
    result, _ = run_path(
        [
            (100, 104, 99, 102),
            (102, 105, 100, 103),
            (104, 114, 101, 113),
        ],
        missing=(1,),
    )
    assert result.state == "insufficient_coverage" and result.net_pnl_scenario is None
    assert result.attempts == 0 and result.events[-1].kind == "coverage_gap"


def test_two_confirmation_closes_reset_streak_and_expiry_cancels_pending_entry():
    terms = parameters(family="compression_breakout", confirmation_closes=2)
    result, _ = run_path(
        [(100, 104, 99, 102), (102, 104, 99, 100), (100, 104, 99, 102)], terms=terms
    )
    assert result.state == "expired" and not result.events
    terms = parameters(wait_bars=1)
    result, _ = run_path([(100, 104, 99, 102), (102, 120, 100, 115)], terms=terms)
    assert result.state == "expired" and result.attempts == 0


def test_time_exit_uses_next_open_after_holding_limit_not_last_close():
    result, _ = run_path(
        [
            (100, 104, 99, 102),
            (102, 105, 100, 104),
            (105, 107, 101, 106),
        ],
        terms=parameters(holding_bars=1),
    )
    assert result.state == "completed" and result.net_pnl_scenario == 3
    assert result.events[-1].kind == "time_exit" and result.events[-1].model_fill_price == 105


def test_same_formation_reentry_requires_cooldown_and_new_close_signal():
    terms = parameters(max_attempts=2, cooldown_bars=1, wait_bars=8)
    result, _ = run_path(
        [
            (100, 104, 99, 102),  # signal
            (102, 104, 97, 102),  # entry then stop, exit bar close cannot signal
            (102, 105, 100, 104),  # cooldown: no signal
            (102, 105, 100, 104),  # fresh signal
            (102, 114, 100, 113),  # second entry, partial+final
        ],
        terms=terms,
    )
    assert result.state == "completed" and result.attempts == 2
    assert [e.bar_open_ms for e in result.events if e.kind == "signal"] == [
        levels(terms=terms).activation_open_ms,
        levels(terms=terms).activation_open_ms + 3 * DURATION,
    ]
    assert result.net_pnl_scenario == Decimal("4.5")


def test_left_trial_has_close_confirmation_then_next_open_and_original_atr_trailing():
    terms = parameters(family="left_trial", wait_bars=6)
    result, _ = run_path(
        [
            (94, 95, 90, 91),
            (91, 97, 90, 96),
            (96, 101, 95, 100),
        ],
        terms=terms,
    )
    assert result.state == "completed" and result.net_pnl_scenario == 7
    trail = next(e for e in result.events if e.kind == "trailing_update")
    assert trail.reference_price == 93  # close96 - frozenATR2 * trail1.5


def test_short_linear_direction_costs_and_targets_are_symmetric():
    terms = parameters()
    spec = instrument(
        instrument_id="BTC-USDT-SWAP",
        product="SWAP",
        contract_type="linear",
        base_units_per_quantity="0.01",
        lot_size="1",
        minimum_quantity="1",
        max_leverage="10",
    )
    root = formation(series=dict(asset="BTC", product="SWAP", timeframe="4h"))
    price = levels("short", terms=terms, spec=spec, root=root)
    result, _ = run_path(
        [
            (90, 91, 87, 88),
            (88, 90, 81, 83),
            (81, 82, 76, 77),
        ],
        terms=terms,
        spec=spec,
        price=price,
        quantity="100",
    )
    assert result.state == "completed" and result.net_pnl_scenario == Decimal("8.5")
    assert result.remaining_quantity == 0


@pytest.mark.parametrize("kind", ["parameters", "scope", "document", "scenario"])
def test_changed_frozen_inputs_are_blocked(kind):
    result, inputs = run_path([(100, 104, 99, 102)])
    price, terms, spec, scenario, history, as_of = inputs
    if kind == "parameters":
        terms = parameters(trail_atr="2")
    elif kind == "scope":
        spec = instrument(instrument_id="ETH-USDT", base_currency="ETH")
    elif kind == "document":
        spec = instrument(source_document="e" * 64)
    else:
        scenario = scenario.model_copy(update={"levels_hash": "e" * 64})
    blocked = simulate_strategy(price, terms, spec, scenario, history, as_of=as_of)
    assert blocked.state == "blocked" and blocked.net_pnl_scenario is None
    assert blocked.remaining_quantity is None


def test_partial_cannot_leave_untradeable_tail_quantity():
    terms = parameters(first_exit_fraction="0.7", wait_bars=5)
    spec = instrument(lot_size="0.1", minimum_quantity="0.6")
    result, _ = run_path(
        [
            (100, 104, 99, 102),
            (102, 109, 100, 107),
            (109, 114, 100, 113),
        ],
        terms=terms,
        spec=spec,
    )
    assert result.state == "completed" and result.net_pnl_scenario == 11
    assert all(e.kind != "partial_target" for e in result.events)
    assert sum(e.kind == "small_partial_retained" for e in result.events) == 1


def test_exit_below_minimum_requires_verified_venue_exception_not_assumed_fill():
    result, _ = run_path(
        [
            (100, 104, 99, 102),
            (102, 105, 97, 100),
        ],
        spec=instrument(minimum_notional="100"),
    )
    assert result.state == "ambiguous" and result.net_pnl_scenario is None
    assert result.remaining_quantity == 1
    assert result.events[-1].kind == "unexecutable_exit"
    assert result.events[-1].reason == "exit_minimum_order_exception_not_verified"


def test_metadata_validity_expiring_during_hold_keeps_outcome_unknown():
    result, _ = run_path(
        [
            (100, 104, 99, 102),
            (102, 105, 100, 103),
            (103, 106, 100, 104),
            (104, 106, 100, 104),
            (104, 120, 90, 110),
        ],
        spec=instrument(valid_until=NOW + timedelta(hours=20)),
    )
    assert result.state == "ambiguous" and result.net_pnl_scenario is None
    assert result.reason == "instrument_metadata_expires_during_position"


def test_much_later_evaluation_does_not_require_bars_after_terminal_expiry():
    rows = [(100, 101, 99, 100)] * 3
    result, _ = run_path(rows, cutoff=NOW + timedelta(days=2000))
    assert result.state == "expired" and result.evaluated_bars == 3
    assert result.net_pnl_scenario == 0 and result.events == ()


def test_source_cannot_claim_knowledge_of_future_complete_bars():
    _, inputs = run_path([(100, 104, 99, 102)])
    price, terms, spec, scenario, history, as_of = inputs
    history = history.model_copy(update={"received_at": NOW})
    result = simulate_strategy(price, terms, spec, scenario, history, as_of=as_of)
    assert result.state == "blocked" and result.net_pnl_scenario is None
    assert result.reason == "closed_candle_precedes_source_knowledge"


def test_evaluation_before_first_complete_observation_stays_waiting():
    result, _ = run_path([], cutoff=NOW + timedelta(hours=1))
    assert result.state == "waiting" and result.evaluated_bars == 0
    assert result.events == () and result.net_pnl_scenario is None


def test_market_order_maximum_limits_apply_to_entry_and_exit():
    result, _ = run_path([(100, 104, 99, 102)], spec=instrument(maximum_market_quantity="0.5"))
    assert result.state == "blocked" and result.net_pnl_scenario is None
    result, _ = run_path(
        [(100, 104, 99, 102), (102, 114, 100, 113)],
        spec=instrument(lot_size="1", minimum_quantity="1", maximum_market_notional="105"),
    )
    assert result.state == "ambiguous" and result.net_pnl_scenario is None
    assert result.reason == "exit_notional_exceeds_single_market_order_limit"
