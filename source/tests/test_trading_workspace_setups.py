"""W2-B / P03.1 测试：趋势回调与突破复测两类规则的多空状态判定（G-O01）。

覆盖任务卡 W2-B-p03.1-setups 的验收项：

- **G-O01 真值表**：两策略 × 多空 × 五 profile = 20 个组合，每组合 1 个正例 +
  ≥3 个必要条件反例，合计 ≥80 组。期望值全部**手工写死**（区域/保护边界/追价
  上限/费用后净收益与净风险），不以调用被测模块的辅助函数反推；比率用
  ``Fraction`` 精确有理数独立复算。
- 规格特别要求的额外反例：不可做空产品、目标缺失、结构冲突、同根突破复测、
  保护边界提前触及、长期价外不得伪造突破、晚确认结构位不得参与判定。
- 禁止未来数据：超出 ``as_of`` 的已存在 K 线不得参与判定（并如实计数被忽略根数）。
- 口径与身份：``research_only``/``SETUP_RULES_VERSION`` 标记、两条规则各自冻结
  ATR 的根位、输赢方向对称性、保护边界恒在入场区之外。
- 输入校验：float 价格拒绝、naive 时间拒绝、索引非稠密/ATR 未对齐拒绝。

断言原则：只锁定规格表格里能逐字核对的事实，不为文案或实现细节写同义反复的断言。
"""

from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction

import pytest

from app.schemas.trading_workspace import (
    Direction,
    Instrument,
    Market,
    OpportunityState,
    SetupType,
)
from app.services.trading_workspace.profiles import BUILTIN_PROFILES, ViewProfile
from app.services.trading_workspace.setups import (
    SETUP_RULES,
    SETUP_RULES_VERSION,
    Bar,
    ConditionStatus,
    LevelKind,
    RRScreen,
    SetupEvaluation,
    SetupInputs,
    StructureContext,
    StructureLevel,
    StructureTrend,
    ceil_to_tick,
    evaluate_breakout_retest,
    evaluate_setups,
    evaluate_trend_pullback,
    floor_to_tick,
    to_opportunity,
)

D = Decimal

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
LONG = Direction.LONG
SHORT = Direction.SHORT
PULLBACK = SetupType.TREND_PULLBACK
BREAKOUT = SetupType.BREAKOUT_RETEST

#: 每个 fixture 都用 ATR=2 的平直序列，让手算期望值只由 0.10/0.25/0.50 倍数决定。
ATR = D("2")


# ---------------------------------------------------------------------------
# 构造工具
# ---------------------------------------------------------------------------


def _bars(specs: list[tuple[str, str, str, str]]) -> tuple[Bar, ...]:
    """把 (open, high, low, close) 字符串表展开成已闭合 K 线序列。"""
    return tuple(
        Bar.from_ohlc(index, o, h, low, c, T0 + timedelta(days=index + 1))
        for index, (o, h, low, c) in enumerate(specs)
    )


def _levels(*items: tuple[str, str, int, int, str]) -> tuple[StructureLevel, ...]:
    """(kind, price, bar_index, confirmed_at_index, label) → 已确认结构位。"""
    return tuple(
        StructureLevel.of(kind, price, bar_index, confirmed_at, label)
        for kind, price, bar_index, confirmed_at, label in items
    )


def _instrument(market: Market, *, shortable: bool = True, tick: str = "0.1") -> Instrument:
    """测试用合约/股票身份（多空工具能力显式声明，不猜默认值）。"""
    identity = {
        Market.CRYPTO: ("BTC-USDT-PERP", "BTC", "OKX", "perp", "crypto-24x7"),
        Market.EQUITY: ("SPY-USD-STK", "SPY", "NYSE", "stock", "nyse"),
        Market.COMMODITY: ("GOLD-USD-FUT", "XAU", "COMEX", "futures", "comex"),
    }[market]
    instrument_id, asset, venue, product, calendar = identity
    return Instrument(
        instrument_id=instrument_id,
        market=market,
        asset=asset,
        venue=venue,
        product=product,
        quote_currency="USD",
        settle_currency="USD",
        multiplier=D("1"),
        tick_size=D(tick),
        lot_size=D("0.001"),
        calendar_id=calendar,
        valid_from=T0,
        shortable=shortable,
    )


def _inputs(
    bars: tuple[Bar, ...],
    levels: tuple[StructureLevel, ...],
    trend: StructureTrend,
    *,
    profile: ViewProfile,
    market: Market,
    atr: list[Decimal | None] | None = None,
    shortable: bool = True,
    as_of: datetime | None = None,
) -> SetupInputs:
    return SetupInputs(
        instrument=_instrument(market, shortable=shortable),
        profile=profile,
        as_of=as_of or T0 + timedelta(days=len(bars) + 1),
        bars=bars,
        atr=atr if atr is not None else [ATR] * len(bars),
        structure=StructureContext(trend, levels),
    )


def _evaluate(inputs: SetupInputs, setup: SetupType, direction: Direction) -> SetupEvaluation:
    if setup is PULLBACK:
        return evaluate_trend_pullback(inputs, direction)
    return evaluate_breakout_retest(inputs, direction)


def _rr_is(net_reward: Decimal, net_risk: Decimal, expected: str) -> bool:
    """用 Fraction 精确复算比率，避免与被测模块共享 Decimal 精度路径。"""
    reference = Fraction(Decimal(expected))
    actual = Fraction(net_reward) / Fraction(net_risk)
    return abs(actual - reference) <= Fraction(1, 10**9) * max(Fraction(1), abs(reference))


# ---------------------------------------------------------------------------
# 四个基准场景（其余用例都是它们的单点扰动）
# ---------------------------------------------------------------------------

# 规则一 多头：上行结构，HL 支撑 100（bar1 低点，bar3 确认）；bar4 回踩到 100，
# bar5 收盘 102.5 越过区域上沿 100.5 且高于前收 101 → 触发。
PULLBACK_LONG_BARS = _bars(
    [
        ("104", "110.5", "103", "105"),
        ("105", "106", "99.5", "104"),
        ("104", "107", "103", "106.5"),
        ("106.5", "109", "105", "108"),
        ("108", "108.5", "100", "101"),
        ("101", "103", "100.8", "102.5"),
    ]
)
PULLBACK_LONG_LEVELS = _levels(
    ("resistance", "110", 0, 1, "swing high above"),
    ("support", "100", 1, 3, "HL support"),
)

