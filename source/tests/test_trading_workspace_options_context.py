"""交易工作区期权背景守卫（W3-B / P07.3，验收矩阵 G-A09）。

覆盖算法合同 §12（A09）的每一条硬约束，每个反例都以"不得伪造"为断言方向：

1. **单位换算**：合约张数必须经 ``contract_value × contract_multiplier``；缺乘数不默认 1；
   证据冲突置缺；IV percent/fraction 显式声明换算。
2. **期限两侧不足**：目标期限只能被真实期限夹住时插值；单侧/超出两端一律
   ``extrapolated=False`` 且 ``value=None``，并显示真实期限（不外推成 30D/90D）。
3. **缺一侧 OI**：call 完整、put 缺项时 call 有值、put 单列缺失原因，总 OI 为 None。
4. **零 OI**：真实 ``0`` 不是缺失；全零时 Max Pain 明确 ``zero_oi``。
5. **Delta 未知**：``delta_basis="unknown"`` 或 put 侧带正 Delta ⇒ RR25 缺失、无方向结论。
6. **延迟 OI 与新报价混合**：Deribit OI 文档延迟 8 小时 ⇒ ``oi_realtime_eligible=False``、
   ``intraday_change="unavailable"``；OI 时钟与报价时钟分别记录。
7. **IV 转比例后计算**：percent 声明（``60``）与 fraction 声明（``0.6``）得到同一结果。
8. **Max Pain 不作目标**：``role="auxiliary_statistic"``、``used_as_target=False``，
   且 dealer Gamma / 对冲方向恒为未知。
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.services.trading_workspace.options_context import (
    DEFAULT_DELTA_TOLERANCE,
    OI_PUBLICATION_DELAY_SECONDS,
    OPTIONS_CONTEXT_VERSION,
    RR25_CONVENTION,
    VIEW_TERM_FOCUS,
    OptionLeg,
    OptionsContextError,
    OptionsSnapshot,
    build_options_context,
    legs_from_chain,
    snapshot_from_dashboard,
)

AS_OF = datetime(2026, 11, 16, 8, 0, tzinfo=timezone.utc)
SPOT = Decimal("60000")
STRIKES = (Decimal("55000"), Decimal("60000"), Decimal("65000"))


# ---------------------------------------------------------------------------
# fixture 构造
# ---------------------------------------------------------------------------


def _legs(
    expiry: str,
    *,
    iv: float | None = 0.60,
    delta: float | None = 0.25,
    oi: Decimal | None = Decimal("100"),
    oi_unit: str = "coin",
    call_oi: Decimal | None | object = ...,
    put_oi: Decimal | None | object = ...,
    contract_value: Decimal | None = None,
    contract_multiplier: Decimal | None = None,
    evidence: Decimal | None = None,
    quote_at: datetime | None = None,
    oi_at: datetime | None = None,
    provider: str = "deribit",
    currency: str = "USD",
) -> list[OptionLeg]:
    """构造一个到期日的三档行权价双边链；``call_oi``/``put_oi`` 可逐侧覆盖。"""
    legs: list[OptionLeg] = []
    for strike in STRIKES:
        for side in ("call", "put"):
            side_oi = call_oi if side == "call" else put_oi
            value = oi if side_oi is ... else side_oi
            side_delta = delta if side == "call" else (-delta if delta is not None else None)
            legs.append(
                OptionLeg(
                    expiry=expiry,
                    strike=strike,
                    option_type=side,
                    iv=iv,
                    delta=side_delta,
                    open_interest=value,
                    oi_unit=oi_unit,
                    contract_value=contract_value,
                    contract_multiplier=contract_multiplier,
                    oi_coin_evidence=evidence,
                    quote_at=quote_at,
                    oi_at=oi_at,
                    provider=provider,
                    price_currency=currency,
                )
            )
    return legs


def _snapshot(legs: list[OptionLeg], **kwargs) -> OptionsSnapshot:
    payload = {
        "legs": tuple(legs),
        "spot_price": SPOT,
        "iv_unit": "fraction",
        "price_currency": "USD",
        "provider": "deribit",
    }
    payload.update(kwargs)
    return OptionsSnapshot(**payload)


def _two_expiries(near: str, far: str, *, near_iv: float, far_iv: float) -> OptionsSnapshot:
    return _snapshot([*_legs(near, iv=near_iv), *_legs(far, iv=far_iv)])


def _fixed_targets(view: dict) -> dict[int, dict]:
    return {item["target_dte"]: item for item in view["term_focus"]["fixed_maturity"]}


# ---------------------------------------------------------------------------
# 1. 基础输出（G-A09 主标准）
# ---------------------------------------------------------------------------


def test_basic_output_uses_real_expiries_not_synthetic_tenors():
    view = build_options_context(
        _two_expiries("2026-12-11", "2027-03-26", near_iv=0.55, far_iv=0.62),
        horizon="daily",
        as_of=AS_OF,
    )
    assert view["context_version"] == OPTIONS_CONTEXT_VERSION
    assert [term["expiry"] for term in view["terms"]] == ["2026-12-11", "2027-03-26"]
    # 每个期限都带真实 DTE、周期分类与自己的 ATM/25D/OI/时钟
    for term in view["terms"]:
        assert term["dte"] > 0
        # 周期分类只描述到期日类型（本月末周五 = MONTHLY/QUARTERLY），不影响派生
        assert term["cycle"] in {"MONTHLY", "QUARTERLY", "NON_STANDARD"}
        assert term["atm_iv"]["value"] is not None
        assert term["skew_25d"]["rr25"] is not None
        assert term["oi"]["unit"] == "BTC"
        assert "quote" in term["clocks"] and "oi" in term["clocks"]
    assert view["nearest_expiry"]["expiry"] == "2026-12-11"
    assert view["nearest_expiry"]["hours_to_expiry"] > 0
    # 输出不得自带方向结论
    assert view["directional_conclusion"] is None
    for term in view["terms"]:
        assert term["skew_25d"]["directional_conclusion"] is None


def test_rr25_sign_convention_is_fixed_and_published():
    # call 25D IV 0.50、put 25D IV 0.62 ⇒ RR25 = +0.12（put 更贵 = 下行保护需求）
    legs = [
        OptionLeg(
            expiry="2026-12-11",
            strike=strike,
            option_type=side,
            iv=0.50 if side == "call" else 0.62,
            delta=0.25 if side == "call" else -0.25,
            open_interest=Decimal("10"),
            oi_unit="coin",
            provider="deribit",
            price_currency="USD",
        )
        for strike in STRIKES
        for side in ("call", "put")
    ]
    view = build_options_context(_snapshot(legs), horizon="daily", as_of=AS_OF)
    term = view["terms"][0]
    assert term["skew_25d"]["sign_convention"] == RR25_CONVENTION
    assert RR25_CONVENTION == "RR25 = IV(call,+0.25) - IV(put,-0.25)"
    assert term["skew_25d"]["rr25"] == pytest.approx(0.50 - 0.62)
    # 同一个数不能既当 put_call_skew 又当 risk_reversal
    assert term["skew_25d"]["put_call_skew"] == pytest.approx(0.62 - 0.50)


# ---------------------------------------------------------------------------
# 2. 视图适配（周 30/90、日 7/30、4h 继承背景）
# ---------------------------------------------------------------------------


def test_view_term_focus_matches_contract_table():
    assert VIEW_TERM_FOCUS == {"weekly": (30, 90), "daily": (7, 30), "h4": ()}
    view_weekly = build_options_context(
        _two_expiries("2026-12-11", "2027-03-26", near_iv=0.5, far_iv=0.6),
        horizon="weekly",
        as_of=AS_OF,
    )
    assert set(_fixed_targets(view_weekly)) == {30, 90}
    view_daily = build_options_context(
        _two_expiries("2026-12-04", "2026-12-11", near_iv=0.5, far_iv=0.6),
        horizon="daily",
        as_of=AS_OF,
    )
    assert set(_fixed_targets(view_daily)) == {7, 30}


def test_h4_inherits_background_without_fixed_tenors():
    view = build_options_context(
        _two_expiries("2026-11-18", "2026-12-25", near_iv=0.7, far_iv=0.55),
        horizon="h4",
        as_of=AS_OF,
    )
    focus = view["term_focus"]
    assert focus["mode"] == "inherit_background"
    assert focus["target_dtes"] == []
    assert focus["fixed_maturity"] == []
    background = focus["background"]
    assert background["nearest_expiry"]["expiry"] == "2026-11-18"
    # 4h 继承事件背景：最近到期在 48h 内必须点出
    assert background["expiry_event_within_48h"] is True
    # 真实期限 IV 斜率是继承来的背景，不是伪造的固定期限值
    assert background["term_slope"] == pytest.approx(0.55 - 0.70)
    # 4h 绝不显示"实时 OI 增仓"
    assert background["intraday_oi_change"] == "unavailable"
    assert background["intraday_oi_change_reason"] == "oi_delayed"


def test_unknown_horizon_is_rejected():
    with pytest.raises(OptionsContextError, match="horizon must be one of"):
        build_options_context(
            _two_expiries("2026-12-11", "2027-03-26", near_iv=0.5, far_iv=0.6),
            horizon="monthly",
            as_of=AS_OF,
        )


def test_naive_as_of_is_rejected():
    with pytest.raises(OptionsContextError, match="timezone-aware"):
        build_options_context(
            _snapshot(_legs("2026-12-11")),
            horizon="daily",
            as_of=datetime(2026, 11, 16, 8, 0),
        )


# ---------------------------------------------------------------------------
# 3. 固定期限插值（总方差 IV²·T）
# ---------------------------------------------------------------------------


def test_total_variance_interpolation_matches_manual_calculation():
    # 18D @ 50% 与 45D @ 60% 夹住 30D
    view = build_options_context(
        _two_expiries("2026-12-04", "2026-12-31", near_iv=0.50, far_iv=0.60),
        horizon="daily",
        as_of=AS_OF,
    )
    at_30 = _fixed_targets(view)[30]["atm_iv"]
    assert at_30["status"] == "interpolated"
    assert at_30["method"] == "total_variance"
    assert at_30["extrapolated"] is False
    t1, t2, t = 18 / 365, 45 / 365, 30 / 365
    weight = (t - t1) / (t2 - t1)
    expected = math.sqrt(((1 - weight) * 0.50**2 * t1 + weight * 0.60**2 * t2) / t)
    assert at_30["value"] == pytest.approx(expected, abs=1e-9)
    # 不是线性 IV 插值（那会得到 0.5667），必须能区分
    assert at_30["value"] != pytest.approx(0.50 + weight * 0.10, abs=1e-6)
    assert [item["dte"] for item in at_30["bracket"]] == [18, 45]


def test_rr25_interpolation_uses_legwise_iv_not_rr_difference():
    # 两期限 RR 相同（0）但两侧 IV 水平不同：腿级插值后 RR 仍是 0，而 ATM 会变
    legs: list[OptionLeg] = []
    for expiry, level in (("2026-12-04", 0.50), ("2026-12-31", 0.60)):
        legs.extend(_legs(expiry, iv=level, delta=0.25))
    view = build_options_context(_snapshot(legs), horizon="daily", as_of=AS_OF)
    at_30 = _fixed_targets(view)[30]["rr25"]
    assert at_30["status"] == "interpolated"
    assert at_30["method"] == "legwise_total_variance"
    assert at_30["value"] == pytest.approx(0.0, abs=1e-12)
    # 每条腿各自带自己的夹逼期限，可供审计
    assert [item["dte"] for item in at_30["legs"]["call"]["bracket"]] == [18, 45]


def test_target_below_first_real_term_never_extrapolates():
    view = build_options_context(
        _two_expiries("2026-12-04", "2026-12-31", near_iv=0.50, far_iv=0.60),
        horizon="daily",
        as_of=AS_OF,
    )
    at_7 = _fixed_targets(view)[7]["atm_iv"]
    assert at_7["value"] is None
    assert at_7["extrapolated"] is False
    assert at_7["status"] == "not_bracketed"
    assert at_7["reason"] == "target_below_first_real_term"
    # 无法夹住时显示真实期限，而不是把它冒充成 7D
    assert at_7["display"]["mode"] == "real_term"
    assert at_7["display"]["dte"] == 18
    assert at_7["display"]["value"] == pytest.approx(0.50)


def test_target_beyond_last_real_term_never_extrapolates():
    view = build_options_context(
        _two_expiries("2026-12-04", "2026-12-31", near_iv=0.50, far_iv=0.60),
        horizon="weekly",
        as_of=AS_OF,
    )
    at_90 = _fixed_targets(view)[90]["atm_iv"]
    assert at_90["value"] is None
    assert at_90["extrapolated"] is False
    assert at_90["reason"] == "target_beyond_last_real_term"
    assert at_90["display"]["mode"] == "real_term"
    assert at_90["display"]["dte"] == 45


def test_single_real_term_cannot_be_interpolated():
    view = build_options_context(_snapshot(_legs("2026-12-04")), horizon="daily", as_of=AS_OF)
    for target in (7, 30):
        block = _fixed_targets(view)[target]["atm_iv"]
        assert block["status"] == "not_bracketed"
        assert block["value"] is None
        assert block["extrapolated"] is False
        assert block["display"]["mode"] == "real_term"
        assert block["display"]["dte"] == 18


def test_exact_real_term_is_labelled_real_not_interpolated():
    # 2026-12-16 距 as_of 正好 30 天
    view = build_options_context(
        _snapshot(_legs("2026-12-16", iv=0.58)), horizon="daily", as_of=AS_OF
    )
    at_30 = _fixed_targets(view)[30]["atm_iv"]
    assert at_30["status"] == "exact_real_term"
    assert at_30["method"] == "real_term"
    assert at_30["value"] == pytest.approx(0.58)
    assert at_30["display"]["mode"] == "real_term"


def test_currency_mismatch_blocks_interpolation_but_keeps_real_term():
    legs = [*_legs("2026-12-04", iv=0.50), *_legs("2026-12-31", iv=0.60, currency="USDC")]
    view = build_options_context(_snapshot(legs), horizon="daily", as_of=AS_OF)
    at_30 = _fixed_targets(view)[30]["atm_iv"]
    assert at_30["value"] is None
    assert at_30["status"] == "incomparable_terms"
    assert at_30["reason"] == "currency_mismatch"
    assert at_30["extrapolated"] is False
    assert view["currency_mixed"] is True


def test_provider_mismatch_blocks_interpolation():
    legs = [*_legs("2026-12-04", iv=0.50), *_legs("2026-12-31", iv=0.60, provider="okx")]
    view = build_options_context(_snapshot(legs), horizon="daily", as_of=AS_OF)
    at_30 = _fixed_targets(view)[30]["atm_iv"]
    assert at_30["status"] == "incomparable_terms"
    assert at_30["reason"] == "provider_mismatch"


def test_delta_basis_mismatch_blocks_rr25_interpolation_only():
    # 近月带 provider Delta、远月只能模型估计：ATM 不依赖 Delta 仍可插值，
    # 25D 腿必须停下（delta_source 不同 ⇒ 两条曲线不可比）。
    legs = [*_legs("2026-12-04", iv=0.50, delta=0.25)]
    legs.extend(_legs("2026-12-31", iv=0.60, delta=None))
    view = build_options_context(_snapshot(legs), horizon="daily", as_of=AS_OF, delta_basis="model")
    sources = {term["skew_25d"]["delta_source"] for term in view["terms"]}
    assert sources == {"provider", "model_estimate"}
    at_30 = _fixed_targets(view)[30]
    assert at_30["atm_iv"]["status"] == "interpolated"
    assert at_30["rr25"]["status"] == "incomparable_terms"
    assert at_30["rr25"]["reason"] == "delta_basis_mismatch"
    assert at_30["rr25"]["value"] is None
    assert at_30["rr25"]["display"]["value"] is None  # 不同基准的两条腿不做减法
    assert at_30["rr25"]["extrapolated"] is False


# ---------------------------------------------------------------------------
# 4. IV 单位换算（percent / fraction）
# ---------------------------------------------------------------------------


def test_percent_and_fraction_declared_iv_give_identical_results():
    percent = build_options_context(
        _snapshot(_legs("2026-12-11", iv=60.0), iv_unit="percent"),
        horizon="daily",
        as_of=AS_OF,
    )
    fraction = build_options_context(
        _snapshot(_legs("2026-12-11", iv=0.60), iv_unit="fraction"),
        horizon="daily",
        as_of=AS_OF,
    )
    assert percent["terms"][0]["atm_iv"]["value"] == pytest.approx(0.60)
    assert percent["terms"][0]["atm_iv"]["value"] == fraction["terms"][0]["atm_iv"]["value"]
    assert percent["iv_unit"] == {
        "input": "percent",
        "normalized": "fraction",
        "conversion": "explicit_declaration_only",
    }


def test_percent_iv_feeds_interpolation_as_fraction():
    legs = [*_legs("2026-12-04", iv=50.0), *_legs("2026-12-31", iv=60.0)]
    view = build_options_context(_snapshot(legs, iv_unit="percent"), horizon="daily", as_of=AS_OF)
    at_30 = _fixed_targets(view)[30]["atm_iv"]
    t1, t2, t = 18 / 365, 45 / 365, 30 / 365
    weight = (t - t1) / (t2 - t1)
    expected = math.sqrt(((1 - weight) * 0.50**2 * t1 + weight * 0.60**2 * t2) / t)
    assert at_30["value"] == pytest.approx(expected, abs=1e-9)


def test_absurd_iv_under_fraction_declaration_is_rejected_not_rescaled():
    # 60 声明成 fraction 时已超出合理区间：不得"帮它"当成百分数救回来
    view = build_options_context(
        _snapshot(_legs("2026-12-11", iv=60.0), iv_unit="fraction"),
        horizon="daily",
        as_of=AS_OF,
    )
    term = view["terms"][0]
    assert term["atm_iv"]["value"] is None
    assert term["atm_iv"]["reason"] == "iv_out_of_range"
    assert view["coverage"]["has_atm_iv"] is False


def test_invalid_iv_unit_is_rejected_at_construction():
    with pytest.raises(OptionsContextError, match="iv_unit must be fraction/percent"):
        OptionsSnapshot(legs=tuple(_legs("2026-12-11")), iv_unit="percent_points")


# ---------------------------------------------------------------------------
# 5. OI 单位换算（合约张数 / 乘数 / 币本位）
# ---------------------------------------------------------------------------


def test_contract_oi_is_converted_with_value_and_multiplier():
    # OKX 反式：1 张 = ctVal 0.1 BTC × ctMult 1 ⇒ 200 张 = 20 BTC
    legs = _legs(
        "2026-12-11",
        oi=Decimal("200"),
        oi_unit="contracts",
        contract_value=Decimal("0.1"),
        contract_multiplier=Decimal("1"),
        provider="okx",
    )
    view = build_options_context(_snapshot(legs, provider="okx"), horizon="daily", as_of=AS_OF)
    oi = view["terms"][0]["oi"]
    assert oi["call"]["total"] == Decimal("60")  # 3 档 × 20
    assert oi["put"]["total"] == Decimal("60")
    assert oi["total"] == Decimal("120")
    assert oi["unit"] == "BTC"


def test_contract_oi_with_non_unit_multiplier_is_multiplied():
    legs = _legs(
        "2026-12-11",
        oi=Decimal("10"),
        oi_unit="contracts",
        contract_value=Decimal("0.01"),
        contract_multiplier=Decimal("2"),
        provider="okx",
    )
    view = build_options_context(_snapshot(legs, provider="okx"), horizon="daily", as_of=AS_OF)
    # 10 张 × 0.01 × 2 = 0.2 BTC/档；3 档 = 0.6
    assert view["terms"][0]["oi"]["call"]["total"] == Decimal("0.6")


def test_contract_oi_without_multiplier_is_never_treated_as_one():
    legs = _legs(
        "2026-12-11",
        oi=Decimal("10"),
        oi_unit="contracts",
        contract_value=Decimal("0.1"),
        contract_multiplier=None,
        provider="okx",
    )
    view = build_options_context(_snapshot(legs, provider="okx"), horizon="daily", as_of=AS_OF)
    oi = view["terms"][0]["oi"]
    assert oi["call"]["total"] is None
    assert oi["call"]["status"] != "complete"
    assert oi["call"]["missing_reasons"].get("contract_size_unverified") == 3
    assert "contract_size_unverified" in oi["missing_sides"] or oi["missing_sides"]


def test_contract_oi_evidence_conflict_is_missing_not_guessed():
    legs = _legs(
        "2026-12-11",
        oi=Decimal("100"),
        oi_unit="contracts",
        contract_value=Decimal("0.1"),
        contract_multiplier=Decimal("1"),
        evidence=Decimal("99"),  # 换算应为 10，证据说 99
        provider="okx",
    )
    view = build_options_context(_snapshot(legs, provider="okx"), horizon="daily", as_of=AS_OF)
    oi = view["terms"][0]["oi"]
    assert oi["call"]["total"] is None
    assert oi["call"]["missing_reasons"].get("quantity_evidence_conflict")


def test_unknown_oi_unit_without_evidence_is_reported_per_side():
    legs = _legs("2026-12-11", oi=Decimal("5"), oi_unit="unknown", provider="bybit")
    view = build_options_context(_snapshot(legs, provider="bybit"), horizon="daily", as_of=AS_OF)
    oi = view["terms"][0]["oi"]
    assert oi["coverage_status"] == "unavailable"
    assert oi["call"]["missing_reasons"].get("oi_unit_unverified") == 3
    assert oi["put"]["missing_reasons"].get("oi_unit_unverified") == 3


def test_unknown_oi_unit_with_coin_evidence_is_accepted():
    legs = _legs(
        "2026-12-11",
        oi=Decimal("5"),
        oi_unit="unknown",
        evidence=Decimal("5"),
        provider="bybit",
    )
    view = build_options_context(_snapshot(legs, provider="bybit"), horizon="daily", as_of=AS_OF)
    assert view["terms"][0]["oi"]["call"]["total"] == Decimal("15")


def test_deribit_default_unit_is_coin_without_metadata():
    # Deribit 反向期权 1 张 = 1 BTC；无 quantity 元数据时按来源合同取币本位
    legs = _legs("2026-12-11", oi=Decimal("7"), oi_unit="coin", provider="deribit")
    view = build_options_context(_snapshot(legs), horizon="daily", as_of=AS_OF)
    assert view["terms"][0]["oi"]["total"] == Decimal("42")


# ---------------------------------------------------------------------------
# 6. 缺一侧 OI / 零 OI
# ---------------------------------------------------------------------------


def test_missing_one_side_oi_marks_that_side_only():
    legs = _legs("2026-12-11", oi=Decimal("100"), put_oi=None)
    view = build_options_context(_snapshot(legs), horizon="daily", as_of=AS_OF)
    oi = view["terms"][0]["oi"]
    assert oi["call"]["total"] == Decimal("300")
    assert oi["call"]["status"] == "complete"
    assert oi["put"]["total"] is None
    assert oi["put"]["status"] != "complete"
    assert oi["put"]["missing_count"] == 3
    assert oi["total"] is None  # 缺一侧不得出总额
    assert oi["put_call_ratio"] is None
    assert "put" in oi["missing_sides"]
    assert "call" not in oi["missing_sides"]
    assert view["oi_summary"]["call_total"] == Decimal("300")
    assert view["oi_summary"]["put_total"] is None
    assert view["oi_summary"]["total"] is None
    assert "2026-12-11:put" in view["oi_summary"]["missing_sides"]


def test_missing_side_with_zero_elsewhere_is_still_partial():
    legs = _legs("2026-12-11", oi=Decimal("0"), put_oi=Decimal("5"))
    view = build_options_context(_snapshot(legs), horizon="daily", as_of=AS_OF)
    oi = view["terms"][0]["oi"]
    assert oi["call"]["total"] == Decimal("0")
    assert oi["put"]["total"] == Decimal("15")
    assert oi["total"] == Decimal("15")


def test_zero_oi_is_a_real_value_not_missing():
    legs = _legs("2026-12-11", oi=Decimal("0"))
    view = build_options_context(_snapshot(legs), horizon="daily", as_of=AS_OF)
    oi = view["terms"][0]["oi"]
    assert oi["call"]["total"] == Decimal("0")
    assert oi["call"]["status"] == "complete"
    assert oi["total"] == Decimal("0")
    assert oi["put_call_ratio"] is None  # 0/0 无定义，不是 1
    # 全零 OI 没有峰值：不得给出"墙"
    assert oi["peaks"] == []
    assert oi["peak_is_confirmed_support_resistance"] is False


def test_zero_oi_blocks_max_pain_with_explicit_reason():
    view = build_options_context(
        _snapshot(_legs("2026-12-11", oi=Decimal("0"))), horizon="daily", as_of=AS_OF
    )
    pain = view["terms"][0]["max_pain"]
    assert pain["status"] == "data_insufficient"
    assert pain["reason"] == "zero_oi"
    assert pain["strike"] is None
    assert pain["used_as_target"] is False


def test_absent_entire_side_reports_absent_side():
    legs = [leg for leg in _legs("2026-12-11") if leg.option_type == "call"]
    view = build_options_context(_snapshot(legs), horizon="daily", as_of=AS_OF)
    oi = view["terms"][0]["oi"]
    assert oi["call"]["total"] == Decimal("300")
    assert oi["put"]["total"] is None
    assert oi["put"]["reason"] == "absent_side"
    assert oi["put"]["option_count"] == 0


# ---------------------------------------------------------------------------
# 7. OI 峰值语义（持仓集中，不是支撑阻力）
# ---------------------------------------------------------------------------


def test_oi_peak_is_position_concentration_not_support_resistance():
    legs = [
        OptionLeg(
            expiry="2026-12-11",
            strike=strike,
            option_type="call",
            iv=0.6,
            delta=0.25,
            open_interest=weight,
            oi_unit="coin",
            provider="deribit",
            price_currency="USD",
        )
        for strike, weight in zip(
            STRIKES, (Decimal("10"), Decimal("500"), Decimal("20")), strict=True
        )
    ]
    view = build_options_context(_snapshot(legs), horizon="daily", as_of=AS_OF)
    oi = view["terms"][0]["oi"]
    peak = oi["peaks"][0]
    assert peak["side"] == "call"
    assert peak["strike"] == Decimal("60000")
    assert peak["oi"] == Decimal("500")
    assert peak["role"] == "position_concentration"
    assert peak["is_confirmed_support_resistance"] is False
    assert oi["peak_is_confirmed_support_resistance"] is False
    assert "不是已确认支撑或阻力" in view["terms"][0]["oi"]["note"]


def test_term_oi_share_requires_all_term_totals():
    view = build_options_context(
        _two_expiries("2026-12-11", "2027-03-26", near_iv=0.5, far_iv=0.6),
        horizon="weekly",
        as_of=AS_OF,
    )
    shares = [term["oi"]["term_share"] for term in view["terms"]]
    assert shares == [0.5, 0.5]


def test_term_oi_share_is_missing_when_one_term_is_incomplete():
    legs = [*_legs("2026-12-11", oi=Decimal("100")), *_legs("2027-03-26", oi=None)]
    view = build_options_context(_snapshot(legs), horizon="weekly", as_of=AS_OF)
    assert all(term["oi"]["term_share"] is None for term in view["terms"])


# ---------------------------------------------------------------------------
# 8. Delta 未知 ⇒ RR25 缺失（不给方向结论）
# ---------------------------------------------------------------------------


def test_delta_basis_unknown_suppresses_rr25():
    view = build_options_context(
        _snapshot(_legs("2026-12-11")), horizon="daily", as_of=AS_OF, delta_basis="unknown"
    )
    skew = view["terms"][0]["skew_25d"]
    assert skew["status"] == "data_insufficient"
    assert skew["reason"] == "delta_definition_unknown"
    assert skew["rr25"] is None
    assert skew["directional_conclusion"] is None
    # ATM 仍可用（不依赖 Delta），不能因为 Delta 未知就把整条链作废
    assert view["terms"][0]["atm_iv"]["value"] is not None


def test_put_delta_with_positive_sign_means_delta_convention_unknown():
    # put 侧带正 Delta ⇒ 来源用的是 |Δ| 或另一种约定 ⇒ RR25 必须缺失
    legs = [
        OptionLeg(
            expiry="2026-12-11",
            strike=strike,
            option_type=side,
            iv=0.6,
            # put 也给 0.25（未取负）
            delta=0.25,
            open_interest=Decimal("10"),
            oi_unit="coin",
            provider="deribit",
            price_currency="USD",
        )
        for strike in STRIKES
        for side in ("call", "put")
    ]
    view = build_options_context(_snapshot(legs), horizon="daily", as_of=AS_OF)
    skew = view["terms"][0]["skew_25d"]
    assert skew["status"] == "data_insufficient"
    assert skew["reason"] == "put_delta_sign_unverified"
    assert skew["rr25"] is None


def test_call_delta_out_of_range_suppresses_rr25():
    legs = [
        OptionLeg(
            expiry="2026-12-11",
            strike=strike,
            option_type="call",
            iv=0.6,
            delta=1.4,
            open_interest=Decimal("10"),
            oi_unit="coin",
            provider="deribit",
            price_currency="USD",
        )
        for strike in STRIKES
    ]
    view = build_options_context(_snapshot(legs), horizon="daily", as_of=AS_OF)
    assert view["terms"][0]["skew_25d"]["reason"] == "call_delta_out_of_range"


def test_missing_delta_is_not_modelled_by_default():
    legs = _legs("2026-12-11", delta=None)
    view = build_options_context(_snapshot(legs), horizon="daily", as_of=AS_OF)
    skew = view["terms"][0]["skew_25d"]
    assert skew["rr25"] is None
    assert skew["delta_source"] != "model_estimate"
    assert skew["status"] == "data_insufficient"


def test_model_delta_basis_is_opt_in_and_labelled():
    legs = _legs("2026-12-11", delta=None)
    view = build_options_context(_snapshot(legs), horizon="daily", as_of=AS_OF, delta_basis="model")
    skew = view["terms"][0]["skew_25d"]
    # 允许模型估计时，来源必须显式标注（不是假装 provider 的 Delta）
    if skew["status"] == "ok":
        assert skew["delta_source"] in {"model_estimate", "provider", "mixed"}
    else:
        assert skew["delta_source"] == "unavailable"


# ---------------------------------------------------------------------------
# 9. 时钟分离（延迟 OI 与新报价混合）
# ---------------------------------------------------------------------------


def test_deribit_oi_delay_is_declared_and_never_realtime():
    fresh_quote = AS_OF - timedelta(minutes=1)
    view = build_options_context(
        _snapshot(_legs("2026-12-11", quote_at=fresh_quote, oi_at=fresh_quote)),
        horizon="h4",
        as_of=AS_OF,
    )
    clocks = view["clocks"]
    # 即使 OI 时间戳很新，文档化延迟源也不得获得实时资格
    assert clocks["oi_delay_seconds"] == OI_PUBLICATION_DELAY_SECONDS["deribit"]
    assert clocks["oi_delay_providers"] == {"deribit": 8 * 3600}
    assert clocks["oi_realtime_eligible"] is False
    assert clocks["intraday_oi_change"] == "unavailable"
    assert clocks["intraday_oi_change_reason"] == "oi_delayed"
    assert view["oi_summary"]["intraday_change"] == "unavailable"


def test_oi_clock_and_quote_clock_are_reported_separately():
    quote_at = AS_OF - timedelta(minutes=2)
    oi_at = AS_OF - timedelta(hours=9)
    view = build_options_context(
        _snapshot(_legs("2026-12-11", quote_at=quote_at, oi_at=oi_at)),
        horizon="daily",
        as_of=AS_OF,
    )
    clocks = view["clocks"]
    assert clocks["quote_clock"] == quote_at.isoformat()
    assert clocks["oi_clock"] == oi_at.isoformat()
    assert clocks["oi_clock_basis"] == "observed"
    assert clocks["oi_alignment"] == "delayed"
    term_clocks = view["terms"][0]["clocks"]
    assert term_clocks["quote"] == quote_at.isoformat()
    assert term_clocks["oi"] == oi_at.isoformat()


def test_missing_oi_clock_falls_back_to_documented_delay_only():
    view = build_options_context(
        _snapshot(_legs("2026-12-11", quote_at=AS_OF - timedelta(minutes=1), oi_at=None)),
        horizon="daily",
        as_of=AS_OF,
    )
    clocks = view["clocks"]
    assert clocks["oi_clock"] is None
    assert clocks["oi_clock_basis"] == "documented_delay_only"
    assert clocks["oi_alignment"] == "documented_delay"
    assert clocks["oi_realtime_eligible"] is False


def test_non_delayed_provider_with_fresh_oi_still_does_not_compute_change():
    legs = _legs(
        "2026-12-11",
        oi=Decimal("100"),
        provider="okx",
        oi_unit="contracts",
        contract_value=Decimal("0.1"),
        contract_multiplier=Decimal("1"),
        quote_at=AS_OF - timedelta(minutes=5),
        oi_at=AS_OF - timedelta(minutes=10),
    )
    view = build_options_context(_snapshot(legs, provider="okx"), horizon="daily", as_of=AS_OF)
    clocks = view["clocks"]
    assert clocks["oi_delay_seconds"] is None
    assert clocks["oi_realtime_eligible"] is True
    # 单快照没有前值：只能是"未计算"，绝不编造一个增仓方向
    assert clocks["intraday_oi_change"] == "not_computed"
    assert clocks["intraday_oi_change_reason"] == "single_snapshot_no_prior_oi"


def test_stale_oi_from_non_delayed_provider_is_not_realtime():
    legs = _legs(
        "2026-12-11",
        oi=Decimal("100"),
        provider="okx",
        oi_unit="contracts",
        contract_value=Decimal("0.1"),
        contract_multiplier=Decimal("1"),
        quote_at=AS_OF - timedelta(minutes=5),
        oi_at=AS_OF - timedelta(hours=12),
    )
    view = build_options_context(_snapshot(legs, provider="okx"), horizon="daily", as_of=AS_OF)
    assert view["clocks"]["oi_realtime_eligible"] is False
    assert view["clocks"]["intraday_oi_change_reason"] == "oi_stale"


# ---------------------------------------------------------------------------
# 10. Max Pain 只作辅助统计
# ---------------------------------------------------------------------------


def test_max_pain_is_auxiliary_and_never_a_target():
    view = build_options_context(
        _two_expiries("2026-12-11", "2027-03-26", near_iv=0.5, far_iv=0.6),
        horizon="weekly",
        as_of=AS_OF,
    )
    for term in view["terms"]:
        pain = term["max_pain"]
        assert pain["role"] == "auxiliary_statistic"
        assert pain["used_as_target"] is False
        assert "不是价格目标" in pain["warning"]
    aux = view["auxiliary"]["max_pain"]
    assert aux["role"] == "auxiliary_statistic"
    assert aux["used_as_target"] is False
    assert all(row["used_as_target"] is False for row in [aux])


def test_dealer_gamma_sign_is_never_claimed():
    view = build_options_context(_snapshot(_legs("2026-12-11")), horizon="daily", as_of=AS_OF)
    dealer = view["auxiliary"]["dealer_positioning"]
    assert dealer["status"] == "unknown"
    assert dealer["gamma_sign"] is None
    assert dealer["hedge_direction"] is None
    assert dealer["reason"] == "no_verified_dealer_net_position"


# ---------------------------------------------------------------------------
# 11. 覆盖与警告（缺口如实上报）
# ---------------------------------------------------------------------------


def test_ok_chain_reports_ok_coverage():
    view = build_options_context(_snapshot(_legs("2026-12-11")), horizon="daily", as_of=AS_OF)
    assert view["snapshot_state"] == "ok"
    assert view["coverage"]["status"] == "ok"
    assert view["coverage"]["missing"] == []
    assert view["coverage"]["has_atm_iv"] is True
    assert view["coverage"]["has_rr25"] is True
    assert view["coverage"]["has_oi"] is True


def test_missing_oi_is_reported_in_coverage_missing_list():
    view = build_options_context(
        _snapshot(_legs("2026-12-11", put_oi=None)), horizon="daily", as_of=AS_OF
    )
    assert view["snapshot_state"] == "partial"
    assert any(item.startswith("oi:2026-12-11:put") for item in view["coverage"]["missing"])


def test_expired_expiries_are_excluded_with_reason():
    view = build_options_context(
        _two_expiries("2026-11-10", "2026-12-11", near_iv=0.5, far_iv=0.6),
        horizon="daily",
        as_of=AS_OF,
    )
    assert [term["expiry"] for term in view["terms"]] == ["2026-12-11"]
    assert view["coverage"]["expired_terms"] == [
        {"expiry": "2026-11-10", "dte": -6, "reason": "expired"}
    ]


def test_warnings_state_oi_peak_and_max_pain_semantics():
    view = build_options_context(_snapshot(_legs("2026-12-11")), horizon="daily", as_of=AS_OF)
    text = " ".join(view["warnings"])
    assert "不是已确认的支撑或阻力" in text
    assert "Max Pain" in text
    assert "Gamma" in text
    assert "不生成方向结论" in text


def test_empty_legs_is_rejected_at_construction():
    with pytest.raises(OptionsContextError, match="at least one option leg"):
        OptionsSnapshot(legs=())


def test_invalid_leg_identity_is_rejected():
    with pytest.raises(OptionsContextError, match="expiry must be YYYY-MM-DD"):
        OptionLeg(expiry="31DEC26", strike=Decimal("100"), option_type="call")
    with pytest.raises(OptionsContextError, match="option_type must be call/put"):
        OptionLeg(expiry="2026-12-11", strike=Decimal("100"), option_type="straddle")
    with pytest.raises(OptionsContextError, match="strike must be > 0"):
        OptionLeg(expiry="2026-12-11", strike=Decimal("0"), option_type="call")


def test_default_delta_tolerance_is_the_contract_value():
    assert DEFAULT_DELTA_TOLERANCE == 0.15


# ---------------------------------------------------------------------------
# 12. 输入适配（dashboard 快照 / 已发布 options 段）
# ---------------------------------------------------------------------------


def _dashboard_payload() -> dict:
    chain = []
    for strike in STRIKES:
        chain.append(
            {
                "expiry": "2026-12-11",
                "strike": strike,
                "call": {
                    "iv": 0.55,
                    "delta": 0.25,
                    "open_interest": Decimal("100"),
                    "observed_at": AS_OF - timedelta(minutes=3),
                    "index_price": SPOT,
                    "price_currency": "USD",
                    "provider": "deribit",
                },
                "put": {
                    "iv": 0.60,
                    "delta": -0.25,
                    "open_interest": Decimal("120"),
                    "observed_at": AS_OF - timedelta(minutes=3),
                    "index_price": SPOT,
                    "price_currency": "USD",
                    "provider": "deribit",
                },
            }
        )
    return {
        "generated_at": AS_OF.isoformat(),
        "data_timestamp": AS_OF.isoformat(),
        "options": {"chain": chain, "price_currency": "USD"},
        "data_quality": {"primary_option_provider": "deribit"},
    }


def test_dashboard_payload_is_adapted_without_recomputation():
    view = build_options_context(_dashboard_payload(), horizon="daily", as_of=AS_OF)
    assert view["inputs"]["source"] == "derivatives_dashboard"
    assert view["providers"] == ["deribit"]
    assert view["price_currency"] == "USD"
    term = view["terms"][0]
    assert term["expiry"] == "2026-12-11"
    assert term["atm_iv"]["value"] == pytest.approx(0.575)  # (0.55 + 0.60) / 2
    assert term["skew_25d"]["rr25"] == pytest.approx(0.55 - 0.60)
    assert term["oi"]["call"]["total"] == Decimal("300")
    assert term["oi"]["put"]["total"] == Decimal("360")


def test_dashboard_payload_derives_spot_from_option_index_median():
    snapshot, meta = snapshot_from_dashboard(_dashboard_payload())
    assert snapshot.spot_price == SPOT
    assert meta["spot_basis"] == "median_option_index"


def test_dashboard_spot_falls_back_to_non_usdt_futures_quote():
    # 期权侧无 index_price 时按既有发布口径退回期货参考价；USDT 永续不投票
    payload = _dashboard_payload()
    for row in payload["options"]["chain"]:
        row["call"].pop("index_price")
        row["put"].pop("index_price")
    payload["futures"] = {
        "rows": [
            {"exchange": "binance_futures", "quote_currency": "USDT", "index_price": Decimal("1")},
            {"exchange": "deribit", "quote_currency": "USD", "index_price": SPOT},
        ]
    }
    snapshot, meta = snapshot_from_dashboard(payload)
    assert snapshot.spot_price == SPOT
    assert meta["spot_basis"] == "median_futures_quote"


def test_dashboard_payload_without_spot_reports_unavailable_not_zero():
    payload = _dashboard_payload()
    for row in payload["options"]["chain"]:
        row["call"].pop("index_price")
        row["put"].pop("index_price")
    view = build_options_context(payload, horizon="daily", as_of=AS_OF)
    assert view["spot_price"] is None
    assert view["spot_basis"] == "unavailable"
    assert view["terms"][0]["atm_iv"]["reason"] == "spot_unavailable"
    assert view["terms"][0]["atm_iv"]["value"] is None


def test_rejected_chain_rows_are_reported_not_silently_dropped():
    payload = _dashboard_payload()
    payload["options"]["chain"].append(
        {"expiry": None, "strike": Decimal("60000"), "call": {"iv": 0.5, "delta": 0.25}}
    )
    legs, rejected = legs_from_chain(payload["options"]["chain"], provider="deribit")
    assert len(rejected) == 1
    assert rejected[0]["reason"] == "missing_identity"
    view = build_options_context(payload, horizon="daily", as_of=AS_OF)
    assert view["coverage"]["rejected_legs"]
    assert view["inputs"]["rejected_legs"]


def test_dashboard_payload_uses_data_timestamp_when_as_of_omitted():
    view = build_options_context(_dashboard_payload(), horizon="daily")
    assert view["as_of"] == AS_OF.isoformat()


# ---------------------------------------------------------------------------
# 13. 可回放 / 纯函数
# ---------------------------------------------------------------------------


def test_same_input_yields_identical_output():
    snapshot = _two_expiries("2026-12-04", "2026-12-31", near_iv=0.50, far_iv=0.60)
    first = build_options_context(snapshot, horizon="daily", as_of=AS_OF)
    second = build_options_context(snapshot, horizon="daily", as_of=AS_OF)
    assert first == second


def test_output_contains_no_execution_wall_clock():
    view = build_options_context(_snapshot(_legs("2026-12-11")), horizon="daily", as_of=AS_OF)
    # 一切时间要么是 as_of，要么是输入观测时钟；不得出现 system now()
    allowed = {AS_OF.isoformat()}
    for term in view["terms"]:
        allowed.update(value for value in term["clocks"].values() if isinstance(value, str))
        allowed.add(term["expires_at"])
    assert view["as_of"] in allowed
    assert view["clocks"]["as_of"] == AS_OF.isoformat()


def test_no_duplicate_expiry_rows_are_collapsed_per_side():
    # 同一 (strike, side) 重复且矛盾 ⇒ 该行权价不可用于 ATM，但其余档仍可用
    legs = _legs("2026-12-11", iv=0.6)
    legs.append(
        OptionLeg(
            expiry="2026-12-11",
            strike=Decimal("60000"),
            option_type="call",
            iv=0.9,  # 与上面的 0.6 冲突
            delta=0.25,
            open_interest=Decimal("100"),
            oi_unit="coin",
            provider="deribit",
            price_currency="USD",
        )
    )
    view = build_options_context(_snapshot(legs), horizon="daily", as_of=AS_OF)
    term = view["terms"][0]
    assert term["atm_iv"]["status"] == "conflicting_duplicates"
    assert term["atm_iv"]["value"] is None
    assert "conflicting_duplicate" in term["oi"]["call"]["missing_reasons"]


def test_term_payload_publishes_versioned_interpolation_metadata():
    view = build_options_context(
        _two_expiries("2026-12-04", "2026-12-31", near_iv=0.50, far_iv=0.60),
        horizon="daily",
        as_of=AS_OF,
    )
    at_30 = _fixed_targets(view)[30]["atm_iv"]
    assert at_30["year_fraction_basis"] == "dte/365"
    assert at_30["version"] == view["interpolation_version"]
    assert view["terms"][0]["dte"] == 18
    assert view["terms"][0]["expires_at_basis"] in {"observed", "documented_08_00_utc"}
