"""ETF execution money contract: Decimal boundaries, conservation, fixed-point JSON.

Covers the execution-optimizer migration checklist
(docs/tech-debt-execution-20261030.md last limitation): commission 万2.5 /
最低5 and slippage 千1 rounding boundaries, whole-lot (整手) share boundaries,
money conservation (金额守恒) on a complete plan replay including the
cashflow contribution leg, fixed-point decimal JSON text for every money
field (no scientific notation), and old-interface compatibility (JSON
numeric literals, legacy 7-ETF shape).
"""

from __future__ import annotations

import re
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.api.dependencies import get_db_session
from app.api.v1.endpoints import ashare_etf
from app.main import create_app
from app.schemas.etf_equity_curve import EtfEquityCurveResponse
from app.schemas.etf_simulation import EtfSimulationEvent, EtfSimulationPoint
from app.services.ashare_etf_costs import estimate_order
from app.services.ashare_etf_rebalance import (
    ETFPosition,
    PlanMode,
    RebalanceConfig,
    _candidate_buy_sizes,
    normalize_halo_target_weights,
    optimize_etf_rebalance,
)

# Fixed-point decimal text: optional sign, digits, optional fraction.
# Never scientific notation ("1E-7") — old callers cannot parse that.
FIXED_POINT_RE = re.compile(r"^[+-]?\d+(\.\d+)?$")

# 万2.5 commission rate, 最低5 floor, 千1 one-side slippage — the execution
# cost-model defaults the replay re-computes against.
FEE_RATE = Decimal("0.00025")
MIN_FEE = Decimal("5")
SLIP_RATE = Decimal("0.001")


def _client() -> TestClient:
    app = create_app(enable_lifespan=False)

    async def no_database():
        yield None

    app.dependency_overrides[get_db_session] = no_database
    return TestClient(app)


def _replay_positions() -> list[dict]:
    # 512400 is deliberately overweight so the quarterly replay sells.
    return [
        {"symbol": "563010.SH", "shares": 1800, "cost_price": "2.124", "current_price": "2.356"},
        {"symbol": "512660.SH", "shares": 1400, "cost_price": "0.777", "current_price": "1.646"},
        {"symbol": "516950.SH", "shares": 1300, "cost_price": "0.932", "current_price": "2.489"},
        {"symbol": "512400.SH", "shares": 10000, "cost_price": "1.423", "current_price": "1.550"},
        {"symbol": "159930.SZ", "shares": 1200, "cost_price": "0.789", "current_price": "1.900"},
        {"symbol": "561560.SH", "shares": 600, "cost_price": "1.825", "current_price": "2.326"},
    ]


# ---------------------------------------------------------------------------
# 1. Fee / slippage rounding boundaries (万2.5 / 最低5 / 千1)
# ---------------------------------------------------------------------------


def test_commission_floor_and_rate_boundary():
    """最低5 floor vs 万2.5 rate: the crossover is exactly notional 20,000.

    ``max(notional × rate, min_commission)`` is taken BEFORE cent rounding,
    so the floor governs every order whose rate fee lands at or below 5.00.
    """
    cases = [
        # (shares, price, expected commission)
        (200, Decimal("100.00"), Decimal("5.00")),  # rate fee exactly 5.00
        (200, Decimal("99.50"), Decimal("5.00")),  # rate 4.975 → floor wins
        (200, Decimal("100.10"), Decimal("5.00")),  # rate 5.005 → tie → 5.00
        (200, Decimal("103.00"), Decimal("5.15")),  # rate 5.15 → floor loses
    ]
    for shares, price, expected in cases:
        gross, commission, slippage, settlement = estimate_order(
            shares, price, FEE_RATE, MIN_FEE, SLIP_RATE, side="BUY"
        )
        assert gross == (price * shares).quantize(Decimal("0.01"))
        assert commission == expected
        # BUY settlement identity: gross + commission + slippage.
        assert settlement == gross + commission + slippage


def test_commission_and_slippage_round_half_even_to_cents():
    """Exact half-cent ties round half-EVEN — the settlement rule the
    displayed estimates must reproduce (舍入规则)."""
    # Commission: notional 20,020 → raw 5.005 → tie → 5.00 (even);
    # notional 20,060 → raw 5.015 → tie → 5.02 (odd rounds up to even).
    _, commission, _, _ = estimate_order(
        1, Decimal("20020.00"), FEE_RATE, MIN_FEE, Decimal("0"), side="BUY"
    )
    assert commission == Decimal("5.00")
    _, commission, _, _ = estimate_order(
        1, Decimal("20060.00"), FEE_RATE, MIN_FEE, Decimal("0"), side="BUY"
    )
    assert commission == Decimal("5.02")
    # Slippage 千1: notional 20,005 → raw 20.005 → tie → 20.00;
    # notional 20,015 → raw 20.015 → tie → 20.02.
    _, _, slippage, _ = estimate_order(
        1, Decimal("20005.00"), Decimal("0"), Decimal("0"), SLIP_RATE, side="BUY"
    )
    assert slippage == Decimal("20.00")
    _, _, slippage, _ = estimate_order(
        1, Decimal("20015.00"), Decimal("0"), Decimal("0"), SLIP_RATE, side="BUY"
    )
    assert slippage == Decimal("20.02")