# 规则一 空头：下行结构，LH 阻力 110（bar1 高点，bar3 确认）；bar4 反抽到 110.4，
# bar5 收盘 107 跌破区域下沿 109.5 且低于前收 109.6 → 触发。
PULLBACK_SHORT_BARS = _bars(
    [
        ("106", "107", "99.5", "105"),
        ("105", "110", "104", "106"),
        ("106", "107", "103", "103.5"),
        ("103.5", "105", "102", "103"),
        ("103", "110.4", "103", "109.6"),
        ("109.6", "109.8", "106.5", "107"),
    ]
)
PULLBACK_SHORT_LEVELS = _levels(
    ("support", "100", 0, 1, "swing low below"),
    ("resistance", "110", 1, 3, "LH resistance"),
)

# 规则二 多头：阻力 105（bar1，确认于 bar1）；bar2 收盘 105 未越过缓冲，
# bar3 收盘 107 > 105.2 → 突破根；bar4 复测到 104.8 且收盘 108 > 105.2 → 触发。
BREAKOUT_LONG_BARS = _bars(
    [
        ("100", "106", "99", "104"),
        ("104", "106", "103", "105"),
        ("105", "106", "104", "105"),
        ("105", "108", "105", "107"),
        ("107", "108", "104.8", "108"),
    ]
)
BREAKOUT_LONG_LEVELS = _levels(
    ("resistance", "112", 0, 0, "higher high above"),
    ("resistance", "105", 1, 1, "breakout base"),
)

# 规则二 空头：支撑 105（bar1）；bar3 收盘 103 < 104.8 → 突破根；
# bar4 复测到 105.2 且收盘 102.8 < 104.8 → 触发。
BREAKOUT_SHORT_BARS = _bars(
    [
        ("108", "109", "99", "106"),
        ("106", "107", "104.5", "105"),
        ("105", "106", "104.5", "105.2"),
        ("105.2", "105.5", "102", "103"),
        ("103", "105.2", "102", "102.8"),
    ]
)
BREAKOUT_SHORT_LEVELS = _levels(
    ("support", "95", 0, 0, "lower low below"),
    ("support", "105", 1, 1, "breakout base"),
)

FIXTURES: dict[
    tuple[SetupType, Direction], tuple[tuple[Bar, ...], tuple[StructureLevel, ...], StructureTrend]
] = {
    (PULLBACK, LONG): (PULLBACK_LONG_BARS, PULLBACK_LONG_LEVELS, StructureTrend.UP),
    (PULLBACK, SHORT): (PULLBACK_SHORT_BARS, PULLBACK_SHORT_LEVELS, StructureTrend.DOWN),
    (BREAKOUT, LONG): (BREAKOUT_LONG_BARS, BREAKOUT_LONG_LEVELS, StructureTrend.UP),
    (BREAKOUT, SHORT): (BREAKOUT_SHORT_BARS, BREAKOUT_SHORT_LEVELS, StructureTrend.DOWN),
}

# 手算期望几何（ATR=2、tick 0.1、单边费率 0.001；入场取区域最不利价）。
# 每条都对应规格表格的一格：区域 / 保护边界 / 追价上限 / 净收益 / 净风险。
EXPECTED_GEOMETRY: dict[tuple[SetupType, Direction], dict[str, str]] = {
    (PULLBACK, LONG): {
        "entry_zone_low": "99.5",
        "entry_zone_high": "100.5",
        "protective_stop": "99.0",
        "chase_limit": "103.5",
        "target": "110",
        "net_reward": "9.2895",
        "net_risk": "1.6995",
        "net_reward_risk": "5.46601941747572815534",
        "touch_bar_index": "4",
        "trigger_bar_index": "5",
        "atr_bar_index": "2",
    },
    (PULLBACK, SHORT): {
        "entry_zone_low": "109.5",
        "entry_zone_high": "110.5",
        "protective_stop": "111.0",
        "chase_limit": "106.0",
        "target": "100",
        "net_reward": "9.2905",
        "net_risk": "1.7205",
        "net_reward_risk": "5.39988375472246439988",
        "touch_bar_index": "4",
        "trigger_bar_index": "5",
        "atr_bar_index": "2",
    },
    (BREAKOUT, LONG): {
        "entry_zone_low": "104.5",
        "entry_zone_high": "105.5",
        "protective_stop": "104.0",
        "chase_limit": "109.0",
        "target": "112",
        "net_reward": "6.2825",
        "net_risk": "1.7095",
        "net_reward_risk": "3.67505118455688797894",
        "touch_bar_index": "4",
        "trigger_bar_index": "4",
        "atr_bar_index": "2",
    },
    (BREAKOUT, SHORT): {
        "entry_zone_low": "104.5",
        "entry_zone_high": "105.5",
        "protective_stop": "106.0",
        "chase_limit": "101.8",
        "target": "95",
        "net_reward": "9.3005",
        "net_risk": "1.7105",
        "net_reward_risk": "5.43729903536977491676",
        "touch_bar_index": "4",
        "trigger_bar_index": "4",
        "atr_bar_index": "2",
    },
}


def _market_for(profile: ViewProfile) -> Market:
    """取该 profile 覆盖的第一个市场（crypto → CRYPTO，traditional → COMMODITY）。"""
    return profile.markets[0]


PROFILE_CASES = [pytest.param(profile, id=profile.profile_id) for profile in BUILTIN_PROFILES]
SETUP_DIRECTION_CASES = [
    pytest.param(setup, direction, id=f"{setup.value}-{direction.value}")
    for setup in (PULLBACK, BREAKOUT)
    for direction in (LONG, SHORT)
]


# ---------------------------------------------------------------------------
# 0. 规则版本与 research_only 标记
# ---------------------------------------------------------------------------


def test_rules_version_and_research_only_are_explicit():
    """全部参数标记 research_only=True，且集中为单一版本号（算法合同 §14 末段）。"""
    assert SETUP_RULES_VERSION == "trading-workspace-setups-v1"
    assert SETUP_RULES.research_only is True
    assert SETUP_RULES.rules_version == SETUP_RULES_VERSION
    metadata = SETUP_RULES.as_metadata()
    assert metadata["rules_version"] == SETUP_RULES_VERSION
    assert metadata["research_only"] == "true"
    # 规格表格的每个数值参数都必须登记，缺一个就等于隐式默认值。
    for key in (
        "trend_pullback.zone_atr_mult",
        "trend_pullback.structural_stop_atr_mult",
        "breakout_retest.buffer_atr_mult",
        "breakout_retest.retest_zone_atr_mult",
        "breakout_retest.structural_stop_atr_mult",
        "shared.chase_limit_atr_mult",
        "shared.min_net_reward_risk",
        "shared.fee_rate_per_side",
    ):
        assert key in metadata, f"missing registered parameter {key}"
    # 规格候选值逐条锚定（调参必须发新版本号）。
    assert SETUP_RULES.pullback_zone_atr_mult == D("0.25")
    assert SETUP_RULES.pullback_stop_atr_mult == D("0.50")
    assert SETUP_RULES.breakout_buffer_atr_mult == D("0.10")
    assert SETUP_RULES.retest_zone_atr_mult == D("0.25")
    assert SETUP_RULES.retest_stop_atr_mult == D("0.50")
    assert SETUP_RULES.chase_limit_atr_mult == D("0.50")
    assert SETUP_RULES.min_net_reward_risk == D("2")


