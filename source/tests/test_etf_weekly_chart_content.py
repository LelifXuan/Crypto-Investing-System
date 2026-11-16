"""Weekly chart observations must use the latest available value in each week."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from app.schemas.etf_simulation import EtfSimulationParams
from app.services.ashare_etf_simulation import SIM_CODES, NavSeries, run_simulation


def test_weekly_chart_retains_latest_snapshot_after_month_boundary():
    first, last = date(2025, 3, 3), date(2025, 4, 11)
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    points = [
        (day, Decimal("1.000") + Decimal(i) / 10000)
        for i, day in enumerate(days)
        if day.weekday() < 5
    ]
    nav = {
        code: NavSeries(code=code, market="SZ" if code.startswith("1") else "SH", points=points)
        for code in SIM_CODES
    }
    result = run_simulation(
        nav_by_code=nav,
        from_month=date(2025, 3, 1),
        to_date=last,
        params=EtfSimulationParams(frequency="week"),
    )

    def week(day):
        return date.fromisoformat(day).isocalendar()[:2]

    weekly = {week(item["date"]): item for item in result["weekly_series"]}
    source = {}
    for item in result["series"]:
        source[week(item["date"])] = item
    assert "2025-03-07" in result["weeks"]
    assert "2025-04-04" in result["weeks"]
    assert "2025-03-28" in result["weeks"]
    assert weekly.keys() == source.keys()
    for key, item in weekly.items():
        assert item == source[key]
    assert result["weeks"] == [item["date"] for item in result["weekly_series"]]


@pytest.mark.parametrize(
    "offset,review_day", [(3, "2025-04-04"), (4, "2025-04-07"), (5, "2025-04-08")]
)
def test_delayed_review_is_applied_after_intervening_contributions(offset, review_day):
    first, last = date(2025, 3, 3), date(2025, 4, 11)
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    days = [day for day in days if day.weekday() < 5 and day != date(2025, 4, 2)]

    def history(cutoff):
        return {
            code: NavSeries(
                code=code,
                market="SZ" if code.startswith("1") else "SH",
                points=[
                    (
                        day,
                        Decimal("2")
                        if code == "563010" and day >= date(2025, 4, 8)
                        else Decimal("1"),
                    )
                    for day in days
                    if day <= cutoff
                ],
            )
            for code in SIM_CODES
        }

    params = EtfSimulationParams(frequency="week", rebalance_offset_days=offset)
    now = datetime(2025, 4, 14, tzinfo=UTC)
    early = run_simulation(
        nav_by_code=history(date(2025, 4, 4)),
        from_month=date(2025, 3, 1),
        to_date=date(2025, 4, 6),
        params=params,
        now=now,
    )
    full = run_simulation(
        nav_by_code=history(last),
        from_month=date(2025, 3, 1),
        to_date=date(2025, 4, 13),
        params=params,
        now=now,
    )
    early_point = next(point for point in early["series"] if point["date"] == "2025-04-04")
    full_point = next(point for point in full["series"] if point["date"] == "2025-04-04")
    for key in ("per_symbol_shares", "cash_value", "cost_value", "total_value"):
        assert full_point[key] == early_point[key]
    assert any(event["dca_date"] == "2025-04-04" for event in full["events"])
    review = next(event for event in full["events"] if event["rebalance_date"] == review_day)
    funding = next(event for event in early["events"] if event["dca_date"] == review["dca_date"])
    assert Decimal(review["friction_cost"]) >= Decimal(funding["friction_cost"])
    if review_day > "2025-04-04" and review["kind"] in {"quarterly_rebalance", "quarterly_topup"}:
        assert Decimal(review["friction_cost"]) > Decimal(funding["friction_cost"])
    assert [point["date"] for point in full["series"]] == sorted(
        point["date"] for point in full["series"]
    )


def test_latest_history_gap_does_not_value_existing_holdings_at_zero():
    first, last = date(2025, 3, 3), date(2025, 3, 14)
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    nav = {
        code: NavSeries(
            code=code,
            market="SZ" if code.startswith("1") else "SH",
            points=[
                (day, Decimal("1"))
                for day in days
                if day.weekday() < 5 and (day < last or code == "563010")
            ],
        )
        for code in SIM_CODES
    }
    result = run_simulation(
        nav_by_code=nav,
        from_month=first,
        to_date=last,
        params=EtfSimulationParams(frequency="week"),
    )
    assert result["series"][-1]["date"] == "2025-03-13"
    assert result["meta"]["coverage_end"] == "2025-03-13"
    assert result["meta"]["source_status"] == "stale"
    assert any("历史行情未同步" in warning for warning in result["warnings"])
    for code, shares in result["series"][-1]["per_symbol_shares"].items():
        if shares:
            assert Decimal(result["series"][-1]["per_symbol_value"][code]) > 0


def test_missing_held_symbol_price_inside_history_is_not_fabricated_as_zero():
    first, last = date(2025, 3, 3), date(2025, 3, 14)
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    nav = {
        code: NavSeries(
            code=code,
            market="SZ" if code.startswith("1") else "SH",
            points=[
                (day, Decimal("1"))
                for day in days
                if day.weekday() < 5 and not (code == "563010" and day == date(2025, 3, 7))
            ],
        )
        for code in SIM_CODES
    }
    with pytest.raises(ValueError, match="持仓价格缺失"):
        run_simulation(
            nav_by_code=nav,
            from_month=first,
            to_date=last,
            params=EtfSimulationParams(frequency="week"),
        )
