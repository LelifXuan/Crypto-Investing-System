"""Deterministic frozen levels and research-only linear risk reserves.

This arithmetic does not validate published roots, approve a trade or model
liquidation. The later registry must independently rebuild all trusted inputs.
"""

import hashlib
import json
from dataclasses import asdict
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, localcontext

from app.schemas.research import ResearchHistory
from app.schemas.research_momentum import _epoch_ms
from app.schemas.research_strategy_aggregate import StrategyAggregateCost
from app.schemas.research_strategy_contract import (
    StrategyCostScenario,
    StrategyFormation,
    StrategyInstrument,
    StrategyLevels,
    StrategyParameters,
    StrategyRiskBudget,
    StrategySizing,
)
from app.services.research_strategy_geometry import (
    ARITHMETIC_PRECISION,
    price_geometry,
)
from app.services.research_strategy_geometry import (
    price_step as _step,
)

ONE = Decimal(1)


def _digest(value) -> str:
    wire = json.dumps(value.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(wire.encode("utf-8")).hexdigest()


def _floor_ratio_step(numerator: Decimal, denominator: Decimal, step: Decimal) -> Decimal:
    n, nd = numerator.as_integer_ratio()
    d, dd = denominator.as_integer_ratio()
    s, sd = step.as_integer_ratio()
    count = (n * dd * sd) // (nd * d * s)
    with localcontext() as context:
        context.prec = ARITHMETIC_PRECISION
        return count * step


def _matching_instrument(formation: StrategyFormation, instrument: StrategyInstrument) -> bool:
    return (
        formation.series.instrument == instrument.instrument_id
        and formation.series.product == instrument.product
        and formation.series.asset == instrument.base_currency
        and formation.series.quote == instrument.quote_currency
    )


def build_levels(
    formation: StrategyFormation,
    parameters: StrategyParameters,
    instrument: StrategyInstrument,
    *,
    direction: str,
    created_at: datetime,
) -> StrategyLevels:
    """Freeze price and time geometry; no automatic direction or parameters.

    Candidate observation begins at the first complete UTC bar whose opening is
    strictly after every required knowledge/registration clock. This conservative
    v1 rule also skips a boundary-aligned opening; it never backdates a signal.
    Actual entry still needs confirmation and the following executable opening.
    """
    created_at = ResearchHistory.aware_utc(created_at)
    if direction not in {"long", "short"}:
        raise ValueError("strategy_direction_required")
    if not _matching_instrument(formation, instrument):
        raise ValueError("strategy_instrument_scope_mismatch")
    if (
        parameters.family == "compression_breakout"
        and formation.compression_eligibility != "eligible"
    ):
        raise ValueError("strategy_compression_not_eligible")
    if instrument.contract_type == "inverse":
        raise ValueError("strategy_inverse_formula_not_supported")
    known_at = max(created_at, formation.source_known_at, instrument.published_at)
    if known_at >= instrument.valid_until:
        raise ValueError("strategy_instrument_metadata_expired")
    duration = formation.series.duration_ms
    activation = (_epoch_ms(known_at) // duration + 1) * duration
    expires = activation + parameters.wait_bars * duration
    if expires > _epoch_ms(instrument.valid_until):
        raise ValueError("strategy_instrument_expires_before_wait_window")
    geometry = price_geometry(
        formation.lower,
        formation.upper,
        formation.atr,
        parameters,
        direction=direction,
        tick=instrument.tick_size,
    )
    return StrategyLevels(
        series=formation.series,
        price_snapshot_id=formation.price_snapshot_id,
        formation_hash=_digest(formation),
        parameters_hash=_digest(parameters),
        instrument_source_document=instrument.source_document,
        frozen_atr=formation.atr,
        direction=direction,
        **asdict(geometry),
        activation_open_ms=activation,
        expires_close_ms=expires,
    )


def size_research_scenario(
    levels: StrategyLevels,
    instrument: StrategyInstrument,
    costs: StrategyCostScenario | StrategyAggregateCost | None,
    budget: StrategyRiskBudget | None,
    *,
    as_of: datetime,
) -> StrategySizing:
    """Floor quantity under risk, capital and notional caps, including reserves.

    This is a user-supplied scenario, not an account approval. Gap loss beyond the
    explicit slippage scenario is unbounded by the stop and remains a separate
    stress/portfolio concern. Spot shorts need a separate inventory/financing
    contract and are unavailable even if a caller supplies a verification flag.
    """
    as_of = ResearchHistory.aware_utc(as_of)
    if budget is None or costs is None:
        missing = tuple(
            name
            for name, value in (("risk_budget_missing", budget), ("cost_scenario_missing", costs))
            if value is None
        )
        return StrategySizing(status="unavailable", blockers=missing)
    blockers = []
    if instrument.maximum_market_quantity is None:
        return StrategySizing(
            status="unavailable", blockers=("market_order_quantity_limit_missing",)
        )
    if (
        levels.series.instrument != instrument.instrument_id
        or levels.series.product != instrument.product
        or levels.series.asset != instrument.base_currency
        or levels.instrument_source_document != instrument.source_document
    ):
        blockers.append("instrument_scope_or_document_mismatch")
    age_ms = _epoch_ms(as_of) - _epoch_ms(budget.observed_at)
    if age_ms < 0:
        blockers.append("risk_budget_not_known_at_cutoff")
    elif age_ms > budget.max_age_seconds * 1000:
        blockers.append("risk_budget_stale")
    if not instrument.published_at <= as_of < instrument.valid_until:
        blockers.append("instrument_metadata_not_valid_at_cutoff")
    if instrument.contract_type == "inverse":
        blockers.append("inverse_formula_not_supported")
    if instrument.product == "SPOT" and levels.direction == "short":
        blockers.append("spot_short_inventory_and_financing_not_modeled")
    if budget.leverage > instrument.max_leverage:
        blockers.append("leverage_exceeds_instrument_limit")
    if instrument.product == "SPOT" and budget.leverage != ONE:
        blockers.append("spot_leverage_not_supported")
    if blockers:
        return StrategySizing(status="blocked", blockers=tuple(blockers))
    with localcontext() as context:
        context.prec = ARITHMETIC_PRECISION
        long = levels.direction == "long"
        sign = ONE if long else -ONE
        entry = levels.worst_entry * (ONE + sign * costs.entry_slippage_rate)
        stop_fill = levels.stop_price * (ONE - sign * costs.stop_slippage_rate)
        entry_fee = entry * costs.entry_fee_rate
        exit_fee = stop_fill * costs.exit_fee_rate
        holding_reserve = levels.worst_entry * costs.holding_cost_rate_reserve
        # One complete trade's bundled friction is reserved once. Use the
        # larger allowed entry notional for both sides so short entries do not
        # underreserve costs/capital at the upper edge of their entry region.
        aggregate_reserve = (
            max(levels.entry_low, levels.entry_high) * costs.round_trip_rate
            if isinstance(costs, StrategyAggregateCost)
            else Decimal(0)
        )
        multiplier = instrument.base_units_per_quantity
        unit_loss = (
            abs(entry - stop_fill) + entry_fee + exit_fee + holding_reserve + aggregate_reserve
        ) * multiplier
        risk = min(
            budget.equity * budget.risk_fraction,
            budget.loss_limit,
            budget.remaining_portfolio_risk,
            budget.remaining_asset_risk,
        )
        # Reserve margin from the larger entry/stop notional. Round the division
        # upward so finite precision never understates capital for short stress.
        context.rounding = ROUND_CEILING
        unit_margin = max(entry, stop_fill) * multiplier / budget.leverage
        unit_capital = (
            unit_margin + (entry_fee + exit_fee + holding_reserve + aggregate_reserve) * multiplier
        )
        context.rounding = ROUND_FLOOR
        # A long entry's adverse slippage can otherwise breach a notional cap
        # that appeared satisfied at the unslipped trigger/entry reference.
        unit_notional = max(levels.worst_entry, entry) * multiplier
        quantity = min(
            _step(instrument.maximum_market_quantity, instrument.lot_size, upward=False),
            _floor_ratio_step(risk, unit_loss, instrument.lot_size),
            _floor_ratio_step(budget.available_capital, unit_capital, instrument.lot_size),
            _floor_ratio_step(budget.remaining_notional, unit_notional, instrument.lot_size),
        )
        if instrument.maximum_market_notional is not None:
            quantity = min(
                quantity,
                _floor_ratio_step(
                    instrument.maximum_market_notional,
                    unit_notional,
                    instrument.lot_size,
                ),
            )
        if quantity <= 0 or quantity < instrument.minimum_quantity:
            return StrategySizing(status="blocked", blockers=("below_minimum_quantity",))
        notional = quantity * unit_notional
        if notional < instrument.minimum_notional:
            return StrategySizing(status="blocked", blockers=("below_minimum_notional",))
        # Derived reserves can have more than 64 digits (e.g. leverage 3).
        # Preserve their Decimal strings and round final reserves upward too;
        # truncating the division or its product would understate capital.
        context.rounding = ROUND_CEILING
        reserved_loss = quantity * unit_loss
        capital_required = quantity * unit_capital
        return StrategySizing(
            formula_version="linear-aggregate-cost-risk-reserve-v1"
            if isinstance(costs, StrategyAggregateCost)
            else "linear-strategy-risk-reserve-v1",
            status="sized",
            blockers=(),
            quantity=quantity,
            base_quantity=quantity * multiplier,
            risk_budget=risk,
            reserved_loss=reserved_loss,
            notional=notional,
            capital_required=capital_required,
        )