def test_rule_parameters_are_immutable() -> None:
    """frozen dataclass：消费方不得就地改参数来"调优"（必须换版本号）。"""
    assert dataclasses.is_dataclass(SETUP_RULES)
    assert SETUP_RULES.__dataclass_params__.frozen is True
    with pytest.raises(dataclasses.FrozenInstanceError):
        SETUP_RULES.min_net_reward_risk = D("1")  # type: ignore[misc]


# ---------------------------------------------------------------------------
# 1. G-O01 正例：两策略 × 多空 × 五 profile
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("profile", PROFILE_CASES)
@pytest.mark.parametrize("setup,direction", SETUP_DIRECTION_CASES)
def test_g_o01_positive_example_matches_hand_computed_geometry(
    profile: ViewProfile, setup: SetupType, direction: Direction
) -> None:
    """每个组合的触发正例：状态、冻结几何与手算值逐项一致。"""
    bars, levels, trend = FIXTURES[(setup, direction)]
    inputs = _inputs(bars, levels, trend, profile=profile, market=_market_for(profile))
    evaluation = _evaluate(inputs, setup, direction)
    expected = EXPECTED_GEOMETRY[(setup, direction)]

    assert evaluation.setup is setup
    assert evaluation.direction is direction
    assert evaluation.state is OpportunityState.TRIGGERED, evaluation.failed_conditions
    assert evaluation.reason == "triggered"
    assert evaluation.failed_conditions == ()
    assert evaluation.produced is True
    assert evaluation.plan_complete is True

    geometry = evaluation.geometry
    assert geometry is not None
    assert geometry.entry_zone_low == D(expected["entry_zone_low"])
    assert geometry.entry_zone_high == D(expected["entry_zone_high"])
    assert geometry.protective_stop == D(expected["protective_stop"])
    assert geometry.chase_limit == D(expected["chase_limit"])
    assert geometry.target == D(expected["target"])
    assert geometry.net_reward == D(expected["net_reward"])
    assert geometry.net_risk == D(expected["net_risk"])
    assert geometry.rr_screen is RRScreen.PASS
    assert geometry.gaps == ()
    assert _rr_is(geometry.net_reward, geometry.net_risk, expected["net_reward_risk"])

    assert evaluation.touch_bar_index == int(expected["touch_bar_index"])
    assert evaluation.trigger_bar_index == int(expected["trigger_bar_index"])
    assert evaluation.atr_bar_index == int(expected["atr_bar_index"])
    assert evaluation.atr == ATR
    assert evaluation.atr_frozen is True
    assert evaluation.path_uncertain is False

    # 身份/口径随判定一起冻结：profile 与规则版本可回放。
    assert evaluation.provenance.profile_version == profile.profile_version
    assert evaluation.provenance.primary_horizon == profile.primary_horizon
    assert evaluation.provenance.bar_interval == profile.bar_interval
    assert evaluation.provenance.rules_version == SETUP_RULES_VERSION
    assert evaluation.provenance.research_only is True
    assert evaluation.provenance.as_of == inputs.as_of


@pytest.mark.parametrize("setup,direction", SETUP_DIRECTION_CASES)
def test_positive_examples_keep_protective_stop_outside_entry_zone(
    setup: SetupType, direction: Direction
) -> None:
    """保护止损必须落在入场区之外（多头在下、空头在上），与 Plan 合同几何一致。"""
    bars, levels, trend = FIXTURES[(setup, direction)]
    evaluation = _evaluate(
        _inputs(bars, levels, trend, profile=BUILTIN_PROFILES[1], market=Market.CRYPTO),
        setup,
        direction,
    )
    geometry = evaluation.geometry
    assert geometry is not None
    if direction is LONG:
        assert geometry.protective_stop < geometry.entry_zone_low
    else:
        assert geometry.protective_stop > geometry.entry_zone_high


@pytest.mark.parametrize("setup,direction", SETUP_DIRECTION_CASES)
def test_chase_limit_is_frozen_at_half_atr_from_confirmation_close(
    setup: SetupType, direction: Direction
) -> None:
    """追价上限 = 确认收盘 ± 0.50*冻结ATR（多头上限、空头下限）。"""
    bars, levels, trend = FIXTURES[(setup, direction)]
    evaluation = _evaluate(
        _inputs(bars, levels, trend, profile=BUILTIN_PROFILES[1], market=Market.CRYPTO),
        setup,
        direction,
    )
    geometry = evaluation.geometry
    assert geometry is not None
    confirmation_close = evaluation.confirmation_close
    assert confirmation_close is not None
    offset = SETUP_RULES.chase_limit_atr_mult * evaluation.atr
    expected = confirmation_close + offset if direction is LONG else confirmation_close - offset
    assert geometry.chase_limit == expected


# ---------------------------------------------------------------------------
# 2. G-O01 反例：每组合 ≥3 个必要条件反例
# ---------------------------------------------------------------------------


def _structure_conflict_inputs(
    setup: SetupType,
    direction: Direction,
    profile: ViewProfile,
) -> SetupInputs:
    """结构冲突：趋势回调用反向趋势；突破复测只给反向角色的结构位。"""
    bars, levels, trend = FIXTURES[(setup, direction)]
    market = _market_for(profile)
    if setup is PULLBACK:
        flipped = StructureTrend.DOWN if trend is StructureTrend.UP else StructureTrend.UP
        return _inputs(bars, levels, flipped, profile=profile, market=market)
    opposite_kind = "support" if direction is LONG else "resistance"
    opposite_levels = _levels((opposite_kind, "100", 1, 3, "opposite role only"))
    return _inputs(bars, opposite_levels, trend, profile=profile, market=market)


def _atr_missing_inputs(
    setup: SetupType,
    direction: Direction,
    profile: ViewProfile,
) -> SetupInputs:
    """ATR 不可用：冻结根（事件根前一根 = 索引 2）的 ATR 缺失，不得反推风险尺度。"""
    bars, levels, trend = FIXTURES[(setup, direction)]
    atr: list[Decimal | None] = [ATR] * len(bars)
    atr[2] = None
    return _inputs(bars, levels, trend, profile=profile, market=_market_for(profile), atr=atr)