def test_sell_settlement_is_never_negative():
    gross, commission, slippage, settlement = estimate_order(
        100, Decimal("1.00"), Decimal("1"), Decimal("5"), Decimal("0"), side="SELL"
    )
    assert gross == Decimal("100.00")
    assert commission == Decimal("100.00")
    assert settlement == Decimal("0.00")


# ---------------------------------------------------------------------------
# 2. Whole-lot (整手) and min-trade boundaries
# ---------------------------------------------------------------------------


def test_candidate_sizes_are_whole_lots_and_respect_min_trade_amount():
    items = [ETFPosition("563010.SH", 0, Decimal("1"), Decimal("1.00"))]
    weights = normalize_halo_target_weights(None)
    # 1 lot settles at 100.00 gross + 5.00 floor commission = 105.00.
    config_at = RebalanceConfig(
        mode=PlanMode.MONTHLY_DCA,
        cash_to_invest=Decimal("100000"),
        min_trade_amount=Decimal("105.00"),
        min_fee=MIN_FEE,
        fee_rate=Decimal("0"),
        slippage_rate=Decimal("0"),
    )
    sizes = _candidate_buy_sizes(
        items[0], {"563010.SH": 0}, Decimal("100000"), items, config_at, weights
    )
    assert 100 in sizes  # exactly at the threshold → allowed
    assert all(size % config_at.lot_size == 0 for size in sizes)

    config_above = RebalanceConfig(
        mode=PlanMode.MONTHLY_DCA,
        cash_to_invest=Decimal("100000"),
        min_trade_amount=Decimal("105.01"),
        min_fee=MIN_FEE,
        fee_rate=Decimal("0"),
        slippage_rate=Decimal("0"),
    )
    sizes = _candidate_buy_sizes(
        items[0], {"563010.SH": 0}, Decimal("100000"), items, config_above, weights
    )
    assert 100 not in sizes  # one cent above → the 1-lot order is suppressed


def test_plan_orders_are_whole_lots_for_custom_lot_size():
    positions = [
        ETFPosition(
            item["symbol"],
            item["shares"],
            Decimal(item["cost_price"]),
            Decimal(item["current_price"]),
        )
        for item in _replay_positions()
    ]
    config = RebalanceConfig(
        mode=PlanMode.MONTHLY_DCA,
        cash_to_invest=Decimal("5000.00"),
        lot_size=200,
        min_fee=MIN_FEE,
        fee_rate=FEE_RATE,
        slippage_rate=SLIP_RATE,
    )
    result = optimize_etf_rebalance(positions, config)
    assert result["orders"], "replay must produce at least one order"
    assert all(order["shares"] % 200 == 0 for order in result["orders"])
    assert all(row["trade_shares"] % 200 == 0 for row in result["rows"])


def test_cash_below_cheapest_lot_keeps_cash_and_notes_it():
    positions = [
        ETFPosition(
            item["symbol"],
            item["shares"],
            Decimal(item["cost_price"]),
            Decimal(item["current_price"]),
        )
        for item in _replay_positions()
    ]
    config = RebalanceConfig(mode=PlanMode.MONTHLY_DCA, cash_to_invest=Decimal("3.00"))
    result = optimize_etf_rebalance(positions, config)
    assert result["orders"] == []
    assert result["cash"]["cash_left"] == Decimal("3.00")
    assert any("剩余现金低于当前最便宜" in note for note in result["notes"])


# ---------------------------------------------------------------------------
# 3. Money conservation + full plan replay (金额守恒 + 完整计划回放)
# ---------------------------------------------------------------------------


def _assert_fixed_point(text: str) -> Decimal:
    assert isinstance(text, str), f"money field must be decimal text, got {type(text)}"
    assert FIXED_POINT_RE.match(text), f"not fixed-point decimal text: {text!r}"
    return Decimal(text)


