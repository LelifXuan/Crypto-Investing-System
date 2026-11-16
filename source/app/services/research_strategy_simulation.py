"""Replay a pre-registered market-order scenario with explicit OHLC ambiguity.

No fill, fee or funding fact is written. Results are path-dependent simulations,
not a statement that a venue filled orders or that an account approved exposure.
"""

from datetime import datetime
from decimal import Decimal, localcontext

from app.schemas.research import ResearchHistory
from app.schemas.research_momentum import _epoch_ms
from app.schemas.research_strategy_aggregate import (
    StrategyAggregateScenario,
    StrategyAggregateSimulation,
)
from app.schemas.research_strategy_contract import (
    StrategyInstrument,
    StrategyLevels,
    StrategyParameters,
)
from app.schemas.research_strategy_liquid import (
    LiquidStrategyParameters,
    LiquidStrategyScenario,
    LiquidStrategySimulation,
)
from app.schemas.research_strategy_simulation import StrategySimulation, StrategySimulationScenario
from app.services.research_strategy_levels import ARITHMETIC_PRECISION, _digest, _step
from app.services.research_strategy_path import PathInstrument, PathTrace, replay_price_path


def simulate_strategy(
    levels: StrategyLevels,
    parameters: StrategyParameters,
    instrument: StrategyInstrument,
    scenario: StrategySimulationScenario | StrategyAggregateScenario | LiquidStrategyScenario,
    history: ResearchHistory,
    *,
    as_of: datetime,
    entry_end_at: datetime | None = None,
) -> StrategySimulation | StrategyAggregateSimulation | LiquidStrategySimulation:
    # A diagnostic geometry is not a published strategy contract.
    if not isinstance(levels, StrategyLevels):
        raise ValueError("strategy_levels_contract_required")
    as_of = ResearchHistory.aware_utc(as_of)
    if entry_end_at is not None:
        entry_end_at = ResearchHistory.aware_utc(entry_end_at)
        if entry_end_at > as_of:
            raise ValueError("strategy_revision_end_not_known")
    with localcontext() as context:
        context.prec = ARITHMETIC_PRECISION
        reason = _validation_reason(levels, parameters, instrument, scenario, history, as_of)
        trace = (
            PathTrace(state="blocked", reason=reason)
            if reason
            else replay_price_path(
                levels,
                parameters,
                PathInstrument(
                    tick_size=instrument.tick_size,
                    lot_size=instrument.lot_size,
                    base_units_per_quantity=instrument.base_units_per_quantity,
                    minimum_quantity=instrument.minimum_quantity,
                    minimum_notional=instrument.minimum_notional,
                    maximum_market_notional=instrument.maximum_market_notional,
                    valid_from_ms=_epoch_ms(instrument.published_at),
                    valid_until_ms=_epoch_ms(instrument.valid_until),
                ),
                scenario,
                history.candles,
                duration=history.series.duration_ms,
                as_of_ms=_epoch_ms(as_of),
                entry_end_ms=_epoch_ms(entry_end_at) if entry_end_at is not None else None,
                bundled=isinstance(scenario, StrategyAggregateScenario),
                liquid=isinstance(scenario, LiquidStrategyScenario),
            )
        )
        return _result(trace, levels, scenario, history, as_of, entry_end_at)


def _validation_reason(levels, parameters, instrument, scenario, history, as_of):
    liquid = isinstance(scenario, LiquidStrategyScenario)
    duration = history.series.duration_ms
    long = levels.direction == "long"
    if (
        scenario.levels_hash != _digest(levels)
        or levels.parameters_hash != _digest(parameters)
        or levels.instrument_source_document != instrument.source_document
        or history.series != levels.series
        or history.series.instrument != instrument.instrument_id
        or history.series.asset != instrument.base_currency
        or history.series.product != instrument.product
        or liquid != isinstance(parameters, LiquidStrategyParameters)
    ):
        reason = "scenario_scope_or_input_hash_mismatch"
        return reason
    if instrument.contract_type == "inverse" or (instrument.product == "SPOT" and not long):
        reason = "execution_tool_formula_or_financing_unavailable"
        return reason
    if not liquid and (
        scenario.quantity != _step(scenario.quantity, instrument.lot_size, upward=False)
        or (scenario.quantity < instrument.minimum_quantity)
    ):
        reason = "scenario_quantity_not_valid_for_instrument"
        return reason
    if not liquid and (
        instrument.maximum_market_quantity is None
        or (scenario.quantity > instrument.maximum_market_quantity)
    ):
        reason = "market_order_quantity_limit_missing_or_exceeded"
        return reason
    if as_of < history.received_at:
        reason = "evaluation_history_not_yet_known"
        return reason
    if any(
        bar.closed and bar.ts_open + duration > _epoch_ms(history.received_at)
        for bar in history.candles
    ):
        reason = "closed_candle_precedes_source_knowledge"
        return reason
    return None


def _result(trace, levels, scenario, history, as_of, entry_end_at):
    blocked = trace.state == "blocked"
    result = dict(
        levels_hash=_digest(levels),
        scenario_hash=_digest(scenario),
        history_hash=_digest(history),
        as_of=as_of,
        entry_end_at=entry_end_at,
        state=trace.state,
        reason=trace.reason,
        attempts=trace.attempts,
        remaining_quantity=None if blocked else trace.remaining_quantity,
        evaluated_bars=trace.evaluated_bars,
        events=trace.events,
        gross_pnl_at_model_fills=None if blocked else trace.gross,
        fees_scenario=None if blocked else trace.fees,
        holding_cost_scenario=None if blocked else trace.holding,
        slippage_cost_attribution=None if blocked else trace.slippage,
        net_pnl_scenario=trace.net,
    )
    if isinstance(scenario, StrategyAggregateScenario):
        result.update(
            fees_scenario=None,
            holding_cost_scenario=None,
            slippage_cost_attribution=None,
            aggregate_cost_scenario=None if blocked else trace.aggregate_cost,
            round_trip_rate=scenario.costs.round_trip_rate,
        )
        if isinstance(scenario, LiquidStrategyScenario):
            result.update(
                entry_notional_total=trace.entry_notional_total,
                net_return_percent=trace.net / trace.entry_notional_total * Decimal(100)
                if trace.net is not None and trace.entry_notional_total > 0
                else None,
            )
            return LiquidStrategySimulation(**result)
        return StrategyAggregateSimulation(**result)
    return StrategySimulation(**result)
