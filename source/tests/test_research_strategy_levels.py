"""Independent hand examples, exact rational boundaries and failure semantics."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from fractions import Fraction

import pytest
from pydantic import ValidationError

from app.schemas.research_strategy_contract import (
    StrategyCostScenario,
    StrategyFormation,
    StrategyInstrument,
    StrategyParameters,
    StrategyRiskBudget,
)
from app.services.research_strategy_levels import (
    _floor_ratio_step,
    _step,
    build_levels,
    size_research_scenario,
)

NOW = datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)


def formation(**changes):
    payload = dict(
        series=dict(asset="BTC", product="SPOT", timeframe="4h"),
        price_snapshot_id="research-price:" + "a" * 64,
        price_input_hash="b" * 64,
        history_document="c" * 64,
        lower="90",
        upper="100",
        atr="2",
        formation_close_ms=1792497600000,
        price_published_at=NOW,
        source_known_at=NOW,
        compression_eligibility="eligible",
        cohort="published_inputs",
    )
    return StrategyFormation.model_validate(payload | changes)


def parameters(**changes):
    payload = dict(
        family="price_breakout",
        buffer_atr="0.5",
        stop_atr="1",
        max_chase_atr="1",
        zone_fraction="0.2",
        confirmation_closes=1,
        wait_bars=3,
        holding_bars=12,
        first_target_r="1",
        final_target_r="2",
        first_exit_fraction="0.5",
        trail_atr="1.5",
        cooldown_bars=2,
        max_attempts=1,
    )
    return StrategyParameters.model_validate(payload | changes)


def instrument(**changes):
    payload = dict(
        instrument_id="BTC-USDT",
        product="SPOT",
        base_currency="BTC",
        contract_type="spot",
        tick_size="0.5",
        lot_size="0.01",
        minimum_quantity="0.01",
        minimum_notional="1",
        maximum_market_quantity="1000000",
        base_units_per_quantity="1",
        max_leverage="1",
        published_at=NOW - timedelta(hours=1),
        valid_until=NOW + timedelta(days=3),
        source_document="d" * 64,
    )
    return StrategyInstrument.model_validate(payload | changes)


def costs(**changes):
    payload = dict(
        version="explicit-zero-cost-test-scenario",
        entry_fee_rate="0",
        exit_fee_rate="0",
        entry_slippage_rate="0",
        stop_slippage_rate="0",
        holding_cost_rate_reserve="0",
    )
    return StrategyCostScenario.model_validate(payload | changes)


def budget(**changes):
    payload = dict(
        version="explicit-test-account-scenario",
        equity="10000",
        available_capital="10000",
        risk_fraction="0.01",
        loss_limit="100",
        remaining_portfolio_risk="500",
        remaining_asset_risk="200",
        remaining_notional="10000",
        leverage="1",
        observed_at=NOW,
        max_age_seconds=60,
        short_inventory_verified=False,
    )
    return StrategyRiskBudget.model_validate(payload | changes)


def levels(direction="long", *, terms=None, spec=None, root=None, created_at=NOW):
    return build_levels(
        root or formation(),
        terms or parameters(),
        spec or instrument(),
        direction=direction,
        created_at=created_at,
    )


def test_hand_calculated_frozen_breakout_both_directions_and_utc_boundary():
    long, short = levels(), levels("short")
    assert (
        long.trigger_price,
        long.entry_high,
        long.stop_price,
        long.first_target,
        long.final_target,
    ) == tuple(map(Decimal, ("101", "103", "98", "108", "113")))
    assert (
        short.trigger_price,
        short.entry_low,
        short.stop_price,
        short.first_target,
        short.final_target,
    ) == tuple(map(Decimal, ("89", "87", "92", "82", "77")))
    assert long.activation_open_ms == 1792512000000  # 2026-10-20T16:00Z, strictly later.
    assert long.expires_close_ms - long.activation_open_ms == 3 * 4 * 3600 * 1000
    assert long.formation_hash == short.formation_hash
    assert long.parameters_hash == short.parameters_hash
    assert long.model_dump(mode="json")["worst_entry"] == "103"
    # Ambient precision must not move levels, cutoffs or registered hashes.
    with localcontext() as context:
        context.prec = 4
        assert levels() == long


def test_left_trial_rounds_inward_and_rejects_empty_tick_zone():
    terms = parameters(family="left_trial")
    long, short = levels(terms=terms), levels("short", terms=terms)
    assert (long.entry_low, long.entry_high, long.stop_price) == (90, 92, 88)
    assert (short.entry_low, short.entry_high, short.stop_price) == (98, 100, 102)
    assert long.trigger_price is short.trigger_price is None
    with pytest.raises(ValidationError):
        levels(terms=terms, root=formation(lower="90.1", upper="90.2"))


@pytest.mark.parametrize("eligibility", ["unknown", "ineligible"])
def test_compression_does_not_pass_missing_qualification(eligibility):
    with pytest.raises(ValueError, match="not_eligible"):
        levels(
            terms=parameters(family="compression_breakout", confirmation_closes=2),
            root=formation(compression_eligibility=eligibility),
        )
    # The same price baseline does not silently require or inherit the filter.
    assert levels(root=formation(compression_eligibility=eligibility)).trigger_price == 101


def test_future_input_clock_delays_observation_and_expired_instrument_cannot_pass():
    later = NOW + timedelta(hours=5)
    value = levels(root=formation(source_known_at=later))
    assert value.activation_open_ms == 1792526400000  # 20:00Z, after 17:00Z.
    with pytest.raises(ValueError, match="expires_before_wait_window"):
        levels(spec=instrument(valid_until=NOW + timedelta(hours=6)))
    with pytest.raises(ValueError, match="scope_mismatch"):
        levels(spec=instrument(instrument_id="ETH-USDT", base_currency="ETH"))


def test_cash_quantity_risk_budget_and_notional_caps_are_independent():
    root = levels()
    result = size_research_scenario(root, instrument(), costs(), budget(), as_of=NOW)
    assert result.status == "sized" and result.quantity == 20
    assert result.reserved_loss == 100 and result.notional == 2060
    assert result.execution_authority == "none" and not result.stop_fill_guaranteed
    assert result.liquidation_evaluation == "not_evaluated"
    # Available cash is more restrictive than a large risk budget here.
    cash = size_research_scenario(
        root, instrument(), costs(), budget(available_capital="100"), as_of=NOW
    )
    assert cash.quantity == Decimal("0.97") and cash.capital_required == Decimal("99.91")
    notional = size_research_scenario(
        root, instrument(), costs(), budget(remaining_notional="51.5"), as_of=NOW
    )
    assert notional.quantity == Decimal("0.5")
    asset = size_research_scenario(
        root, instrument(), costs(), budget(remaining_asset_risk="10"), as_of=NOW
    )
    assert asset.quantity == 2 and asset.risk_budget == 10


def test_linear_contract_multiplier_leverage_and_slippage_exact_fraction_oracle():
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
    price = levels(spec=spec, root=root)
    scenario = costs(
        entry_fee_rate="0.001",
        exit_fee_rate="0.001",
        entry_slippage_rate="0.002",
        stop_slippage_rate="0.003",
        holding_cost_rate_reserve="0.004",
    )
    result = size_research_scenario(price, spec, scenario, budget(leverage="5"), as_of=NOW)
    F = Fraction
    entry = F(103) * F("1.002")
    stop = F(98) * F("0.997")
    unit_loss = (entry - stop + entry * F("0.001") + stop * F("0.001") + F(103) * F("0.004")) * F(
        "0.01"
    )
    expected = F(100) // unit_loss
    assert result.quantity == expected
    assert Fraction(result.reserved_loss) == expected * unit_loss
    assert Fraction(result.base_quantity) == expected * F("0.01")
    assert result.reserved_loss <= 100
    # Leverage must not increase a risk-limited quantity.
    higher = size_research_scenario(price, spec, scenario, budget(leverage="10"), as_of=NOW)
    assert higher.quantity == result.quantity


@pytest.mark.parametrize(
    "changes,reason",
    [
        ({"observed_at": NOW + timedelta(seconds=1)}, "risk_budget_not_known_at_cutoff"),
        ({"observed_at": NOW - timedelta(seconds=61)}, "risk_budget_stale"),
        ({"leverage": "2"}, "leverage_exceeds_instrument_limit"),
        ({"remaining_portfolio_risk": "0"}, "below_minimum_quantity"),
        ({"available_capital": "0"}, "below_minimum_quantity"),
        ({"remaining_notional": "0"}, "below_minimum_quantity"),
    ],
)
def test_blocked_does_not_publish_fictitious_zero_quantity(changes, reason):
    result = size_research_scenario(levels(), instrument(), costs(), budget(**changes), as_of=NOW)
    assert result.status == "blocked" and reason in result.blockers
    assert result.quantity is result.notional is result.reserved_loss is None


def test_missing_cost_or_budget_and_unsupported_financing_stay_unknown():
    result = size_research_scenario(levels(), instrument(), None, None, as_of=NOW)
    assert result.status == "unavailable" and len(result.blockers) == 2
    short = size_research_scenario(
        levels("short"), instrument(), costs(), budget(short_inventory_verified=True), as_of=NOW
    )
    assert (
        short.status == "blocked"
        and "spot_short_inventory_and_financing_not_modeled" in short.blockers
    )
    different = size_research_scenario(
        levels(), instrument(source_document="e" * 64), costs(), budget(), as_of=NOW
    )
    assert (
        different.status == "blocked"
        and "instrument_scope_or_document_mismatch" in different.blockers
    )


@pytest.mark.parametrize(
    "value,step",
    [
        ("1.249999999999999999999999999999999999999999999999999999999999999", "0.25"),
        ("1.25", "0.25"),
        ("-1.25000000000000000000000000000000001", "0.25"),
        ("1e160", "1e-160"),
        ("0.00001", "0.00003"),
    ],
)
def test_tick_rounding_exact_rational_boundaries(value, step):
    v, s = Decimal(value), Decimal(step)
    ratio = Fraction(v) / Fraction(s)
    floor_count = ratio.numerator // ratio.denominator
    ceil_count = -(-ratio.numerator // ratio.denominator)
    assert Fraction(_step(v, s, upward=False)) == floor_count * Fraction(s)
    assert Fraction(_step(v, s, upward=True)) == ceil_count * Fraction(s)


def test_ratio_step_does_not_round_up_quantity_at_large_exact_boundary():
    risk = Decimal("99.99999999999999999999999999999999999999999999999999999999999999")
    loss, step = Decimal("5"), Decimal("0.01")
    assert _floor_ratio_step(risk, loss, step) == Decimal("19.99")


def test_adverse_entry_slippage_cannot_escape_notional_cap():
    result = size_research_scenario(
        levels(),
        instrument(),
        costs(entry_slippage_rate="0.01"),
        budget(remaining_notional="103"),
        as_of=NOW,
    )
    assert result.quantity == Decimal("0.99")
    assert result.notional == Decimal("102.9897")
    assert result.notional <= 103
    assert result.notional_basis == "worst_entry_including_adverse_entry_slippage"


def test_minimum_notional_rejection_and_short_linear_capital_reserve():
    spec = instrument(minimum_notional="5000")
    result = size_research_scenario(levels(spec=spec), spec, costs(), budget(), as_of=NOW)
    assert result.status == "blocked" and result.blockers == ("below_minimum_notional",)
    swap = instrument(
        instrument_id="BTC-USDT-SWAP",
        product="SWAP",
        contract_type="linear",
        base_units_per_quantity="0.01",
        lot_size="1",
        minimum_quantity="1",
        max_leverage="10",
    )
    root = formation(series=dict(asset="BTC", product="SWAP", timeframe="4h"))
    price = levels("short", root=root, spec=swap)
    result = size_research_scenario(price, swap, costs(), budget(leverage="5"), as_of=NOW)
    assert result.quantity == 2000 and result.reserved_loss == 100
    assert result.capital_required == 368  # stop notional 92 * 20 base units / 5


def test_inverse_contract_and_stale_metadata_are_explicitly_blocked():
    swap = instrument(
        instrument_id="BTC-USDT-SWAP",
        product="SWAP",
        contract_type="inverse",
        base_units_per_quantity="0.01",
        max_leverage="10",
    )
    with pytest.raises(ValueError, match="inverse_formula_not_supported"):
        levels(spec=swap, root=formation(series=dict(asset="BTC", product="SWAP", timeframe="4h")))
    result = size_research_scenario(
        levels(),
        instrument(),
        costs(),
        budget(observed_at=NOW + timedelta(days=4)),
        as_of=NOW + timedelta(days=4),
    )
    assert (
        result.status == "blocked" and "instrument_metadata_not_valid_at_cutoff" in result.blockers
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("equity", 100.01),
        ("risk_fraction", True),
        ("loss_limit", "NaN"),
        ("available_capital", "Infinity"),
        ("max_age_seconds", 1.0),
    ],
)
def test_financial_boundary_rejects_float_bool_and_nonfinite(field, value):
    with pytest.raises(ValidationError):
        budget(**{field: value})


def test_venue_maximum_market_quantity_and_notional_clamp_scenario_size():
    spec = instrument(maximum_market_quantity="0.259")
    result = size_research_scenario(levels(spec=spec), spec, costs(), budget(), as_of=NOW)
    assert result.quantity == Decimal("0.25")
    spec = instrument(maximum_market_notional="51.5")
    result = size_research_scenario(levels(spec=spec), spec, costs(), budget(), as_of=NOW)
    assert result.quantity == Decimal("0.5") and result.notional == Decimal("51.5")
    spec = instrument(maximum_market_quantity=None)
    result = size_research_scenario(levels(spec=spec), spec, costs(), budget(), as_of=NOW)
    assert result.status == "unavailable" and result.quantity is None


def test_rule_inputs_are_explicit_and_timezones_required():
    with pytest.raises(ValidationError):
        parameters(first_target_r="2", final_target_r="1")
    with pytest.raises(ValidationError):
        parameters(confirmation_closes=2)
    with pytest.raises(ValidationError):
        formation(source_known_at=NOW.replace(tzinfo=None))
    with pytest.raises(ValidationError):
        instrument(valid_until=NOW - timedelta(days=1))


def test_nonterminating_leverage_reserve_stays_decimal_and_conservative():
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
    value = size_research_scenario(
        levels(spec=spec, root=root), spec, costs(), budget(leverage="3"), as_of=NOW
    )
    assert value.status == "sized" and value.quantity == 2000
    assert Fraction(value.capital_required) >= Fraction(2060, 3)
    assert Fraction(value.capital_required) - Fraction(2060, 3) < Fraction(1, 10**400)
    assert len(value.capital_required.as_tuple().digits) > 64
    assert isinstance(value.model_dump(mode="json")["capital_required"], str)