def _assert_replay_conservation(data: dict) -> None:
    """Re-derive every settled amount from the cost model and check the
    plan-level money identities."""
    execution = data["execution_constraints"]
    lot_size = execution["lot_size"]
    # The request used exactly these cost knobs; the response echoes them.
    assert Decimal(execution["fee_rate"]) == FEE_RATE
    assert Decimal(execution["min_fee"]) == MIN_FEE
    assert Decimal(execution["slippage_rate"]) == SLIP_RATE

    contribution = data["contribution"]
    if contribution is not None:
        total = _assert_fixed_point(contribution["total"])
        halo_cash = _assert_fixed_point(contribution["halo_cash"])
        cashflow_cash = _assert_fixed_point(contribution["cashflow_cash"])
        cashflow_total = _assert_fixed_point(contribution["cashflow_estimated_total"])
        cashflow_left = _assert_fixed_point(contribution["cashflow_cash_left"])
        # Contribution leg conservation: the 6:1 split sums to the booked
        # period cash, and the cashflow leg either buys whole lots or keeps
        # the cash.
        assert total == halo_cash + cashflow_cash
        assert cashflow_cash == cashflow_total + cashflow_left
        assert contribution["cashflow_shares"] % lot_size == 0
    else:
        halo_cash = _assert_fixed_point(data["cash"]["initial_cash_to_invest"])

    cash_left = _assert_fixed_point(data["cash"]["cash_left"])
    buys = Decimal("0")
    sells = Decimal("0")
    for order in data["orders"]:
        shares = order["shares"]
        price = _assert_fixed_point(order["price"])
        amount = _assert_fixed_point(order["estimated_amount"])
        fee = _assert_fixed_point(order["fee_estimate"])
        slip = _assert_fixed_point(order["slippage_estimate"])
        assert shares % lot_size == 0
        # Per-order settlement identity: the displayed amounts ARE the
        # settled amounts re-derived from the cost model.
        expected = estimate_order(shares, price, FEE_RATE, MIN_FEE, SLIP_RATE, side=order["side"])
        assert amount == expected[3], f"{order['symbol']} settlement mismatch"
        assert fee == expected[1]
        assert slip == expected[2]
        if order["side"] == "BUY":
            buys += amount
        else:
            sells += amount
    # Plan-level conservation: every cent of HALO cash is either spent on
    # buy settlements, received from sell settlements, or still in hand.
    assert halo_cash + sells == buys + cash_left
    assert cash_left >= 0

    before = _assert_fixed_point(data["portfolio"]["before_total_value"])
    after = _assert_fixed_point(data["portfolio"]["after_total_value"])
    friction = Decimal("0")
    for row in data["rows"]:
        friction += _assert_fixed_point(row["fee_estimate"])
        friction += _assert_fixed_point(row["slippage_estimate"])
        _assert_fixed_point(row["estimated_trade_amount"])
        _assert_fixed_point(row["current_value"])
        _assert_fixed_point(row["final_value"])
        _assert_fixed_point(row["pnl_amount"])
        assert row["trade_shares"] % lot_size == 0
    # Replay prices are cent-aligned, so portfolio value changes only by
    # the settled friction: value conserved, costs accounted exactly once.
    assert after == before - friction


@pytest.mark.parametrize("mode", ["monthly_dca", "quarterly_rebalance"])
def test_full_plan_replay_conserves_money(mode):
    payload = {
        "mode": mode,
        "period_cash_to_invest": "7140.00",
        "cashflow_price": "1.010",
        "min_fee": 5,
        "fee_rate": 0.00025,
        "slippage_rate": 0.001,
        "positions": _replay_positions(),
    }
    if mode == "quarterly_rebalance":
        # The verified 2026 review window gates sells; force "review" so the
        # replay exercises the sell side of the conservation identity.
        original = ashare_etf.quarterly_review_status
        ashare_etf.quarterly_review_status = lambda *_: "review"
        try:
            with _client() as client:
                response = client.post("/api/v1/ashare-etf/rebalance/plan", json=payload)
        finally:
            ashare_etf.quarterly_review_status = original
    else:
        with _client() as client:
            response = client.post("/api/v1/ashare-etf/rebalance/plan", json=payload)
    assert response.status_code == 200
    data = response.json()
    assert data["calculation_version"] == "etf-execution-decimal-cent-v2"
    if mode == "quarterly_rebalance":
        assert any(order["side"] == "SELL" for order in data["orders"])
    else:
        assert all(order["side"] == "BUY" for order in data["orders"])
    _assert_replay_conservation(data)
    for key in ("initial_cash_to_invest", "cash_left"):
        _assert_fixed_point(data["cash"][key])
    for key in ("before_total_value", "after_total_value", "turnover_amount"):
        _assert_fixed_point(data["portfolio"][key])


# ---------------------------------------------------------------------------
# 4. Fixed-point JSON for dict/list money fields
# ---------------------------------------------------------------------------