def _protective_touched_inputs(
    setup: SetupType,
    direction: Direction,
    profile: ViewProfile,
) -> SetupInputs:
    """保护边界提前触及：最后一根直接击穿保护边界（未成交前即终止候选）。"""
    bars, levels, trend = FIXTURES[(setup, direction)]
    market = _market_for(profile)
    if direction is LONG:
        # 多头保护边界：73 回调用例为 99.0/104.0，一律击穿到 98.0/103.0。
        patched = (
            "101" if setup is PULLBACK else "107",
            "102" if setup is PULLBACK else "108",
            "98",
            "98.5",
        )
    else:
        # 空头保护边界：111.0/106.0，一律上插到 112.0/107.0。
        patched = (
            "109.6" if setup is PULLBACK else "103",
            "112" if setup is PULLBACK else "107",
            "107" if setup is PULLBACK else "102",
            "110.5" if setup is PULLBACK else "105.5",
        )
    specs = [(str(bar.open), str(bar.high), str(bar.low), str(bar.close)) for bar in bars[:-1]]
    specs.append(patched)
    return _inputs(_bars(specs), levels, trend, profile=profile, market=market)


NEGATIVE_CASES = [
    pytest.param("structure_conflict", _structure_conflict_inputs, id="structure-conflict"),
    pytest.param("atr_unavailable", _atr_missing_inputs, id="atr-unavailable"),
    pytest.param("protective_touched", _protective_touched_inputs, id="protective-touched"),
]


@pytest.mark.parametrize("profile", PROFILE_CASES)
@pytest.mark.parametrize("setup,direction", SETUP_DIRECTION_CASES)
@pytest.mark.parametrize("case_id,builder", NEGATIVE_CASES)
def test_g_o01_negative_examples_block_or_invalidate(
    profile: ViewProfile,
    setup: SetupType,
    direction: Direction,
    case_id: str,
    builder,
) -> None:
    """每个必要条件反例都必须得到预定真值（不产生机会，或如期失效）。"""
    inputs = builder(setup, direction, profile)
    evaluation = _evaluate(inputs, setup, direction)

    if case_id == "structure_conflict":
        assert evaluation.state is None
        assert evaluation.reason in (
            "structure_conflict",
            "no_confirmed_resistance_available",
            "no_confirmed_support_available",
        )
        assert evaluation.produced is False
        assert evaluation.failed_conditions, "structure conflict must name the failed condition"
    elif case_id == "atr_unavailable":
        assert evaluation.state is None
        assert evaluation.reason == "atr_unavailable"
        assert "atr_available" in evaluation.failed_conditions
        assert "atr_unavailable" in evaluation.gaps
    else:
        assert evaluation.state is OpportunityState.INVALIDATED
        assert evaluation.reason.startswith("invalidated_")
        assert "protective_not_touched" in evaluation.failed_conditions
        assert evaluation.atr_frozen is True


def test_g_o01_matrix_has_at_least_80_cases() -> None:
    """G-O01 规模要求：两策略×多空×五 profile，每组合 ≥1 正例与 ≥3 反例（≥80 组）。"""
    positives = len(PROFILE_CASES) * len(SETUP_DIRECTION_CASES)
    negatives = len(PROFILE_CASES) * len(SETUP_DIRECTION_CASES) * len(NEGATIVE_CASES)
    assert positives == 20
    assert negatives == 60
    assert positives + negatives >= 80


# ---------------------------------------------------------------------------
# 3. 规格特别点名的反例
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("profile", PROFILE_CASES)
@pytest.mark.parametrize("setup", [PULLBACK, BREAKOUT], ids=lambda s: s.value)
def test_non_shortable_product_never_produces_short_opportunity(
    profile: ViewProfile, setup: SetupType
) -> None:
    """无实际做空工具时不产空头机会；原因是工具能力，不得写成市场失效。"""
    bars, levels, trend = FIXTURES[(setup, SHORT)]
    inputs = _inputs(
        bars,
        levels,
        trend,
        profile=profile,
        market=_market_for(profile),
        shortable=False,
    )
    evaluation = _evaluate(inputs, setup, SHORT)
    assert evaluation.state is None
    assert evaluation.reason == "short_not_available"
    assert evaluation.blocked_reasons == ("short_not_supported",)
    assert "short_tool_available" in evaluation.failed_conditions
    # 不产机会 ⇒ 不能映射成 Opportunity；更不能把限制写进 invalidation。
    assert to_opportunity(evaluation, opportunity_id="o1", episode_id="e1") is None


@pytest.mark.parametrize("profile", PROFILE_CASES)
@pytest.mark.parametrize("setup,direction", SETUP_DIRECTION_CASES)
def test_missing_target_yields_explicit_gap_not_fabricated_target(
    profile: ViewProfile, setup: SetupType, direction: Direction
) -> None:
    """目标缺失：机会仍按规则成立，但不得生成完整金额计划，也不得反向凑目标。"""
    bars, levels, trend = FIXTURES[(setup, direction)]
    target_kind = LevelKind.RESISTANCE if direction is LONG else LevelKind.SUPPORT
    same_kind = [level for level in levels if level.kind is target_kind]
    # 只删"沿交易方向最远的一条"结构位——它就是最近可核验目标；突破基准位留在原地。
    target_price = (
        max(level.price for level in same_kind)
        if direction is LONG
        else min(level.price for level in same_kind)
    )
    trimmed = tuple(
        level for level in levels if not (level.kind is target_kind and level.price == target_price)
    )
    evaluation = _evaluate(
        _inputs(bars, trimmed, trend, profile=profile, market=_market_for(profile)),
        setup,
        direction,
    )
    assert evaluation.state is OpportunityState.TRIGGERED, evaluation.failed_conditions
    assert "no_verifiable_target" in evaluation.gaps
    assert evaluation.plan_complete is False
    assert evaluation.geometry is not None
    assert evaluation.geometry.target is None
    assert evaluation.geometry.rr_screen is RRScreen.UNDEFINED_NO_TARGET
    assert evaluation.geometry.net_reward is None
    assert evaluation.geometry.net_risk is None
    assert evaluation.geometry.net_reward_risk is None
    # "目标缺失"是未定义，不是必要条件失败：不得写成失败项，也不得反向凑目标。
    assert "net_reward_risk_min" not in evaluation.failed_conditions
    assert evaluation.condition("net_reward_risk_min") is not None
    assert evaluation.condition("net_reward_risk_min").status is ConditionStatus.UNKNOWN


