"""Owner arrangement predicates, independent price position and retained v2 policy."""

from decimal import Decimal, localcontext

import pytest
from test_research_chart import snapshot as price_snapshot
from test_research_price import candle, history

from app.schemas.research_price import ResearchPriceAnalysis
from app.schemas.research_technical import ResearchTrendSystems
from app.services.research_price import analyze_history
from app.services.research_technical import trend_systems


def snapshot(source):
    return price_snapshot(source, formula_version="crypto-price-v2")


def source(count, reverse=False, pullback=False):
    def value(p):
        return Decimal(800) - p if reverse else p

    rows = [candle(i, price=str(value(Decimal(100) + Decimal(i) / 10))) for i in range(count)]
    if pullback:
        rows[-1] = candle(count - 1, price=str(value(Decimal(100) + Decimal(count) / 10 - 6)))
    return history(rows)


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("count", [676, 1000, 3000])
def test_complete_periods_observe_arrangement_while_seed_stays_diagnostic(count, reverse):
    analysis = snapshot(source(count, reverse)).analysis
    original = analysis.model_dump_json()
    new = trend_systems(analysis)
    old = trend_systems(analysis, version="ema-vegas-confirmation-v2")
    direction = "bearish_alignment" if reverse else "bullish_alignment"
    assert new.formula_version == "ema-vegas-arrangement-v3"
    assert new.ema_direction == new.vegas_direction == new.combined_direction == direction
    assert new.confirmed and new.ema_maturity == new.vegas_maturity == "ready"
    assert new.confirmation_basis == "period_complete_arrangement"
    assert new.seed_diagnostics.vegas.status == "sensitive"
    assert new.seed_diagnostics.vegas.max_weight > new.seed_diagnostics.vegas.tolerance
    assert new.seed_diagnostics.vegas.decision_use == "initial_value_diagnostic_only"
    assert old.vegas_maturity == "warming" and not old.confirmed
    assert analysis.ema["676"].status == "warming" and analysis.model_dump_json() == original


@pytest.mark.parametrize("reverse", [False, True])
def test_675_bars_cannot_supply_a_676_period_tunnel(reverse):
    new = trend_systems(snapshot(source(675, reverse)).analysis)
    assert new.ema_maturity == "ready" and new.vegas_maturity == "immature"
    assert new.vegas_direction == new.combined_direction == "unavailable" and not new.confirmed
    assert new.seed_diagnostics.vegas.status == "unavailable"


@pytest.mark.parametrize("reverse", [False, True])
def test_price_pullback_does_not_rename_two_ordered_families_as_entanglement(reverse):
    analysis = snapshot(source(4800, reverse, pullback=True)).analysis
    old = trend_systems(analysis, version="ema-vegas-confirmation-v2")
    new = trend_systems(analysis)
    direction = "bearish_alignment" if reverse else "bullish_alignment"
    assert old.ema_direction == old.vegas_direction == direction
    assert old.combined_direction == "mixed" and not old.confirmed
    assert new.combined_direction == direction and new.confirmed
    assert new.price_vs_ema30 == ("above" if reverse else "below")
    assert new.seed_diagnostics.vegas.status == "converged"


def test_price_relation_uses_exact_decimal_equality_and_does_not_change_direction():
    analysis = snapshot(source(1000)).analysis
    reference = analysis.ema["30"].value
    assert trend_systems(analysis.model_copy(update={"close": reference})).price_vs_ema30 == "at"
    with localcontext() as ctx:
        ctx.prec = 80
        below = reference - Decimal("0.00000000000000000000000000000000000001")
    result = trend_systems(analysis.model_copy(update={"close": below}))
    assert result.price_vs_ema30 == "below" and result.combined_direction == "bullish_alignment"


def test_gap_blocks_joint_confirmation_without_fabricating_different_array_order():
    analysis = snapshot(source(1000)).analysis.model_copy(
        update={"quality": "gapped", "gaps": ({"from": 1, "to": 2},)}
    )
    value = trend_systems(analysis)
    assert value.combined_direction == "bullish_alignment" and not value.confirmed
    assert value.history_contiguous is False


def test_v3_contract_rejects_hidden_price_gate_or_missing_basis():
    value = trend_systems(snapshot(source(1000)).analysis).model_dump()
    for patch in (
        {"combined_direction": "mixed"},
        {"confirmation_basis": None},
        {"confirmed": False},
    ):
        with pytest.raises(ValueError, match="research_arrangement_v3"):
            ResearchTrendSystems.model_validate({**value, **patch})


def test_price_v1_stays_on_its_original_projection_and_versions_are_explicit():
    old = ResearchPriceAnalysis.model_validate(
        analyze_history(source(1000), formula_version="crypto-price-v1")
    )
    value = trend_systems(old)
    assert value.formula_version == "ema-vegas-confirmation-v1" and value.ema_periods == (
        30,
        60,
        120,
    )
    assert not value.confirmed and value.vegas_maturity == "warming"
    with pytest.raises(ValueError, match="research_system_projection_version_invalid"):
        trend_systems(old, version="ema-vegas-arrangement-v3")
    with pytest.raises(ValueError, match="research_system_projection_version_invalid"):
        trend_systems(snapshot(source(1000)).analysis, version="future")
