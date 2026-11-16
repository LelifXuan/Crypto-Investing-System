"""Exit-bar extrema are bounds; missing/unverifiable held paths stay unknown."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext

from test_research_strategy_levels import formation, instrument, levels
from test_research_strategy_liquid import liquid_parameters

from app.schemas.research import ResearchHistory
from app.schemas.research_diagnostic import DiagnosticGeometry, DiagnosticReferenceGrid
from app.schemas.research_strategy_aggregate import StrategyAggregateCost
from app.services.research_diagnostic_engine import ReferenceScenario
from app.services.research_diagnostic_excursions import excursion_bounds
from app.services.research_strategy_path import PathInstrument, replay_price_path

DURATION = 14400000


def path(rows, *, holding=12, cutoff_bars=None, missing=(), direction="long"):
    params = liquid_parameters(holding_bars=holding)
    spec = instrument(instrument_id="BTC-USDT-SWAP", product="SWAP", contract_type="linear")
    root = formation(
        series=dict(asset="BTC", product="SWAP", timeframe="4h"),
    )
    price = levels(direction, terms=params, spec=spec, root=root)
    geometry = DiagnosticGeometry(
        series=price.series,
        prefix_hash="a" * 64,
        direction=direction,
        frozen_atr=price.frozen_atr,
        entry_low=price.entry_low,
        entry_high=price.entry_high,
        trigger_price=price.trigger_price,
        worst_entry=price.worst_entry,
        stop_price=price.stop_price,
        first_target=price.first_target,
        final_target=price.final_target,
        activation_open_ms=price.activation_open_ms,
        expires_close_ms=price.expires_close_ms,
        reference_grid=DiagnosticReferenceGrid(series=price.series),
    )
    candles = [
        dict(
            ts_open=price.activation_open_ms + i * DURATION,
            open=str(opening),
            high=str(high),
            low=str(low),
            close=str(close),
            volume="1",
            quote_volume="100",
            closed=True,
        )
        for i, (opening, high, low, close) in enumerate(rows)
        if i not in missing
    ]
    at = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(
        milliseconds=price.activation_open_ms + len(rows) * DURATION,
    )
    history = ResearchHistory(
        series=price.series,
        candles=candles,
        received_at=at,
        source_url="https://www.okx.com/api/v5/market/history-candles",
    )
    native = PathInstrument(
        tick_size=None,
        lot_size=Decimal(1),
        base_units_per_quantity=Decimal(1),
        minimum_quantity=Decimal(0),
        minimum_notional=Decimal(0),
        maximum_market_notional=None,
        valid_from_ms=price.activation_open_ms,
        valid_until_ms=price.activation_open_ms + 100 * DURATION,
    )
    trace = replay_price_path(
        geometry,
        params,
        native,
        ReferenceScenario(StrategyAggregateCost(round_trip_rate="0.01")),
        history.candles,
        duration=DURATION,
        as_of_ms=price.activation_open_ms + (cutoff_bars or len(rows)) * DURATION,
    )
    return trace, excursion_bounds(trace, history, direction)


def pct(delta, entry=102):
    with localcontext() as context:
        context.prec = 416
        return Decimal(delta) / Decimal(entry) * 100


def test_final_target_bar_high_low_are_not_claimed_as_exact_held_extremes():
    trace, (result,) = path([(100, 104, 99, 102), (102, 120, 100, 113)])
    assert trace.state == "completed" and trace.net == Decimal("7.48")
    assert result.status == "bounded"
    assert result.adverse_return_lower_percent == pct(-2)
    assert result.adverse_return_upper_percent == 0
    assert result.favorable_return_lower_percent == pct(11)
    assert result.favorable_return_upper_percent == pct(18)


def test_short_excursions_reverse_price_sign_and_keep_exit_bar_uncertainty():
    trace, (result,) = path([(90, 91, 86, 88), (88, 90, 70, 77)], direction="short")
    assert trace.state == "completed" and result.status == "bounded"
    assert result.adverse_return_lower_percent == pct(-2, 88)
    assert result.adverse_return_upper_percent == 0
    assert result.favorable_return_lower_percent == pct(11, 88)
    assert result.favorable_return_upper_percent == pct(18, 88)


def test_stop_bar_low_can_be_after_exit_and_is_only_a_lower_bound():
    trace, (result,) = path([(100, 104, 99, 102), (102, 106, 97, 99)])
    assert trace.state == "completed"
    assert result.adverse_return_lower_percent == pct(-5)
    assert result.adverse_return_upper_percent == pct(-4)
    assert result.favorable_return_lower_percent == 0
    assert result.favorable_return_upper_percent == pct(4)


def test_next_open_time_exit_excludes_every_extreme_of_new_bar():
    trace, (result,) = path(
        [(100, 104, 99, 102), (102, 104, 100, 103), (200, 500, 1, 201)], holding=1
    )
    assert trace.events[-1]["kind"] == "time_exit"
    assert result.adverse_return_lower_percent == result.adverse_return_upper_percent == pct(-2)
    assert result.favorable_return_lower_percent == result.favorable_return_upper_percent == pct(2)


def test_ambiguous_stop_and_target_keeps_net_unknown_and_returns_only_bounds():
    trace, (result,) = path([(100, 104, 99, 102), (102, 114, 97, 110)])
    assert trace.state == "ambiguous" and trace.net is None
    assert result.status == "bounded"
    assert result.adverse_return_lower_percent == pct(-5)
    assert result.adverse_return_upper_percent == result.favorable_return_lower_percent == 0
    assert result.favorable_return_upper_percent == pct(12)


def test_late_entry_cannot_use_future_tail_bars_after_evaluation_cutoff():
    trace, (result,) = path(
        [(100, 101, 99, 100), (100, 104, 99, 102), (102, 104, 100, 103), (103, 999, 1, 500)],
        cutoff_bars=3,
    )
    assert trace.state == "open" and trace.evaluated_bars == 3
    assert trace.events[-1]["kind"] == "entry"
    assert result.status == "bounded"
    assert result.adverse_return_lower_percent == result.adverse_return_upper_percent == pct(-2)
    assert result.favorable_return_lower_percent == result.favorable_return_upper_percent == pct(2)


def test_missing_held_bar_cannot_be_replaced_with_zero_excursion():
    trace, (result,) = path(
        [(100, 104, 99, 102), (102, 104, 100, 103), (103, 105, 100, 104), (104, 106, 101, 105)],
        missing=(2,),
    )
    assert trace.state == "insufficient_coverage" and result.status == "unavailable"
    assert result.adverse_return_lower_percent is None
    assert result.favorable_return_upper_percent is None


def test_planned_fill_can_have_scenario_return_without_ohlc_verifiable_excursion():
    trace, (result,) = path([(100, 104, 99, 102), (120, 125, 119, 122)])
    assert trace.state == "completed" and trace.net == Decimal("7.48")
    assert result.status == "unavailable"
    assert result.reason == "planned_fill_outside_observed_exit_bar"
    assert result.adverse_return_lower_percent is result.favorable_return_upper_percent is None