@pytest.mark.parametrize("profile", PROFILE_CASES)
@pytest.mark.parametrize("direction", [LONG, SHORT], ids=lambda d: d.value)
def test_breakout_bar_itself_cannot_serve_as_retest_bar(
    profile: ViewProfile, direction: Direction
) -> None:
    """同根突破复测：突破根自身的影线进入复测区不算复测（必须另一根 K 线）。"""
    if direction is LONG:
        specs = [
            ("100", "106", "99", "104"),
            ("104", "106", "103", "105"),
            ("105", "106", "104", "105"),
            ("105", "108", "104.6", "107"),  # 突破根：影线已进入复测区 [104.5,105.5]
            ("107", "109", "106.2", "108.5"),  # 后续 K 线并未回到复测区
        ]
        levels = BREAKOUT_LONG_LEVELS
        trend = StructureTrend.UP
    else:
        specs = [
            ("108", "109", "99", "106"),
            ("106", "107", "104.5", "105"),
            ("105", "106", "104.5", "105.2"),
            ("105.2", "105.4", "102", "103"),  # 突破根：影线已进入复测区
            ("103", "103.8", "102", "102.8"),  # 后续 K 线未回到复测区
        ]
        levels = BREAKOUT_SHORT_LEVELS
        trend = StructureTrend.DOWN
    evaluation = evaluate_breakout_retest(
        _inputs(_bars(specs), levels, trend, profile=profile, market=_market_for(profile)),
        direction,
    )
    assert evaluation.state is OpportunityState.ARMED
    assert evaluation.reason == "armed_awaiting_retest"
    assert evaluation.touch_bar_index is None
    assert evaluation.trigger_bar_index is None
    assert evaluation.condition("retest_bar_after_breakout").status is ConditionStatus.FAIL


@pytest.mark.parametrize("profile", PROFILE_CASES)
@pytest.mark.parametrize("direction", [LONG, SHORT], ids=lambda d: d.value)
def test_longstanding_beyond_level_does_not_create_phantom_breakout(
    profile: ViewProfile, direction: Direction
) -> None:
    """价格长期位于结构位另一侧时不得反复制造"新突破"（需要越位事实）。"""
    if direction is LONG:
        specs = [
            ("106", "108", "105.5", "107"),
            ("107", "109", "106", "108"),
            ("108", "110", "107", "109"),
            ("109", "110", "108", "109.5"),
        ]
        levels = _levels(("resistance", "105", 0, 0, "already behind price"))
        trend = StructureTrend.UP
    else:
        specs = [
            ("103", "104", "102", "103"),
            ("103", "104", "101", "102"),
            ("102", "103", "100", "101"),
            ("101", "102", "100", "100.5"),
        ]
        levels = _levels(("support", "110", 0, 0, "already behind price"))
        trend = StructureTrend.DOWN
    evaluation = evaluate_breakout_retest(
        _inputs(_bars(specs), levels, trend, profile=profile, market=_market_for(profile)),
        direction,
    )
    assert evaluation.state is None
    assert evaluation.reason == "no_watched_level"
    assert "breakout_level_watchable" in evaluation.failed_conditions


@pytest.mark.parametrize("profile", PROFILE_CASES)
@pytest.mark.parametrize("direction", [LONG, SHORT], ids=lambda d: d.value)
def test_late_confirmed_structure_level_is_ignored(
    profile: ViewProfile, direction: Direction
) -> None:
    """晚确认结构位（确认根在 as_of 之外）不得参与判定（禁止未来数据）。"""
    bars, levels, trend = FIXTURES[(PULLBACK, direction)]
    last_index = len(bars) - 1
    late = tuple(
        StructureLevel(
            kind=level.kind,
            price=level.price,
            bar_index=level.bar_index,
            confirmed_at_index=last_index + 5,
            label="confirmed after as_of",
        )
        for level in levels
    )
    evaluation = evaluate_trend_pullback(
        _inputs(bars, late, trend, profile=profile, market=_market_for(profile)), direction
    )
    anchor_name = (
        "confirmed_higher_low_available" if direction is LONG else "confirmed_lower_high_available"
    )
    assert evaluation.state is None
    assert evaluation.reason == f"no_{anchor_name}"


@pytest.mark.parametrize("setup,direction", SETUP_DIRECTION_CASES)
def test_bars_after_as_of_are_ignored_and_counted(setup: SetupType, direction: Direction) -> None:
    """禁止未来数据：as_of 之后已存在于序列里的 K 线不得参与判定，并如实计数。"""
    bars, levels, trend = FIXTURES[(setup, direction)]
    as_of = bars[-3].closed_at  # 只允许到 bars[-3]（触发根与之后各一根被排除）
    inputs = _inputs(
        bars,
        levels,
        trend,
        profile=BUILTIN_PROFILES[1],
        market=Market.CRYPTO,
        as_of=as_of,
    )
    evaluation = _evaluate(inputs, setup, direction)
    assert evaluation.provenance.future_bars_ignored == 2
    assert evaluation.provenance.bars_used == len(bars) - 2
    assert evaluation.state is not OpportunityState.TRIGGERED
    assert evaluation.trigger_bar_index is None


@pytest.mark.parametrize("setup,direction", SETUP_DIRECTION_CASES)
def test_atr_is_frozen_one_bar_before_the_event_bar(setup: SetupType, direction: Direction) -> None:
    """ATR 冻结根：规则一取结构确认根前一根、规则二取突破根前一根（不共用事件根）。"""
    bars, levels, trend = FIXTURES[(setup, direction)]
    atr: list[Decimal | None] = [ATR] * len(bars)
    atr[3] = D("99")  # 事件根自身的 ATR 明显不同，若被采用会立刻暴露
    evaluation = _evaluate(
        _inputs(bars, levels, trend, profile=BUILTIN_PROFILES[1], market=Market.CRYPTO, atr=atr),
        setup,
        direction,
    )
    assert evaluation.atr == ATR
    assert evaluation.atr_bar_index == 2
    assert evaluation.atr_frozen is True


@pytest.mark.parametrize("setup,direction", SETUP_DIRECTION_CASES)
def test_zero_atr_is_not_used_as_risk_scale(setup: SetupType, direction: Direction) -> None:
    """ATR=0 与缺失同等处理：不得当作风险尺度反推（算法合同 §5）。"""
    bars, levels, trend = FIXTURES[(setup, direction)]
    atr: list[Decimal | None] = [ATR] * len(bars)
    atr[2] = D("0")
    evaluation = _evaluate(
        _inputs(bars, levels, trend, profile=BUILTIN_PROFILES[1], market=Market.CRYPTO, atr=atr),
        setup,
        direction,
    )
    assert evaluation.state is None
    assert evaluation.reason == "atr_unavailable"