def test_simulation_event_dict_money_fields_are_fixed_point():
    event = EtfSimulationEvent(
        date="2026-11-02",
        kind="monthly_dca",
        dca_trades={"563010.SH": Decimal("1E-7")},
        rebalance_trades={"512660.SH": Decimal("-1E-7")},
    )
    payload = event.model_dump_json()
    assert '"0.0000001"' in payload
    assert '"-0.0000001"' in payload
    assert "E-7" not in payload
    # Old callers keep sending JSON numeric literals — still accepted.
    validated = EtfSimulationEvent.model_validate(
        {
            "date": "2026-11-02",
            "kind": "monthly_dca",
            "dca_trades": {"563010.SH": 12.5},
            "rebalance_trades": {"512660.SH": -3.25},
        }
    )
    assert validated.dca_trades["563010.SH"] == Decimal("12.5")
    assert validated.rebalance_trades["512660.SH"] == Decimal("-3.25")


def test_simulation_point_per_symbol_value_is_fixed_point():
    point = EtfSimulationPoint(
        date="2026-11-02",
        total_value=Decimal("1E-7"),
        cost_value=Decimal("1000.00"),
        cash_value=Decimal("0.00"),
        per_symbol_shares={"563010.SH": 100},
        per_symbol_value={"563010.SH": Decimal("1E-7")},
    )
    payload = point.model_dump_json()
    assert payload.count('"0.0000001"') == 2
    assert "E-7" not in payload


def test_equity_curve_series_money_fields_are_fixed_point():
    response = EtfEquityCurveResponse.model_validate(
        {
            "from_date": "2026-11-02",
            "to_date": "2026-11-02",
            "labels": ["2026-11-02"],
            "total_value": [1.5, "2.350"],
            "per_symbol": {"563010.SH": [0.25, None]},
            "summary": {
                "current_total_value": "1.5",
                "starting_total_value": "1.5",
                "peak_total_value": "1.5",
                "trough_total_value": "1.5",
                "max_drawdown_pct": "0",
                "total_return_pct": "0",
                "cumulative_cost": "1.5",
                "days_observed": 1,
            },
            "meta": {"coverage_start": "2026-11-02", "coverage_end": "2026-11-02"},
        }
    )
    payload = response.model_dump_json()
    assert '"2.350"' in payload  # input scale survives the round-trip
    assert '"0.25"' in payload
    assert response.per_symbol["563010.SH"] == [Decimal("0.25"), None]
    assert "null]" in payload  # gaps stay JSON null, not "null" text
    assert "E-7" not in payload
    assert response.total_value[0] == Decimal("1.5")


# ---------------------------------------------------------------------------
# 5. Old-interface compatibility (接口兼容)
# ---------------------------------------------------------------------------


def test_request_accepts_numeric_literals_and_custom_weights():
    payload = {
        "mode": "monthly_dca",
        "halo_cash_to_invest": 5000.0,  # JSON number, not string
        "min_fee": 5,
        "fee_rate": 0.00025,
        "slippage_rate": 0.001,
        "halo_target_weights": {
            "563010.SH": 1.2,
            "512660.SH": 1.6,
            "516950.SH": 1.7,
            "512400.SH": 1.7,
            "159930.SZ": 1.8,
            "561560.SH": 2.0,
        },
        "halo_positions": _replay_positions(),
    }
    with _client() as client:
        response = client.post("/api/v1/ashare-etf/rebalance/plan", json=payload)
    assert response.status_code == 200
    data = response.json()
    _assert_replay_conservation(data)
    # Custom weights are rescaled in Decimal to sum exactly 1, then shown
    # as dimensionless display floats.
    assert abs(sum(data["target_weights"].values()) - 1.0) < 1e-6


def test_legacy_seven_etf_shape_still_plans_and_excludes_cashflow():
    legacy_positions = [
        {
            "symbol": item["symbol"],
            "shares": item["shares"],
            "cost_price": item["cost_price"],
            "current_price": item["current_price"],
        }
        for item in _replay_positions()
    ]
    legacy_positions.append(
        {"symbol": "159201.SZ", "shares": 100, "cost_price": "1.00", "current_price": "1.010"}
    )
    payload = {
        "mode": "monthly_dca",
        "cash_to_invest": 714.0,  # legacy field = HALO-only cash
        "positions": legacy_positions,
    }
    with _client() as client:
        response = client.post("/api/v1/ashare-etf/rebalance/plan", json=payload)
    assert response.status_code == 200
    data = response.json()
    assert any(w["code"] == "cashflow_excluded_from_halo_rotation" for w in data["warnings"])
    assert all(order["symbol"] != "159201.SZ" for order in data["orders"])
    assert data["contribution"] is None
    assert data["calculation_version"] == "etf-execution-decimal-cent-v2"
    _assert_replay_conservation(data)
