"""Weekly contributions wait for the end of the local calendar week."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from app.schemas.etf_simulation import EtfSimulationParams
from app.services.ashare_etf_simulation import (
    ALL_HALO_CODES,
    CASHFLOW_CODE,
    NavSeries,
    run_simulation,
)


def history(start, end, *, missing=()):
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    points = [
        (day, Decimal("1") + Decimal((day - start).days) / Decimal("100"))
        for day in days
        if day.weekday() < 5 and day not in missing
    ]
    return {
        code: NavSeries(code=code, market="SZ" if code.startswith("1") else "SH", points=points)
        for code in (*ALL_HALO_CODES, CASHFLOW_CODE)
    }


def replay(nav, *, end, now):
    return run_simulation(
        nav_by_code=nav,
        from_month=date(2026, 10, 1),
        to_date=end,
        now=now,
        params=EtfSimulationParams(
            frequency="week", initial_capital=Decimal("10000"), period_amount=Decimal("700")
        ),
    )


@pytest.mark.parametrize(
    ("now", "included"),
    [
        (datetime(2026, 11, 8, 15, 59, tzinfo=UTC), False),  # Sunday 23:59 China
        (datetime(2026, 11, 8, 16, 0, tzinfo=UTC), True),  # Monday 00:00 China
    ],
)
def test_week_closes_at_monday_in_china_and_curve_keeps_latest_price(now, included):
    nav = history(date(2026, 10, 26), date(2026, 11, 6))
    result = replay(nav, end=date(2026, 11, 8), now=now)
    dates = [event["dca_date"] for event in result["events"]]
    assert "2026-10-30" in dates
    assert ("2026-11-06" in dates) is included
    assert result["series"][-1]["date"] == "2026-11-06"
    assert result["summary"]["months_simulated"] == 2
    expected = Decimal("10000") + Decimal("700") * len(dates)
    assert Decimal(result["summary"]["final_cost_value"]) == expected
    assert Decimal(result["summary"]["lump_sum_final_value"]) > 0
    if included:
        event = next(event for event in result["events"] if event["dca_date"] == "2026-11-06")
        assert Decimal(event["cashflow_cash_added"]) == Decimal("100")


def test_historical_cutoff_does_not_look_ahead_into_weekend():
    nav = history(date(2026, 10, 26), date(2026, 11, 6))
    result = replay(nav, end=date(2026, 11, 6), now=datetime(2026, 11, 9, tzinfo=UTC))
    assert "2026-11-06" not in [event["dca_date"] for event in result["events"]]
    assert result["series"][-1]["date"] == "2026-11-06"
    assert Decimal(result["series"][-1]["total_value"]) != Decimal(
        result["series"][-2]["total_value"]
    )


@pytest.mark.parametrize(
    ("missing", "expected"),
    [
        ((), "2026-01-02"),
        ((date(2026, 1, 1), date(2026, 1, 2)), "2025-12-31"),
    ],
)
def test_cross_month_week_uses_only_its_last_available_trading_day(missing, expected):
    nav = history(date(2025, 12, 22), date(2026, 1, 2), missing=missing)
    result = run_simulation(
        nav_by_code=nav,
        from_month=date(2025, 12, 1),
        to_date=date(2026, 1, 4),
        now=datetime(2026, 1, 5, tzinfo=UTC),
        params=EtfSimulationParams(frequency="week"),
    )
    dates = [event["dca_date"] for event in result["events"]]
    assert dates.count(expected) == 1
    other = "2025-12-31" if expected == "2026-01-02" else "2026-01-02"
    assert other not in dates


def test_empty_following_month_does_not_repeat_previous_months_contribution():
    nav = history(date(2026, 10, 26), date(2026, 10, 30))
    result = replay(nav, end=date(2026, 11, 8), now=datetime(2026, 11, 9, tzinfo=UTC))
    dates = [event["dca_date"] for event in result["events"]]
    assert dates == ["2026-10-30"]


def test_quarter_review_waits_until_quarters_final_week_is_known():
    nav = history(date(2026, 9, 21), date(2026, 10, 2))
    params = EtfSimulationParams(frequency="week")
    before = run_simulation(
        nav_by_code=nav,
        from_month=date(2026, 9, 1),
        to_date=date(2026, 10, 1),
        now=datetime(2026, 10, 1, tzinfo=UTC),
        params=params,
    )
    after = run_simulation(
        nav_by_code=nav,
        from_month=date(2026, 9, 1),
        to_date=date(2026, 10, 4),
        now=datetime(2026, 10, 5, tzinfo=UTC),
        params=params,
    )
    assert not any(event["rebalance_date"] for event in before["events"])
    assert any(event["rebalance_date"] == "2026-09-30" for event in after["events"])


@pytest.mark.parametrize(
    ("now", "included"),
    [
        (datetime(2026, 11, 30, 15, 59, tzinfo=UTC), False),
        (datetime(2026, 11, 30, 16, 0, tzinfo=UTC), True),
    ],
)
def test_monthly_contribution_waits_for_month_end_but_valuation_stays_current(now, included):
    nav = history(date(2026, 10, 26), date(2026, 11, 30))
    result = run_simulation(
        nav_by_code=nav,
        from_month=date(2026, 10, 1),
        to_date=date(2026, 11, 30),
        now=now,
        params=EtfSimulationParams(frequency="month", period_amount=Decimal("700")),
    )
    dates = [event["dca_date"] for event in result["events"]]
    assert dates.count("2026-10-30") == 1
    assert ("2026-11-30" in dates) is included
    assert result["series"][-1]["date"] == "2026-11-30"
    assert result["summary"]["months_simulated"] == 2
    assert Decimal(result["summary"]["final_cost_value"]) == Decimal("100000") + Decimal(
        "700"
    ) * len(dates)