@pytest.mark.parametrize("setup,direction", SETUP_DIRECTION_CASES)
def test_invalidated_candidate_is_not_revived_by_later_recovery(
    setup: SetupType, direction: Direction
) -> None:
    """保护边界已被触及的候选，后续价格恢复也不得复活（同一候选终态不可逆）。

    追加的"恢复根"刻意**不构成新的越位事件**（收盘仍留在结构位另一侧），因此
    这里检验的是同一 episode 的终态，而不是新候选——新候选需要新的结构事件，
    属于 P03.2 lifecycle 的身份问题。
    """
    inputs = _protective_touched_inputs(setup, direction, BUILTIN_PROFILES[1])
    invalidated = _evaluate(inputs, setup, direction)
    assert invalidated.state is OpportunityState.INVALIDATED

    recovery: tuple[str, str, str, str] = (
        ("101", "102", "97.5", "98.5") if direction is LONG else ("109", "111.5", "108", "110.5")
    )
    extra = (
        Bar.from_ohlc(
            len(inputs.bars),
            *recovery,
            T0 + timedelta(days=len(inputs.bars) + 1),
        ),
    )
    revived = _evaluate(
        _inputs(
            tuple(inputs.bars) + extra,
            FIXTURES[(setup, direction)][1],
            FIXTURES[(setup, direction)][2],
            profile=BUILTIN_PROFILES[1],
            market=Market.CRYPTO,
        ),
        setup,
        direction,
    )
    assert revived.state is OpportunityState.INVALIDATED
    assert revived.reason.startswith("invalidated_")


@pytest.mark.parametrize("setup,direction", SETUP_DIRECTION_CASES)
def test_pullback_confirmation_requires_another_bar_after_the_touch(
    setup: SetupType, direction: Direction
) -> None:
    """触碰根自身不能充当确认根：只有触碰那根时必须停在 ARMED。"""
    bars, levels, trend = FIXTURES[(setup, direction)]
    trimmed = bars[:5]  # 去掉最后一根（正向用例的确认根）
    evaluation = _evaluate(
        _inputs(trimmed, levels, trend, profile=BUILTIN_PROFILES[1], market=Market.CRYPTO),
        setup,
        direction,
    )
    if setup is PULLBACK:
        assert evaluation.state is OpportunityState.ARMED
        assert evaluation.touch_bar_index == 4
        assert evaluation.trigger_bar_index is None
        assert evaluation.condition("confirmation_close_beyond_zone").status is ConditionStatus.FAIL
    else:
        # 规则二的复测根自身即确认根：去掉后续根后它已经触发，故此处只锁定几何冻结。
        assert evaluation.geometry is not None
        assert evaluation.geometry.entry_zone_low is not None


@pytest.mark.parametrize("direction", [LONG, SHORT], ids=lambda d: d.value)
def test_no_anchor_level_means_no_pullback_candidate(direction: Direction) -> None:
    """缺少方向对应的已确认结构位时明确拒绝，不用反向结构位顶替。"""
    bars, levels, trend = FIXTURES[(PULLBACK, direction)]
    anchor_kind = "support" if direction is LONG else "resistance"
    trimmed = tuple(level for level in levels if level.kind is not LevelKind(anchor_kind))
    evaluation = evaluate_trend_pullback(
        _inputs(bars, trimmed, trend, profile=BUILTIN_PROFILES[1], market=Market.CRYPTO),
        direction,
    )
    assert evaluation.state is None
    assert evaluation.reason == (
        "no_confirmed_higher_low_available"
        if direction is LONG
        else "no_confirmed_lower_high_available"
    )


def test_trend_pullback_rejects_transition_and_unknown_structure() -> None:
    """过渡/未确认结构不是方向票：不得据 mixed/unknown 生成趋势回调机会。"""
    bars, levels, _trend = FIXTURES[(PULLBACK, LONG)]
    for state in (StructureTrend.MIXED, StructureTrend.UNKNOWN):
        evaluation = evaluate_trend_pullback(
            _inputs(bars, levels, state, profile=BUILTIN_PROFILES[1], market=Market.CRYPTO),
            LONG,
        )
        assert evaluation.state is None
        assert evaluation.reason == "structure_not_confirmed"


def test_profile_market_mismatch_is_not_applicable() -> None:
    """profile 与 instrument 市场不匹配时不产生机会（如传统 profile 套加密标的）。"""
    bars, levels, trend = FIXTURES[(PULLBACK, LONG)]
    crypto_profile = next(p for p in BUILTIN_PROFILES if p.profile_id == "crypto_daily")
    evaluation = evaluate_trend_pullback(
        _inputs(bars, levels, trend, profile=crypto_profile, market=Market.EQUITY), LONG
    )
    assert evaluation.state is None
    assert evaluation.reason == "profile_not_applicable"
    assert "profile_market_applicable" in evaluation.failed_conditions


def test_insufficient_bars_is_explicit_gap() -> None:
    """不足两根已闭合 K 线时无法冻结结构基准，明确报缺口而不是猜值。"""
    profile = next(p for p in BUILTIN_PROFILES if p.profile_id == "crypto_daily")
    bars = PULLBACK_LONG_BARS[:1]
    evaluation = evaluate_trend_pullback(
        _inputs(
            bars, PULLBACK_LONG_LEVELS, StructureTrend.UP, profile=profile, market=Market.CRYPTO
        ),
        LONG,
    )
    assert evaluation.state is None
    assert evaluation.reason == "insufficient_bars"
    assert "insufficient_bars" in evaluation.gaps


@pytest.mark.parametrize("setup,direction", SETUP_DIRECTION_CASES)
def test_borrow_uncertain_is_blocked_reason_not_invalidation(
    setup: SetupType, direction: Direction
) -> None:
    """借券不确定性只在空头工具侧有意义：写在 blocked_reasons，不改写 invalidation。"""
    bars, levels, trend = FIXTURES[(setup, direction)]
    instrument = _instrument(Market.CRYPTO, shortable=True).model_copy(
        update={"borrow_uncertain": True}
    )
    inputs = SetupInputs(
        instrument=instrument,
        profile=BUILTIN_PROFILES[1],
        as_of=T0 + timedelta(days=len(bars) + 1),
        bars=bars,
        atr=[ATR] * len(bars),
        structure=StructureContext(trend, levels),
    )
    evaluation = _evaluate(inputs, setup, direction)
    assert evaluation.state is OpportunityState.TRIGGERED, evaluation.failed_conditions
    opportunity = to_opportunity(evaluation, opportunity_id="opp-1", episode_id="ep-1")
    assert opportunity is not None
    if direction is SHORT:
        # 借券不确定性是独立限制集合，进 blocked_reasons 而不是 invalidation。
        assert evaluation.blocked_reasons == ("borrow_uncertain",)
        assert opportunity.blocked_reasons == ["borrow_uncertain"]
        assert "borrow" not in str(opportunity.invalidation)
    else:
        # 多头不使用做空工具，借券不确定性不得污染多头机会的限制集合。
        assert evaluation.blocked_reasons == ()
        assert opportunity.blocked_reasons == []


