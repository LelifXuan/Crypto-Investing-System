"""Economic checks for the strategy's cash-flow-adjusted drawdown."""

from datetime import UTC, date, datetime
from decimal import Decimal

from app.schemas.etf_simulation import EtfSimulationParams
from app.services.ashare_etf_simulation import SIM_CODES, NavSeries, run_simulation

DAYS = (
    date(2025, 3, 3),
    date(2025, 3, 4),
    date(2025, 3, 5),
    date(2025, 3, 6),
    date(2025, 3, 7),
    date(2025, 3, 10),
)


def _simulation(*, prices=None, missing=None, **overrides):
    prices = prices or {}
    missing = missing or set()
    nav = {
        code: NavSeries(
            code,
            "SZ",
            [(day, prices.get(day, 1.0)) for day in DAYS if (code, day) not in missing],
        )
        for code in SIM_CODES
    }
    params = {
        "initial_capital": Decimal("7000"),
        "period_amount": Decimal("7000"),
        "frequency": "week",
        "lot_size": 1,
        "commission_rate": Decimal("0"),
        "min_commission": Decimal("0"),
        "slippage_rate": Decimal("0"),
    }
    params.update(overrides)
    return run_simulation(
        nav_by_code=nav,
        from_month=date(2025, 3, 1),
        to_date=DAYS[-1],
        now=datetime(2025, 3, 11, tzinfo=UTC),
        params=EtfSimulationParams(**params),
    )


def test_contribution_does_not_hide_loss_and_actual_account_value_stays_intact():
    result = _simulation(prices={date(2025, 3, 7): 0.5})
    summary = result["summary"]
    funding_point = next(p for p in result["series"] if p["date"] == "2025-03-07")

    # 7,000 -> 3,500 before the 7,000 contribution -> 10,500 afterwards.
    assert Decimal(funding_point["total_value"]) == Decimal("10500")
    assert Decimal(funding_point["cost_value"]) == Decimal("14000")
    assert Decimal(summary["final_cost_value"]) == Decimal("14000")
    assert Decimal(summary["max_drawdown_pct"]) == Decimal("-0.5")
    assert result["meta"]["drawdown_status"] == "complete"


def test_daily_drawdown_sees_a_dip_between_weekly_snapshots():
    result = _simulation(prices={date(2025, 3, 5): 0.5})
    assert "2025-03-05" not in {p["date"] for p in result["series"]}
    assert Decimal(result["summary"]["max_drawdown_pct"]) == Decimal("-0.5")
    assert result["meta"]["drawdown_observed_days"] == len(DAYS)


def test_initial_order_cost_is_included_in_net_value_drawdown():
    result = _simulation(period_amount=Decimal("0"), min_commission=Decimal("5"))
    anchor = Decimal(result["series"][0]["total_value"])
    assert anchor < Decimal("7000")
    assert Decimal(result["summary"]["max_drawdown_pct"]) == (anchor - Decimal("7000")) / Decimal(
        "7000"
    )


def test_missing_daily_price_is_labeled_as_incomplete_drawdown_coverage():
    result = _simulation(missing={("159201", date(2025, 3, 5))})
    assert result["meta"]["drawdown_status"] == "partial"
    assert result["meta"]["drawdown_missing_dates"] == ["2025-03-05"]
    assert result["meta"]["drawdown_observed_days"] == len(DAYS) - 1


def test_missing_held_price_on_contribution_date_makes_drawdown_unavailable():
    result = _simulation(missing={("159201", date(2025, 3, 7))})
    assert result["series"]
    assert result["meta"]["drawdown_status"] == "unavailable"
    assert result["meta"]["drawdown_missing_dates"] == ["2025-03-07"]
    assert result["summary"]["max_drawdown_pct"] is None
