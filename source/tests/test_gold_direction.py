"""黄金市场方向合成（gold_direction）单元测试。

覆盖:
- 三驱动投票 → LONG / SHORT / NEUTRAL 判定
- 输入不足 → direction=None（如实降级，不编造方向）
- %B 超买/超卖、流动性冲击 → 置信度封顶
- build_dip_confirmation_checks 与 _gold_confirmations_passed 阈值同源
  （两处漂移会让方向卡清单与 dip_add 状态互相矛盾）
"""

from __future__ import annotations

from app.api.v1.endpoints.gold import _gold_confirmations_passed
from app.services.gold_direction import (
    build_dip_confirmation_checks,
    build_gold_market_direction,
)


def _bull_inputs() -> dict:
    return {
        "market_state": {"price": 2100.0, "sma_50": 2050.0, "sma_200": 1980.0},
        "tech": {"rsi_14": 62.0, "ema20_distance": 0.012, "boll_pct_b": 0.55},
        "derivatives": {"oi_change_4w": 0.05, "funding_rate": 0.0001},
    }


def _bear_inputs() -> dict:
    return {
        "market_state": {"price": 1900.0, "sma_50": 1960.0, "sma_200": 2020.0},
        "tech": {"rsi_14": 33.0, "ema20_distance": -0.03, "boll_pct_b": 0.4},
        "derivatives": {"oi_change_4w": -0.04, "funding_rate": -0.00002},
    }


class TestMarketDirection:
    def test_full_bull_stack_is_long_high_confidence(self):
        result = build_gold_market_direction(**_bull_inputs(), liquidity_shock=False)
        assert result["direction"] == "LONG"
        assert result["label"] == "偏多"
        assert result["confidence"] == "high"
        assert result["score"] == 3
        assert "TREND_BULLISH_MA_STACK" in result["reason_codes"]

    def test_full_bear_stack_is_short_high_confidence(self):
        result = build_gold_market_direction(**_bear_inputs(), liquidity_shock=False)
        assert result["direction"] == "SHORT"
        assert result["label"] == "偏空"
        assert result["confidence"] == "high"
        assert result["score"] == -3

    def test_mixed_drivers_is_neutral_watch(self):
        inputs = _bull_inputs()
        inputs["tech"] = {"rsi_14": 30.0, "ema20_distance": -0.04, "boll_pct_b": 0.5}
        result = build_gold_market_direction(**inputs, liquidity_shock=False)
        assert result["direction"] == "NEUTRAL"
        assert result["label"] == "中性观望"
        votes = [driver["vote"] for driver in result["drivers"]]
        assert "bull" in votes and "bear" in votes

    def test_no_data_returns_none_direction_not_fabricated(self):
        result = build_gold_market_direction(
            market_state={}, tech={}, derivatives={}, liquidity_shock=False
        )
        assert result["direction"] is None
        assert result["label"] is None
        assert result["missing"], "missing inputs must be disclosed"
        assert result["drivers"][-1]["vote"] == "missing"

    def test_trend_without_ma200_does_not_vote(self):
        inputs = _bull_inputs()
        inputs["market_state"] = {"price": 2100.0, "sma_50": 2050.0, "sma_200": None}
        result = build_gold_market_direction(**inputs, liquidity_shock=False)
        trend = result["drivers"][0]
        assert trend["vote"] == "missing"
        # 动量 + 衍生品两票同向仍可给方向，但趋势缺失必须披露。
        assert result["direction"] == "LONG"
        assert "MA200" in result["missing"]

    def test_overbought_boll_caps_long_confidence(self):
        inputs = _bull_inputs()
        inputs["tech"]["boll_pct_b"] = 0.9
        result = build_gold_market_direction(**inputs, liquidity_shock=False)
        assert result["direction"] == "LONG"
        assert result["confidence"] == "medium"
        assert "BOLL_OVERBOUGHT" in result["reason_codes"]
        assert any("超买" in note for note in result["notes"])

    def test_oversold_boll_caps_short_confidence(self):
        inputs = _bear_inputs()
        inputs["tech"]["boll_pct_b"] = 0.1
        result = build_gold_market_direction(**inputs, liquidity_shock=False)
        assert result["direction"] == "SHORT"
        assert result["confidence"] == "medium"
        assert "BOLL_OVERSOLD" in result["reason_codes"]

    def test_liquidity_shock_downgrades_confidence(self):
        result = build_gold_market_direction(**_bull_inputs(), liquidity_shock=True)
        assert result["confidence"] == "medium"
        assert "LIQUIDITY_SHOCK_RISK" in result["reason_codes"]

    def test_two_bull_votes_reach_long_medium(self):
        inputs = _bull_inputs()
        inputs["derivatives"] = {"oi_change_4w": -0.01, "funding_rate": 0.0001}
        result = build_gold_market_direction(**inputs, liquidity_shock=False)
        assert result["direction"] == "LONG"
        assert result["score"] == 2
        assert result["confidence"] == "medium"


class TestDipConfirmationChecks:
    def test_all_five_pass_at_deep_dip_values(self):
        tech = {
            "rsi_14": 32.0,
            "boll_pct_b": 0.1,
            "ema20_distance": -0.03,
            "cci_20": -110.0,
        }
        market_state = {"volume_zscore": 2.2}
        checks = build_dip_confirmation_checks(market_state=market_state, tech=tech)
        assert [check["passed"] for check in checks] == [True] * 5
        # 阈值同源守卫：清单全过时，dip_add 状态机用的计数必须同为 5。
        assert _gold_confirmations_passed(market_state, tech) == 5

    def test_missing_values_render_as_insufficient(self):
        checks = build_dip_confirmation_checks(market_state={}, tech={})
        assert len(checks) == 5
        assert all(check["current"] is None for check in checks)
        assert all(not check["passed"] for check in checks)
        assert all(check["display"] == "数据积累中" for check in checks)

    def test_zero_observations_and_missing_are_distinct_in_the_decision_gate(self):
        tech = {"rsi_14": 0, "boll_pct_b": 0, "ema20_distance": 0, "cci_20": 0}
        checks = build_dip_confirmation_checks(market_state={"volume_zscore": 0}, tech=tech)
        assert [check["current"] for check in checks] == [0, 0, 0, 0, 0]
        assert [check["passed"] for check in checks] == [True, True, False, False, False]
        assert _gold_confirmations_passed({"volume_zscore": 0}, tech) == 2
        missing = build_dip_confirmation_checks(market_state={}, tech={})
        assert all(check["passed"] is None for check in missing)

    def test_partial_pass_matches_counting_helper(self):
        tech = {"rsi_14": 35.0, "boll_pct_b": 0.4, "ema20_distance": -0.03, "cci_20": -50.0}
        market_state = {"volume_zscore": 0.5}
        checks = build_dip_confirmation_checks(market_state=market_state, tech=tech)
        assert sum(1 for check in checks if check["passed"]) == _gold_confirmations_passed(
            market_state, tech
        )