@pytest.mark.parametrize("profile", PROFILE_CASES)
def test_borrow_uncertain_short_fixture_triggers(profile: ViewProfile) -> None:
    """空头机会 + 借券不确定：仍可研究成立，但限制集合必须显式列出。"""
    bars, levels, trend = FIXTURES[(PULLBACK, SHORT)]
    instrument = _instrument(_market_for(profile), shortable=True).model_copy(
        update={"borrow_uncertain": True}
    )
    inputs = SetupInputs(
        instrument=instrument,
        profile=profile,
        as_of=T0 + timedelta(days=len(bars) + 1),
        bars=bars,
        atr=[ATR] * len(bars),
        structure=StructureContext(trend, levels),
    )
    evaluation = evaluate_trend_pullback(inputs, SHORT)
    assert evaluation.state is OpportunityState.TRIGGERED, evaluation.failed_conditions
    assert evaluation.blocked_reasons == ("borrow_uncertain",)


# ---------------------------------------------------------------------------
# 4. 几何与筛选的不变量
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("setup,direction", SETUP_DIRECTION_CASES)
def test_rr_screen_uses_worst_case_entry_price(setup: SetupType, direction: Direction) -> None:
    """筛选口径：多头用区域上沿、空头用区域下沿（最不利价），并带同费率费用。"""
    bars, levels, trend = FIXTURES[(setup, direction)]
    evaluation = _evaluate(
        _inputs(bars, levels, trend, profile=BUILTIN_PROFILES[1], market=Market.CRYPTO),
        setup,
        direction,
    )
    geometry = evaluation.geometry
    assert geometry is not None
    entry = geometry.entry_zone_high if direction is LONG else geometry.entry_zone_low
    target = geometry.target
    stop = geometry.protective_stop
    assert target is not None and stop is not None
    fee = SETUP_RULES.fee_rate_per_side
    if direction is LONG:
        expected_reward = (target - entry) - fee * (entry + target)
        expected_risk = (entry - stop) + fee * (entry + stop)
    else:
        expected_reward = (entry - target) - fee * (entry + target)
        expected_risk = (stop - entry) + fee * (entry + stop)
    assert geometry.net_reward == expected_reward
    assert geometry.net_risk == expected_risk
    # 净风险必须为正，否则比率无意义（不得反推无穷倍）。
    assert geometry.net_risk > 0


def test_below_threshold_reward_risk_is_rejected() -> None:
    """初始筛选 < 2 的候选不成立（这是候选门禁，不是"未定义"）。"""
    bars, levels, trend = FIXTURES[(PULLBACK, LONG)]
    # 把上方目标压到 101：入场 100.5 → 净收益约 0.3，风险约 1.7，远低于 2 倍。
    squeezed = _levels(
        ("resistance", "101", 0, 1, "too close"),
        ("support", "100", 1, 3, "HL support"),
    )
    evaluation = evaluate_trend_pullback(
        _inputs(bars, squeezed, trend, profile=BUILTIN_PROFILES[1], market=Market.CRYPTO),
        LONG,
    )
    assert evaluation.state is None
    assert evaluation.reason == "rr_below_threshold"
    assert evaluation.geometry is not None
    assert evaluation.geometry.rr_screen is RRScreen.FAIL
    assert evaluation.geometry.net_reward_risk is not None
    assert evaluation.geometry.net_reward_risk < SETUP_RULES.min_net_reward_risk
    assert "net_reward_risk_min" in evaluation.failed_conditions


def test_geometry_as_dict_is_string_serialisable() -> None:
    """几何字符串化不含 float，未定义字段保持 None（可直接进 JSON）。"""
    bars, levels, trend = FIXTURES[(PULLBACK, LONG)]
    evaluation = evaluate_trend_pullback(
        _inputs(bars, levels, trend, profile=BUILTIN_PROFILES[1], market=Market.CRYPTO), LONG
    )
    payload = evaluation.geometry.as_dict()
    # 字符串化按 Decimal 的数值比较（不比较尾随零写法）。
    assert Decimal(payload["entry_zone_low"]) == D("99.5")
    assert Decimal(payload["protective_stop"]) == D("99.0")
    assert payload["rr_screen"] == "pass"
    assert payload["complete"] == "true"
    assert all(not isinstance(value, float) for value in payload.values())


def test_pending_breakout_geometry_does_not_fabricate_levels() -> None:
    """突破尚未发生时入场区/保护边界未冻结 ⇒ None，不得虚构待突破价位当止损。"""
    profile = next(p for p in BUILTIN_PROFILES if p.profile_id == "crypto_daily")
    bars = BREAKOUT_LONG_BARS[:3]  # 只到突破前
    evaluation = evaluate_breakout_retest(
        _inputs(
            bars, BREAKOUT_LONG_LEVELS, StructureTrend.UP, profile=profile, market=Market.CRYPTO
        ),
        LONG,
    )
    assert evaluation.state is OpportunityState.WATCHING
    assert evaluation.reason == "awaiting_breakout"
    assert evaluation.atr_frozen is False
    geometry = evaluation.geometry
    assert geometry is not None
    assert geometry.entry_zone_low is None
    assert geometry.entry_zone_high is None
    assert geometry.protective_stop is None
    assert geometry.chase_limit is None
    assert geometry.complete is False
    assert geometry.rr_screen is RRScreen.PENDING


# ---------------------------------------------------------------------------
# 5. tick 取整与方向对称
# ---------------------------------------------------------------------------


def test_tick_rounding_is_conservative_for_both_directions() -> None:
    """多头向下取整、空头向上取整：取整只会让保护边界更远，不会进入入场区。"""
    assert floor_to_tick(D("99.07"), D("0.1")) == D("99.0")
    assert ceil_to_tick(D("111.02"), D("0.1")) == D("111.1")
    assert floor_to_tick(D("104.0"), D("0.1")) == D("104.0")
    assert floor_to_tick(D("99.999"), D("0.5")) == D("99.5")
    assert ceil_to_tick(D("100.001"), D("0.5")) == D("100.5")


def test_tick_rounding_rejects_non_positive_inputs() -> None:
    with pytest.raises(ValueError):
        floor_to_tick(D("0"), D("0.1"))
    with pytest.raises(ValueError):
        ceil_to_tick(D("100"), D("0"))
    with pytest.raises(ValueError):
        ceil_to_tick(D("-1"), D("0.1"))


# ---------------------------------------------------------------------------
# 6. Opportunity 合同映射
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("setup,direction", SETUP_DIRECTION_CASES)
def test_to_opportunity_fills_contract_fields_without_plan(
    setup: SetupType, direction: Direction
) -> None:
    """映射为 contract-v1 Opportunity：只搬已冻结字段，不含 Plan/数量/预算。"""
    bars, levels, trend = FIXTURES[(setup, direction)]
    evaluation = _evaluate(
        _inputs(bars, levels, trend, profile=BUILTIN_PROFILES[1], market=Market.CRYPTO),
        setup,
        direction,
    )
    expires = T0 + timedelta(days=30)
    opportunity = to_opportunity(
        evaluation, opportunity_id="opp-42", episode_id="ep-42", expires_at=expires
    )
    assert opportunity is not None
    assert opportunity.opportunity_id == "opp-42"
    assert opportunity.episode_id == "ep-42"
    assert opportunity.market is Market.CRYPTO
    assert opportunity.primary_horizon == BUILTIN_PROFILES[1].primary_horizon
    assert opportunity.direction is direction
    assert opportunity.setup is setup
    assert opportunity.state is OpportunityState.TRIGGERED
    assert opportunity.expires_at == expires
    assert opportunity.trigger["rules_version"] == SETUP_RULES_VERSION
    assert opportunity.trigger["research_only"] == "true"
    assert opportunity.trigger["entry_zone_low"] == evaluation.geometry.entry_zone_low
    assert opportunity.invalidation["protective_stop"] == evaluation.geometry.protective_stop
    # 保护止损在 invalidation 里，不是"已成交止损"；数量/预算字段一律不出现。
    for forbidden in ("quantity", "notional", "budget", "leverage"):
        assert forbidden not in opportunity.trigger
        assert forbidden not in opportunity.invalidation


def test_to_opportunity_requires_ids() -> None:
    bars, levels, trend = FIXTURES[(PULLBACK, LONG)]
    evaluation = evaluate_trend_pullback(
        _inputs(bars, levels, trend, profile=BUILTIN_PROFILES[1], market=Market.CRYPTO), LONG
    )
    with pytest.raises(ValueError):
        to_opportunity(evaluation, opportunity_id="", episode_id="ep-1")


def test_evaluate_setups_returns_stable_order_for_all_combinations() -> None:
    """公共入口覆盖两规则×多空，且顺序稳定（扫描/回放要能逐组合核对）。"""
    bars, levels, trend = FIXTURES[(PULLBACK, LONG)]
    evaluations = evaluate_setups(
        _inputs(bars, levels, trend, profile=BUILTIN_PROFILES[1], market=Market.CRYPTO)
    )
    assert [(e.setup, e.direction) for e in evaluations] == [
        (PULLBACK, LONG),
        (PULLBACK, SHORT),
        (BREAKOUT, LONG),
        (BREAKOUT, SHORT),
    ]
    # 同一输入重复评估必须给出同样的业务结论（无隐藏状态）。
    again = evaluate_setups(
        _inputs(bars, levels, trend, profile=BUILTIN_PROFILES[1], market=Market.CRYPTO)
    )
    assert [e.state for e in again] == [e.state for e in evaluations]
    assert [e.reason for e in again] == [e.reason for e in evaluations]


# ---------------------------------------------------------------------------
# 7. 输入校验（金额禁 float / 时间 UTC / 序列自洽）
# ---------------------------------------------------------------------------


def test_float_price_is_rejected() -> None:
    """金额/价格禁 float：Bar 构造会拒绝，不得静默转成近似值。"""
    with pytest.raises(TypeError):
        Bar(index=0, open=1.0, high=2.0, low=0.5, close=1.5, closed_at=T0)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        Bar.from_ohlc(0, 1.0, 2.0, 0.5, 1.5, T0)  # type: ignore[arg-type]


def test_naive_datetime_is_rejected() -> None:
    """时间统一 UTC：naive datetime 明确拒绝，不静默补时区。"""
    with pytest.raises(ValueError):
        Bar.from_ohlc(0, "1", "2", "0.5", "1.5", datetime(2026, 1, 1))
    with pytest.raises(ValueError):
        SetupInputs(
            instrument=_instrument(Market.CRYPTO),
            profile=BUILTIN_PROFILES[1],
            as_of=datetime(2026, 1, 2),
            bars=PULLBACK_LONG_BARS,
            atr=[ATR] * len(PULLBACK_LONG_BARS),
            structure=StructureContext(StructureTrend.UP, PULLBACK_LONG_LEVELS),
        )


def test_inconsistent_bar_is_rejected() -> None:
    """坏值不静默归零：high < low、high 低于开收盘、非正价格一律拒绝。"""
    with pytest.raises(ValueError):
        Bar.from_ohlc(0, "10", "9", "8", "9.5", T0)
    with pytest.raises(ValueError):
        Bar.from_ohlc(0, "10", "10.5", "8", "11", T0)
    with pytest.raises(ValueError):
        Bar.from_ohlc(0, "0", "1", "0", "0.5", T0)


def test_atr_must_align_with_bars() -> None:
    with pytest.raises(ValueError):
        SetupInputs(
            instrument=_instrument(Market.CRYPTO),
            profile=BUILTIN_PROFILES[1],
            as_of=T0 + timedelta(days=10),
            bars=PULLBACK_LONG_BARS,
            atr=[ATR] * (len(PULLBACK_LONG_BARS) - 1),
            structure=StructureContext(StructureTrend.UP, PULLBACK_LONG_LEVELS),
        )


def test_bar_indices_must_be_dense_and_zero_based() -> None:
    """结构位用索引定位，所以序列索引必须从 0 连续；稀疏索引明确拒绝。"""
    sparse = (
        Bar.from_ohlc(0, "1", "2", "0.5", "1.5", T0 + timedelta(days=1)),
        Bar.from_ohlc(2, "1", "2", "0.5", "1.5", T0 + timedelta(days=2)),
    )
    with pytest.raises(ValueError):
        SetupInputs(
            instrument=_instrument(Market.CRYPTO),
            profile=BUILTIN_PROFILES[1],
            as_of=T0 + timedelta(days=10),
            bars=sparse,
            atr=[ATR, ATR],
            structure=StructureContext(StructureTrend.UP, ()),
        )


def test_level_confirmation_must_not_precede_its_bar() -> None:
    """结构位不可能在被确认之前存在：confirmed_at_index < bar_index 直接拒绝。"""
    with pytest.raises(ValueError):
        StructureLevel.of("support", "100", 5, 3, "impossible")


def test_level_rejects_float_price() -> None:
    with pytest.raises(TypeError):
        StructureLevel.of("support", 100.0, 1, 1)  # type: ignore[arg-type]
