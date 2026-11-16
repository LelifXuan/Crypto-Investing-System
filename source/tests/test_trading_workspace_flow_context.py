"""W3-C / P07.1 测试：A06 现货与合约成交参与度 + A07 OI/费率/基差（G-A06/G-A07）。

覆盖任务卡 W3-C-p07.1-flow-context 全部验收项：

G-A06（各窗 delta/CVD 累加手算一致；跨缺口连线 0 次；资产/产品/数量/USD 混用 0 次）
- 手算表逐窗 ``delta = buy - sell`` 精确一致（多组，含负值与全平窗）；
- 段内 CVD 累加与手算累计表精确一致；缺窗**重开 segment**，``compare`` 跨段拒绝；
- 现货 CVD 与永续 CVD 是两个对象；``FlowQuantity`` 跨 (asset, product, unit) 相加抛错；
- ``window_from_trades`` 复用 ``microstructure.aggregate_cvd_delta``，两条路径一致；
- 日线只聚合"完整 + 连续 + 同段"的 4h delta；OI 取边界（求和反例）；
- 四类反例（价格涨/跌 × 主动买/卖）均不得被写成确定资金流向；被动承接只提示身份未知。

G-A07（费率比例/百分比换算 100%；结算/预测/采样周期混用 0 次；OI 求和成流量 0 次）
- ``0.01`` percent 与 ``0.0001`` ratio 得到同一比例；``percent/100`` 与 ``ratio`` 双向互验；
- settled / predicted / sampled / unknown 标签分离；预测值不进已支付合计；
- ``funding_from_candle_row`` 拒绝把历史 OHLC 当已支付资金费；
- 不同结算周期只有"有合约定义 + 已结算"才归一，其余 ``not_comparable``；
- USD OI 变化精确分解为数量效应 + 价格效应；只有 USD OI 时反推被拒绝；
- 基差要求同标的/同时间/显式现货参考/期限；永续溢价不冒充年化基差；
- 拥挤分位只用此前样本，样本不足不给分位；拥挤只能收紧风险、方向不变。
"""

from __future__ import annotations

from decimal import Decimal
from fractions import Fraction

import pytest

from app.services.trading_workspace.flow_context import (
    DAILY_AGGREGATE_STATUS,
    DERIVED_METRICS,
    FLOW_AGGREGATION_RULES,
    FLOW_CONTEXT_VERSION,
    IDENTITY_TERMS,
    WINDOW_MS_4H,
    BasisProduct,
    BasisStatus,
    CrowdingStatus,
    CVDSegment,
    DailyFlowAggregate,
    FlowContext,
    FlowContextError,
    FlowProduct,
    FlowQuantity,
    FlowSide,
    FlowStrength,
    FlowUnit,
    FundingLabel,
    FundingNormalizationStatus,
    FundingObservation,
    FundingRateUnit,
    OpenInterestBoundary,
    ParticipationClaim,
    SupportState,
    TakerCVD,
    add_flow_quantities,
    apply_crowding_constraint,
    assess_crowding,
    attribute_usd_open_interest_change,
    classify_flow_side,
    compute_basis,
    daily_flow_aggregate,
    daily_open_interest_boundary,
    decompose_usd_open_interest_change,
    derived_metadata,
    flow_strength_change,
    funding_from_candle_row,
    funding_rate_fraction,
    funding_summary,
    normalize_funding,
    participation_reading,
    rolling_percentile,
    taker_cvd,
    usd_open_interest,
    window_delta,
    window_from_trades,
)

D = Decimal

DAY_MS = 86_400_000
#: 2023-11-14T00:00:00Z，同时对齐 4h 与自然日栅格（手算基准）。
DAY0 = 1_699_920_000_000
H4 = WINDOW_MS_4H

SPOT_KEY = "coinglass:BTC:participation:spot"
SWAP_KEY = "coinglass:BTC:participation:swap"


def _windows(deltas: list[tuple[str, str]], *, start: int = DAY0, gaps: set[int] | None = None):
    """按手算表构造窗口；``gaps`` 里的下标**跳过**（制造缺窗）。"""
    gaps = gaps or set()
    items, index = [], 0
    for offset, (buy, sell) in enumerate(deltas):
        open_ms = start + offset * H4
        if offset in gaps:
            continue
        items.append(
            {
                "open_ms": open_ms,
                "buy_usd": D(buy),
                "sell_usd": D(sell),
                "row_sha256": f"{offset:02x}" * 32,
            }
        )
        index += 1
    return items


# ---------------------------------------------------------------------------
# 1. G-A06 单窗 delta 手算表
# ---------------------------------------------------------------------------


def test_window_delta_matches_manual_table_exactly():
    """delta = buy - sell：正/负/零三种都精确，不取绝对值、不折叠。"""
    table = [
        ("100", "40", "60"),
        ("40", "100", "-60"),
        ("12.5", "12.5", "0"),
        ("0.000000000000000001", "0", "0.000000000000000001"),
        ("0", "123456789.123456789", "-123456789.123456789"),
    ]
    for buy, sell, expected in table:
        assert window_delta(D(buy), D(sell)) == D(expected)


def test_window_delta_rejects_float_int_str_and_negative():
    """金额禁 float/int/str；负数窗口不静默归零。"""
    for bad in (1.0, 1, "1"):
        with pytest.raises(FlowContextError) as info:
            window_delta(bad, D("0"))
        assert info.value.code == "flow_decimal_required"
    with pytest.raises(FlowContextError) as info:
        window_delta(D("-1"), D("0"))
    assert info.value.code == "flow_decimal_negative"


def test_classify_flow_side_and_strength_are_descriptive():
    assert classify_flow_side(D("5")) is FlowSide.NET_TAKER_BUY
    assert classify_flow_side(D("-5")) is FlowSide.NET_TAKER_SELL
    assert classify_flow_side(D("0")) is FlowSide.BALANCED
    assert flow_strength_change(D("10"), D("5")) is FlowStrength.STRENGTHENING
    assert flow_strength_change(D("5"), D("10")) is FlowStrength.WEAKENING
    assert flow_strength_change(D("5"), D("5")) is FlowStrength.FLAT
    assert flow_strength_change(D("-5"), D("5")) is FlowStrength.SIDE_FLIP
    assert flow_strength_change(D("5"), None) is FlowStrength.UNKNOWN
    assert flow_strength_change(D("0"), D("5")) is FlowStrength.UNKNOWN


# ---------------------------------------------------------------------------
# 2. G-A06 CVD 累加与缺窗分段
# ---------------------------------------------------------------------------


def test_cvd_cumulative_sum_matches_manual_table():
    """段内 CVD = 逐窗 delta 的累计；与手算表逐点精确一致。"""
    deltas = [("100", "40"), ("90", "30"), ("50", "150"), ("10", "10"), ("7", "3")]
    expected_delta = [D("60"), D("60"), D("-100"), D("0"), D("4")]
    expected_cvd = [D("60"), D("120"), D("20"), D("20"), D("24")]
    trace = taker_cvd(
        _windows(deltas),
        asset="BTC",
        product=FlowProduct.SPOT,
        unit=FlowUnit.USD_NOTIONAL,
        source_key=SPOT_KEY,
    )
    assert [p.delta for p in trace.points] == expected_delta
    assert [p.segment_cvd for p in trace.points] == expected_cvd
    assert trace.gap_count == 0
    assert len(trace.segments) == 1
    assert trace.segments[0].delta == D("24")
    assert trace.segments[0].bucket_count == 5
    # 同段两点差 = 中间窗口 delta 之和（与"两个累计值相减"同值但语义明确）。
    assert trace.compare(trace.points[0].close_ms, trace.points[4].close_ms) == D("-36")


def test_gap_restarts_segment_and_numeric_values_are_not_comparable():
    """缺窗必然新段：段首从本窗 delta 起算，跨段比较被拒绝（不连线）。"""
    deltas = [("100", "40"), ("90", "30"), ("50", "150"), ("10", "0")]
    trace = taker_cvd(
        _windows(deltas, gaps={1}),
        asset="BTC",
        product=FlowProduct.SPOT,
        unit=FlowUnit.USD_NOTIONAL,
        source_key=SPOT_KEY,
    )
    # 窗口 0、2、3 存在；2→3 连续，0→2 缺口。
    assert trace.gap_count == 1
    assert [p.segment_bucket_index for p in trace.points] == [0, 0, 1]
    assert [p.segment_cvd for p in trace.points] == [D("60"), D("-100"), D("-90")]
    first, second = trace.segments
    assert first.restart_reason.value == "capture_start"
    assert second.restart_reason.value == "coverage_gap"
    # 段 id 不同（锚定各自起点 + 原始行哈希），数值不可直接比较。
    assert first.segment_id != second.segment_id
    assert trace.points[0].segment_id != trace.points[1].segment_id
    with pytest.raises(FlowContextError) as info:
        trace.compare(trace.points[0].close_ms, trace.points[1].close_ms)
    assert info.value.code == "flow_cvd_cross_segment_comparison"
    # 段内仍可比较：窗口 2 → 3 = 该窗 delta。
    assert trace.compare(trace.points[1].close_ms, trace.points[2].close_ms) == D("10")


def test_segment_identity_changes_when_first_row_changes():
    """段 id 绑定起点与原始行哈希：同一 as_of 重放同输入 → 同 id（可回放）。"""
    deltas = [("100", "40"), ("90", "30")]
    kwargs = dict(
        asset="BTC", product=FlowProduct.SPOT, unit=FlowUnit.USD_NOTIONAL, source_key=SPOT_KEY
    )
    left = taker_cvd(_windows(deltas), **kwargs)
    right = taker_cvd(_windows(deltas), **kwargs)
    assert left.points[0].segment_id == right.points[0].segment_id
    assert left.input_digest == right.input_digest

    changed = _windows(deltas)
    changed[0]["row_sha256"] = "ff" * 32
    third = taker_cvd(changed, **kwargs)
    assert third.points[0].segment_id != left.points[0].segment_id
    assert third.input_digest != left.input_digest


def test_cvd_rejects_mixed_source_unordered_unambiguous_and_unaligned():
    """身份/时钟门禁：混源、乱序、重复、未对齐全部拒绝。"""
    kwargs = dict(
        asset="BTC", product=FlowProduct.SPOT, unit=FlowUnit.USD_NOTIONAL, source_key=SPOT_KEY
    )
    mixed = _windows([("1", "0"), ("1", "0")])
    mixed[1]["source_key"] = "coinglass:BTC:flow"
    with pytest.raises(FlowContextError) as info:
        taker_cvd(mixed, **kwargs)
    assert info.value.code == "flow_source_mixed"

    unordered = _windows([("1", "0"), ("1", "0")])
    unordered.reverse()
    with pytest.raises(FlowContextError) as info:
        taker_cvd(unordered, **kwargs)
    assert info.value.code == "flow_windows_unordered"

    duplicate = _windows([("1", "0"), ("1", "0")])
    duplicate[1]["open_ms"] = duplicate[0]["open_ms"]
    with pytest.raises(FlowContextError) as info:
        taker_cvd(duplicate, **kwargs)
    assert info.value.code == "flow_windows_ambiguous"

    unaligned = _windows([("1", "0")])
    unaligned[0]["open_ms"] = DAY0 + 1
    with pytest.raises(FlowContextError) as info:
        taker_cvd(unaligned, **kwargs)
    assert info.value.code == "flow_window_unaligned"


# ---------------------------------------------------------------------------
# 3. G-A06 资产/产品/单位串用 = 0
# ---------------------------------------------------------------------------


def test_flow_quantity_refuses_cross_scope_addition():
    """USD 名义额与币数量、现货与永续、BTC 与 ETH 都不可以相加。"""
    usd = FlowQuantity("BTC", FlowProduct.SPOT, FlowUnit.USD_NOTIONAL, D("10"))
    base = FlowQuantity("BTC", FlowProduct.SPOT, FlowUnit.BASE_QUANTITY, D("1"))
    perp = FlowQuantity("BTC", FlowProduct.PERPETUAL, FlowUnit.USD_NOTIONAL, D("10"))
    eth = FlowQuantity("ETH", FlowProduct.SPOT, FlowUnit.USD_NOTIONAL, D("10"))
    for other in (base, perp, eth):
        with pytest.raises(FlowContextError) as info:
            add_flow_quantities(usd, other)
        assert info.value.code == "flow_quantity_scope_mismatch"
    assert add_flow_quantities(usd, usd).value == D("20")


def test_flow_quantity_rejects_bool_float_and_bad_scope():
    with pytest.raises(FlowContextError) as info:
        FlowQuantity("BTC", FlowProduct.SPOT, FlowUnit.USD_NOTIONAL, 1.5)
    assert info.value.code == "flow_decimal_required"
    with pytest.raises(FlowContextError) as info:
        FlowQuantity("BTC", "SPOT", FlowUnit.USD_NOTIONAL, D("1"))
    assert info.value.code == "flow_product_scope_invalid"
    with pytest.raises(FlowContextError) as info:
        FlowQuantity("BTC", FlowProduct.SPOT, "usd", D("1"))
    assert info.value.code == "flow_unit_invalid"


def test_window_from_trades_reuses_microstructure_aggregation():
    """逐笔路径与窗口路径给同一个 delta（复用 aggregate_cvd_delta，无第二套口径）."""
    trades = [
        {"price": "100", "size": "3", "side": "buy"},
        {"price": "101", "size": "1", "side": "sell"},
        {"price": "99", "size": "2", "side": "sell"},
        {"price": "100", "size": "4", "side": "buy"},
    ]
    window, quantity = window_from_trades(
        DAY0,
        trades,
        asset="BTC",
        product=FlowProduct.PERPETUAL,
        unit=FlowUnit.CONTRACT_COUNT,
    )
    assert (window.buy, window.sell, window.trade_count) == (D("7"), D("3"), 4)
    assert window.delta == D("4")
    assert quantity.value == D("4")
    assert quantity.unit is FlowUnit.CONTRACT_COUNT
    assert window_delta(window.buy, window.sell) == window.delta


def test_spot_and_perpetual_cvd_are_separate_objects_with_own_units():
    """现货 USD CVD 与永续 USD CVD 分储分释；FlowContext 不提供合并字段。"""
    spot = taker_cvd(
        _windows([("100", "40"), ("90", "30")]),
        asset="BTC",
        product=FlowProduct.SPOT,
        unit=FlowUnit.USD_NOTIONAL,
        source_key=SPOT_KEY,
    )
    perp = taker_cvd(
        _windows([("1000", "1400"), ("90", "30")]),
        asset="BTC",
        product=FlowProduct.PERPETUAL,
        unit=FlowUnit.USD_NOTIONAL,
        source_key=SWAP_KEY,
    )
    assert spot.product is FlowProduct.SPOT
    assert perp.product is FlowProduct.PERPETUAL
    assert spot.segments[0].delta == D("120")
    assert perp.segments[0].delta == D("-340")  # (1000-1400) + (90-30)
    context = FlowContext(asset="BTC", spot_cvd=spot, perpetual_cvd=perp)
    units = context.metric_units
    assert units["spot_cvd_product"] == "SPOT"
    assert units["perpetual_cvd_product"] == "PERPETUAL"
    assert not hasattr(context, "combined_cvd")
    assert not hasattr(context, "net_flow")
    metadata = context.as_metadata()
    assert metadata["spot_cvd"]["product"] == "SPOT"
    assert metadata["perpetual_cvd"]["product"] == "PERPETUAL"


def test_flow_context_rejects_product_and_asset_swaps():
    """把永续序列塞进 spot_cvd、或资产不一致，都必须被拒绝。"""
    perp = taker_cvd(
        _windows([("1", "0")]),
        asset="BTC",
        product=FlowProduct.PERPETUAL,
        unit=FlowUnit.USD_NOTIONAL,
        source_key=SWAP_KEY,
    )
    with pytest.raises(FlowContextError) as info:
        FlowContext(asset="BTC", spot_cvd=perp)
    assert info.value.code == "flow_product_scope_invalid"

    spot = taker_cvd(
        _windows([("1", "0")]),
        asset="BTC",
        product=FlowProduct.SPOT,
        unit=FlowUnit.USD_NOTIONAL,
        source_key=SPOT_KEY,
    )
    with pytest.raises(FlowContextError) as info:
        FlowContext(asset="ETH", spot_cvd=spot)
    assert info.value.code == "flow_asset_mismatch"


def test_taker_cvd_rejects_product_unit_and_asset_type_confusion():
    windows = _windows([("1", "0")])
    for product, unit, code in (
        ("SPOT", FlowUnit.USD_NOTIONAL, "flow_product_scope_invalid"),
        (FlowProduct.SPOT, "usd", "flow_unit_invalid"),
    ):
        with pytest.raises(FlowContextError) as info:
            taker_cvd(
                windows,
                asset="BTC",
                product=product,
                unit=unit,
                source_key=SPOT_KEY,
            )
        assert info.value.code == code
    with pytest.raises(FlowContextError) as info:
        taker_cvd(
            windows,
            asset="",
            product=FlowProduct.SPOT,
            unit=FlowUnit.USD_NOTIONAL,
            source_key=SPOT_KEY,
        )
    assert info.value.code == "flow_asset_invalid"


# ---------------------------------------------------------------------------
# 4. G-A06 日线聚合（flow 求和 / OI 边界 / 费率不照搬）
# ---------------------------------------------------------------------------


def test_daily_flow_aggregates_only_complete_contiguous_same_segment():
    """6 个完整连续同段 4h 窗口才求和；缺一窗整日不给数。"""
    complete = [("100", "40")] * 6
    trace = taker_cvd(
        _windows(complete),
        asset="BTC",
        product=FlowProduct.SPOT,
        unit=FlowUnit.USD_NOTIONAL,
        source_key=SPOT_KEY,
    )
    (day,) = daily_flow_aggregate(trace)
    assert day.status == "complete"
    assert day.delta == D("360")  # 6 * 60
    assert day.covered_windows == day.required_windows == 6
    assert day.complete is True

    gapped = taker_cvd(
        _windows(complete, gaps={3}),
        asset="BTC",
        product=FlowProduct.SPOT,
        unit=FlowUnit.USD_NOTIONAL,
        source_key=SPOT_KEY,
    )
    (partial,) = daily_flow_aggregate(gapped)
    # 缺窗同时也是段边界：日聚合优先报 cross_segment_boundary（段值不可比）。
    assert partial.status == "cross_segment_boundary"
    assert partial.delta is None  # 缺窗不填零、不给部分和
    assert partial.missing_open_ms == (DAY0 + 3 * H4,)

    split = taker_cvd(
        _windows(complete[:3] + complete[3:], gaps={2}),
        asset="BTC",
        product=FlowProduct.SPOT,
        unit=FlowUnit.USD_NOTIONAL,
        source_key=SPOT_KEY,
    )
    (cross,) = daily_flow_aggregate(split)
    assert cross.status in {"cross_segment_boundary", "incomplete_coverage"}
    assert cross.delta is None


def test_daily_flow_reports_empty_day_instead_of_dropping_it():
    """显式要求空日 → 如实 ``empty``，不让缺失日从结果里消失。"""
    trace = taker_cvd(
        _windows([("100", "40")] * 6),
        asset="BTC",
        product=FlowProduct.SPOT,
        unit=FlowUnit.USD_NOTIONAL,
        source_key=SPOT_KEY,
    )
    rows = daily_flow_aggregate(trace, day_open_ms=[DAY0, DAY0 + DAY_MS])
    assert [row.status for row in rows] == ["complete", "empty"]
    assert rows[1].delta is None and rows[1].covered_windows == 0
    assert set(DAILY_AGGREGATE_STATUS) >= {"complete", "incomplete_coverage", "empty"}


def test_open_interest_daily_boundary_is_not_a_sum():
    """OI 取边界：``change = 末窗 close - 首窗 open``，绝不是 6 个窗口相加。"""
    windows = [
        {
            "open_ms": DAY0 + i * H4,
            "open": D(100 + i),
            "high": D(101 + i),
            "low": D(99 + i),
            "close": D(100 + i),
        }
        for i in range(6)
    ]
    (day,) = daily_open_interest_boundary(windows)
    assert day.status == "complete"
    assert day.open_quantity == D("100")
    assert day.close_quantity == D("105")
    assert day.change_quantity == D("5")
    assert day.change_quantity != D("615")  # 6 窗求和的反例
    assert day.contiguous is True


def test_open_interest_boundary_marks_gap_without_imputing():
    """缺窗时仍给两个边界状态，但 ``contiguous=False`` 明示不是连续存量。"""
    windows = [
        {"open_ms": DAY0 + i * H4, "open": D(100), "high": D(100), "low": D(100), "close": D(100)}
        for i in (0, 1, 4, 5)
    ]
    (day,) = daily_open_interest_boundary(windows)
    assert day.status == "partial"
    assert day.contiguous is False
    assert day.open_quantity == D("100") and day.close_quantity == D("100")
    assert day.change_quantity == D("0")
    assert day.covered_windows == 4 and day.required_windows == 6


def test_open_interest_candle_rejects_inconsistent_ohlc():
    """坏值不静默归零：high/low 与 open/close 冲突直接拒绝。"""
    with pytest.raises(FlowContextError) as info:
        daily_open_interest_boundary(
            [{"open_ms": DAY0, "open": D(10), "high": D(5), "low": D(1), "close": D(9)}]
        )
    assert info.value.code == "flow_oi_bucket_invalid"
    with pytest.raises(FlowContextError) as info:
        daily_open_interest_boundary(
            [{"open_ms": DAY0, "open": D(1), "high": D(10), "low": D(-1), "close": D(1)}]
        )
    assert info.value.code == "flow_decimal_negative"


# ---------------------------------------------------------------------------
# 5. G-A06 四类反例：价格涨跌 × 主动买卖都不得写成确定资金流向
# ---------------------------------------------------------------------------


FOUR_CASES = [
    (
        "up",
        D("50"),
        D("20"),
        SupportState.UNKNOWN,
        ParticipationClaim.SPOT_ACTIVE_BUYING_STRENGTHENING_PRICE_UP,
    ),
    (
        "down",
        D("50"),
        D("20"),
        SupportState.UNKNOWN,
        ParticipationClaim.SPOT_ACTIVE_BUYING_PRICE_DOWN_MULTI_READING,
    ),
    (
        "up",
        D("-50"),
        D("-20"),
        SupportState.UNKNOWN,
        ParticipationClaim.SPOT_ACTIVE_SELLING_PRICE_UP_POSSIBLE_ABSORPTION,
    ),
    (
        "down",
        D("-50"),
        D("-20"),
        SupportState.BROKEN,
        ParticipationClaim.SPOT_ACTIVE_SELLING_PRICE_DOWN_SUPPORT_BROKEN,
    ),
]


@pytest.mark.parametrize("direction,delta,prior,support,claim", FOUR_CASES)
def test_four_price_flow_combinations_never_assert_certain_capital_flow(
    direction, delta, prior, support, claim
):
    """价格涨跌 × 主动买卖四种组合：都给描述性解释码，且三条断言恒为 False。"""
    price_change = D("5") if direction == "up" else D("-5")
    reading = participation_reading(
        asset="BTC",
        price_change=price_change,
        spot_delta=delta,
        spot_prior_delta=prior,
        swap_delta=D("12"),
        open_interest_change=D("3"),
        support_state=support,
    )
    assert reading.price_direction == direction
    assert claim in reading.claims
    assert reading.identifies_large_fund is False
    assert reading.confirms_accumulation is False
    assert reading.asserts_certain_capital_flow is False
    assert reading.swap.asserts_new_long_short is False
    assert reading.swap.identifies_large_fund is False
    for statement in reading.statements:
        for term in IDENTITY_TERMS:
            assert term not in statement
    payload = reading.as_dict()
    assert payload["asserts_certain_capital_flow"] is False
    assert payload["open_interest_change"] == "3"


def test_active_selling_with_intact_support_only_hints_possible_absorption():
    """主动卖出 + 支撑未破：只说"可能有被动承接"，不说身份/吸筹。"""
    reading = participation_reading(
        asset="BTC",
        price_change=D("-1"),
        spot_delta=D("-80"),
        spot_prior_delta=D("-20"),
        support_state=SupportState.INTACT,
    )
    assert reading.hints_possible_passive_absorption is True
    assert reading.identifies_large_fund is False
    assert reading.confirms_accumulation is False
    joined = " ".join(reading.statements + reading.caveats)
    assert "可能" in joined
    for term in IDENTITY_TERMS:
        assert term not in joined


def test_active_selling_with_unknown_support_does_not_claim_breakdown():
    """支撑状态未知：不说破位，也不说承接（只描述主动卖出事实）。"""
    reading = participation_reading(
        asset="BTC",
        price_change=D("-2"),
        spot_delta=D("-30"),
        support_state=SupportState.UNKNOWN,
    )
    assert reading.claims == (ParticipationClaim.SPOT_ACTIVE_SELLING_SUPPORT_UNKNOWN_MULTI_READING,)
    assert reading.hints_possible_passive_absorption is False
    assert "破位" not in " ".join(reading.statements)


def test_swap_participation_is_listed_separately_from_spot_conclusion():
    """合约参与/OI 变化另列：不受现货结论影响，也没数据时不视为零参与。"""
    without_swap = participation_reading(
        asset="BTC",
        price_change=D("3"),
        spot_delta=D("40"),
        spot_prior_delta=D("10"),
    )
    assert without_swap.swap.side is None
    assert without_swap.swap.strength is FlowStrength.UNKNOWN
    assert "不视为零参与" in without_swap.swap.note
    assert without_swap.open_interest_change is None

    with_swap = participation_reading(
        asset="BTC",
        price_change=D("3"),
        spot_delta=D("40"),
        spot_prior_delta=D("10"),
        swap_delta=D("-25"),
        swap_prior_delta=D("-10"),
        open_interest_change=D("100"),
    )
    assert with_swap.swap.side is FlowSide.NET_TAKER_SELL
    assert with_swap.swap.strength is FlowStrength.STRENGTHENING
    assert with_swap.open_interest_change == D("100")
    assert with_swap.spot_side is FlowSide.NET_TAKER_BUY


def test_participation_reading_rejects_bad_support_state_and_float_prices():
    with pytest.raises(FlowContextError) as info:
        participation_reading(
            asset="BTC", price_change=D("1"), spot_delta=D("1"), support_state="intact"
        )
    assert info.value.code == "flow_support_state_invalid"
    with pytest.raises(FlowContextError) as info:
        participation_reading(asset="BTC", price_change=1.0, spot_delta=D("1"))
    assert info.value.code == "flow_decimal_required"


# ---------------------------------------------------------------------------
# 6. G-A07 资金费率：比例/百分比单位换算
# ---------------------------------------------------------------------------


def test_percent_and_ratio_units_convert_to_the_same_fraction():
    """0.01% 与 0.0001 是同一个比例；这是 G-A07 的核心换算样例。"""
    percent = funding_rate_fraction(D("0.01"), FundingRateUnit.PERCENT)
    ratio = funding_rate_fraction(D("0.0001"), FundingRateUnit.RATIO)
    assert percent == ratio == D("0.0001")
    assert funding_rate_fraction(D("0.01"), "percent") == D("0.0001")
    assert funding_rate_fraction(D("-0.01"), "percent") == D("-0.0001")
    # 比例口径不做任何缩放：0.01 ratio 就是 1%，不是 0.01%。
    assert funding_rate_fraction(D("0.01"), FundingRateUnit.RATIO) == D("0.01")


def test_funding_rate_fraction_rejects_float_and_unknown_unit():
    with pytest.raises(FlowContextError) as info:
        funding_rate_fraction(0.0001, FundingRateUnit.RATIO)
    assert info.value.code == "flow_decimal_required"
    with pytest.raises(FlowContextError) as info:
        funding_rate_fraction(D("0.0001"), "bps")
    assert info.value.code == "funding_unit_invalid"


def _funding(label, *, unit=FundingRateUnit.PERCENT, value="0.01", interval=480, settle=None):
    return FundingObservation(
        asset="BTC",
        product=FlowProduct.PERPETUAL,
        rate_native=D(value),
        unit=unit,
        interval_minutes=interval,
        label=label,
        settlement_at_ms=settle,
    )


def test_observation_keeps_native_value_unit_interval_and_label():
    """原生值/单位/结算周期/标签都保留；settled 必须带结算时刻。"""
    settled = _funding(FundingLabel.SETTLED, settle=DAY0)
    assert settled.rate_native == D("0.01")
    assert settled.unit is FundingRateUnit.PERCENT
    assert settled.interval_minutes == 480
    assert settled.fraction == D("0.0001")
    assert settled.is_paid is True
    allowed = {item.value for item in FundingLabel}
    assert allowed == {"settled", "predicted", "sampled", "unknown"}

    with pytest.raises(FlowContextError) as info:
        _funding(FundingLabel.SETTLED)
    assert info.value.code == "funding_settlement_clock_missing"


def test_funding_summary_separates_paid_from_predicted_and_sampled():
    """已支付合计只含 settled；predicted/sampled/unknown 分别计数，永不混入。"""
    observations = [
        _funding(FundingLabel.SETTLED, value="0.01", settle=DAY0),
        _funding(FundingLabel.SETTLED, value="-0.005", settle=DAY0 + 8 * 3_600_000),
        _funding(FundingLabel.PREDICTED, value="0.02"),
        _funding(FundingLabel.SAMPLED, value="0.001", interval=60),
    ]
    summary = funding_summary(observations)
    assert summary.status == "ready"
    assert summary.settled_count == 2
    assert summary.settled_total == D("0.00005")  # 0.0001 + (-0.00005)
    assert summary.paid_total == summary.settled_total
    assert summary.predicted_fractions == (D("0.0002"),)
    assert summary.sampled_count == 1
    assert summary.unknown_count == 0
    # 预测窗沿用 8h 周期、采样窗是 1h：两组的周期差异如实登记，不参与已支付合计。
    assert summary.unsettled_intervals == (60, 480)
    assert summary.interval_minutes == 480
    assert summary.unsettled_mixed_intervals is True
    assert D("0.0002") not in (summary.settled_total,)
    # 已支付合计只含 settled：把预测值加进去会得到 0.00025，这里必须是 0.00005。
    assert summary.settled_total != D("0.00025")


def test_funding_summary_refuses_mixed_assets_and_intervals():
    with pytest.raises(FlowContextError) as info:
        funding_summary(
            [
                _funding(FundingLabel.SETTLED, settle=DAY0),
                FundingObservation(
                    asset="ETH",
                    product=FlowProduct.PERPETUAL,
                    rate_native=D("0.01"),
                    unit=FundingRateUnit.PERCENT,
                    interval_minutes=480,
                    label=FundingLabel.SETTLED,
                    settlement_at_ms=DAY0,
                ),
            ]
        )
    assert info.value.code == "funding_scope_mixed"

    mixed = funding_summary(
        [
            _funding(FundingLabel.SETTLED, settle=DAY0, interval=480),
            _funding(FundingLabel.SETTLED, settle=DAY0 + 3_600_000, interval=60),
        ]
    )
    assert mixed.status == "not_comparable_mixed_intervals"
    assert mixed.settled_total is None


def test_funding_from_ohlc_row_is_rejected():
    """历史 OHLC 不是已支付资金费：只有 K 线的行必须被拒绝。"""
    with pytest.raises(FlowContextError) as info:
        funding_from_candle_row(
            {"open": "1", "high": "2", "low": "0.5", "close": "1.5", "open_ms": DAY0}
        )
    assert info.value.code == "funding_from_ohlc_rejected"
    assert "history_ohlc" in info.value.detail

    observation = funding_from_candle_row(
        {"funding_rate": D("0.01"), "open": "1", "high": "2", "low": "0.5", "close": "1.5"},
        asset="BTC",
        product=FlowProduct.PERPETUAL,
        unit=FundingRateUnit.PERCENT,
        interval_minutes=480,
        label=FundingLabel.SETTLED,
        settlement_at_ms=DAY0,
    )
    assert observation.fraction == D("0.0001")


# ---------------------------------------------------------------------------
# 7. G-A07 费率周期归一（只有合约定义 + 已结算才缩放）
# ---------------------------------------------------------------------------


def test_normalize_funding_scales_only_settled_contract_defined_rates():
    settled_8h = _funding(FundingLabel.SETTLED, settle=DAY0, interval=480)
    native = normalize_funding(
        settled_8h, target_interval_minutes=480, contract_interval_minutes=480
    )
    assert native.status is FundingNormalizationStatus.NATIVE
    assert native.fraction == D("0.0001")
    assert native.scaling_factor == D("1")

    scaled = normalize_funding(
        settled_8h, target_interval_minutes=60, contract_interval_minutes=480
    )
    assert scaled.status is FundingNormalizationStatus.SCALED
    assert scaled.fraction == D("0.0001") / 8
    assert scaled.scaling_factor == D("0.125")


def test_normalize_funding_refuses_unsettled_missing_definition_and_mismatch():
    predicted = _funding(FundingLabel.PREDICTED, interval=60)
    result = normalize_funding(predicted, target_interval_minutes=480, contract_interval_minutes=60)
    assert result.status is FundingNormalizationStatus.NOT_COMPARABLE
    assert result.fraction is None
    assert result.reason == "unsettled_rate_not_normalizable"

    sampled = _funding(FundingLabel.SAMPLED, interval=60)
    assert (
        normalize_funding(sampled, target_interval_minutes=480, contract_interval_minutes=60).status
        is FundingNormalizationStatus.NOT_COMPARABLE
    )

    settled = _funding(FundingLabel.SETTLED, settle=DAY0, interval=480)
    missing = normalize_funding(settled, target_interval_minutes=480)
    assert missing.status is FundingNormalizationStatus.NOT_COMPARABLE
    assert missing.reason == "missing_contract_interval_definition"

    mismatch = normalize_funding(settled, target_interval_minutes=480, contract_interval_minutes=60)
    assert mismatch.status is FundingNormalizationStatus.NOT_COMPARABLE
    assert mismatch.reason == "rate_period_does_not_match_contract_definition"


# ---------------------------------------------------------------------------
# 8. G-A07 存量 vs 流量：OI 不是求和，USD OI 不能反推新增合约
# ---------------------------------------------------------------------------


def test_usd_open_interest_is_a_derived_valuation_of_quantity():
    assert usd_open_interest(D("2"), D("100")) == D("200")
    assert usd_open_interest(D("3"), D("50"), contract_multiplier=D("10")) == D("1500")
    with pytest.raises(FlowContextError) as info:
        usd_open_interest(D("1"), D("0"))
    assert info.value.code == "flow_decimal_not_positive"


def test_usd_open_interest_change_decomposes_into_quantity_and_price_effects():
    """USD OI 上涨可以完全来自标记价：数量效应与价格效应必须分开。"""
    price_only = decompose_usd_open_interest_change(
        open_quantity=D("100"),
        close_quantity=D("100"),
        open_mark_price=D("10"),
        close_mark_price=D("12"),
    )
    assert price_only.status == "ready"
    assert price_only.quantity_effect == D("0")
    assert price_only.price_effect == D("200")
    assert price_only.usd_change == D("200")
    assert price_only.quantity_change == D("0")

    both = decompose_usd_open_interest_change(
        open_quantity=D("100"),
        close_quantity=D("150"),
        open_mark_price=D("10"),
        close_mark_price=D("12"),
    )
    assert both.quantity_effect == D("600")  # (150-100)*12
    assert both.price_effect == D("200")  # 100*(12-10)
    assert both.usd_change == both.quantity_effect + both.price_effect == D("800")

    missing = decompose_usd_open_interest_change(
        open_quantity=D("100"),
        close_quantity=D("90"),
        open_mark_price=D("0"),
        close_mark_price=D("12"),
    )
    assert missing.status == "undefined_reference_price"
    assert missing.usd_change is None
    assert missing.quantity_change == D("-10")


def test_usd_only_open_interest_attribution_is_refused():
    """只有价格与 USD OI 时，禁止反推新增合约或多空归属。"""
    with pytest.raises(FlowContextError) as info:
        attribute_usd_open_interest_change(usd_open=D("1000"), usd_close=D("1200"))
    assert info.value.code == "oi_usd_only_attribution_forbidden"


def test_open_interest_metadata_declares_stock_not_flow():
    by_name = {item.metric: item for item in DERIVED_METRICS}
    assert by_name["open_interest_quantity"].stock_or_flow == "stock"
    assert by_name["open_interest_quantity"].unit == FlowUnit.BASE_QUANTITY.value
    assert by_name["open_interest_usd"].stock_or_flow == "stock"
    assert by_name["taker_delta"].stock_or_flow == "flow"
    assert by_name["funding_rate"].aggregation == "never_aggregated_across_intervals_or_labels"
    rules = FLOW_AGGREGATION_RULES
    assert "no_sum" in rules["open_interest"]
    assert "never_aggregated" in rules["funding_rate"]


def test_derived_metadata_is_versioned_and_complete():
    metadata = derived_metadata()
    assert metadata["version"] == FLOW_CONTEXT_VERSION
    assert metadata["precision"] == "50"
    assert metadata["rounding"] == "ROUND_HALF_EVEN"
    metrics = {item["metric"] for item in metadata["metrics"]}
    assert {
        "taker_delta",
        "spot_cvd",
        "perpetual_cvd",
        "daily_flow_delta",
        "open_interest_quantity",
        "open_interest_usd",
        "funding_rate",
        "basis_ratio",
        "annualized_basis",
        "crowding_percentile",
    } <= metrics
    for item in metadata["metrics"]:
        assert item["unit"] and item["aggregation"] and item["gap_policy"]
        assert item["kind"] in {"flow", "stock", "rate", "ratio"}
    assert "certain_capital_flow_direction" in metadata["non_claims"]


# ---------------------------------------------------------------------------
# 9. G-A07 基差：同标的/同时间/现货参考/期限
# ---------------------------------------------------------------------------


def _basis(**overrides):
    payload = dict(
        asset="BTC",
        spot_asset="BTC",
        futures_asset="BTC",
        spot_reference="okx:BTC-USDT",
        spot_price=D("100"),
        futures_price=D("103"),
        spot_observed_ms=DAY0,
        futures_observed_ms=DAY0,
        product=BasisProduct.DATED,
        expiry_ms=DAY0 + 90 * DAY_MS,
    )
    payload.update(overrides)
    return compute_basis(**payload)


def test_basis_ratio_and_annualization_match_manual_values():
    reading = _basis()
    assert reading.status is BasisStatus.READY
    assert reading.basis_ratio == D("0.03")
    assert reading.basis_bps == D("300")
    assert reading.days_to_expiry == D("90")
    # 3% / 90 天 × 365 天，线性年化。参考值用 Fraction 精确有理数独立计算，
    # 相对误差 <= 1e-45（Decimal → Fraction 是无损转换，不受 context 影响）。
    reference = Fraction(3, 100) * Fraction(365 * DAY_MS, 90 * DAY_MS)
    observed = Fraction(reading.annualized_basis)
    assert abs(observed - reference) / abs(reference) <= Fraction(1, 10**45)
    assert reading.usable is True


def test_basis_requires_same_asset_time_and_explicit_spot_reference():
    with pytest.raises(FlowContextError) as info:
        _basis(spot_asset="ETH")
    assert info.value.code == "basis_asset_mismatch"
    with pytest.raises(FlowContextError) as info:
        _basis(futures_asset="BTC-USDT-SWAP")
    assert info.value.code == "basis_asset_mismatch"
    with pytest.raises(FlowContextError) as info:
        _basis(spot_reference="")
    assert info.value.code == "basis_spot_reference_missing"

    stale = _basis(spot_observed_ms=DAY0 - 60_000)
    assert stale.status is BasisStatus.TIME_MISMATCH
    assert stale.basis_ratio is None and stale.annualized_basis is None

    zero = _basis(spot_price=D("0"))
    assert zero.status is BasisStatus.UNDEFINED_REFERENCE
    assert zero.basis_ratio is None


def test_perpetual_premium_is_never_reported_as_annualized_basis():
    """永续溢价：可以给 premium 比例，但年化恒为 None 且状态明确。"""
    reading = _basis(product=BasisProduct.PERPETUAL, expiry_ms=None)
    assert reading.status is BasisStatus.PERPETUAL_PREMIUM_NOT_DATED
    assert reading.basis_ratio == D("0.03")
    assert reading.annualized_basis is None
    assert reading.expiry_ms is None


def test_dated_basis_without_expiry_has_no_annualization():
    reading = _basis(expiry_ms=None)
    assert reading.status is BasisStatus.MISSING_TERM
    assert reading.basis_ratio == D("0.03")
    assert reading.annualized_basis is None
    assert reading.days_to_expiry is None

    expired = _basis(expiry_ms=DAY0)
    assert expired.status is BasisStatus.EXPIRED_CONTRACT
    assert expired.annualized_basis is None


# ---------------------------------------------------------------------------
# 10. G-A07 拥挤度：只用此前样本的分位 + 只能收紧风险
# ---------------------------------------------------------------------------


def test_rolling_percentile_uses_only_prior_samples():
    prior = [D(item) for item in ("1", "2", "3", "4")]
    assert rolling_percentile(prior, D("4"), min_samples=4) == D("1")
    assert rolling_percentile(prior, D("2"), min_samples=4) == D("0.5")
    assert rolling_percentile(prior, D("0"), min_samples=4) == D("0")
    # 样本不足 → None（不套固定阈值、不给默认分位）。
    assert rolling_percentile(prior, D("4"), min_samples=5) is None
    # 分位定义是 count(sample <= value)/n：不给"当前样本自己"一票的形态由
    # 调用方保证（prior 严格早于当前观测），这里只需要结果单调不回退。
    assert rolling_percentile(prior + [D("4")], D("4"), min_samples=4) == D("1")


def test_assess_crowding_reports_method_and_no_fixed_threshold():
    prior = [D(item) for item in ("0.0001", "0.0002", "0.0003")]
    low = assess_crowding(prior, D("0.0001"), min_samples=3)
    high = assess_crowding(prior, D("0.01"), min_samples=3)
    assert low.status is CrowdingStatus.READY
    assert high.percentile == D("1")
    assert high.fixed_threshold_applied is False
    assert high.cross_asset_threshold_applied is False
    assert high.research_only is True
    thin = assess_crowding(prior, D("0.01"), min_samples=20)
    assert thin.status is CrowdingStatus.INSUFFICIENT_SAMPLE
    assert thin.percentile is None


def test_crowding_can_only_tighten_risk_and_never_flip_direction():
    crowding = assess_crowding(
        [D(item) for item in ("0.0001", "0.0002", "0.0003")],
        D("0.0003"),
        min_samples=3,
    )
    result = apply_crowding_constraint("long", crowding)
    assert result.direction == "long"
    assert result.flips_direction is False
    assert result.tightened is True
    assert result.risk_scale < D("1")
    assert result.status == "tightened"

    floor = apply_crowding_constraint("short", crowding, min_risk_scale=D("0.75"))
    assert floor.direction == "short"
    assert floor.risk_scale == D("0.75")

    missing = apply_crowding_constraint("long", None)
    assert missing.risk_scale == D("1")
    assert missing.flips_direction is False
    assert missing.status == "no_evidence"

    thin = apply_crowding_constraint("long", assess_crowding([D("1")], D("2"), min_samples=20))
    assert thin.risk_scale == D("1")
    assert thin.status == CrowdingStatus.INSUFFICIENT_SAMPLE.value


# ---------------------------------------------------------------------------
# 11. 口径/类型门禁与可回放性
# ---------------------------------------------------------------------------


def test_epoch_ms_and_decimal_gates_reject_float_bool_and_str():
    from app.services.trading_workspace import flow_context as module

    for bad in (1.7, "1", True):
        with pytest.raises(FlowContextError) as info:
            module._epoch_ms("open_ms", bad)
        assert info.value.code == "flow_epoch_ms_required"
    with pytest.raises(FlowContextError) as info:
        module._epoch_ms("open_ms", -1)
    assert info.value.code == "flow_epoch_ms_negative"
    with pytest.raises(FlowContextError) as info:
        module._decimal("value", D("NaN"))
    assert info.value.code == "flow_decimal_not_finite"


def test_cvd_result_is_deterministic_and_metadata_carries_scope():
    windows = _windows([("100", "40"), ("90", "30"), ("50", "150")])
    kwargs = dict(
        asset="BTC", product=FlowProduct.SPOT, unit=FlowUnit.USD_NOTIONAL, source_key=SPOT_KEY
    )
    first = taker_cvd(windows, **kwargs)
    second = taker_cvd(windows, **kwargs)
    assert first == second
    metadata = first.as_metadata()
    assert metadata["product"] == "SPOT"
    assert metadata["unit"] == FlowUnit.USD_NOTIONAL.value
    assert metadata["segments"] == 1
    assert metadata["gap_count"] == "0"
    assert metadata["version"] == FLOW_CONTEXT_VERSION
    assert isinstance(first, TakerCVD)
    assert all(isinstance(item, CVDSegment) for item in first.segments)


def test_daily_aggregate_and_boundary_types_are_exported():
    assert DailyFlowAggregate is not None
    assert OpenInterestBoundary is not None


# ---------------------------------------------------------------------------
# 12. 与既有参与度解析器的只读对接（复用而非重写）
# ---------------------------------------------------------------------------


def test_accepts_real_parser_bucket_schemas():
    """``TakerBucket`` / ``QuantityOIBucket`` 可直接传入：字段别名映射成功。"""
    from app.schemas.research_participation import QuantityOIBucket, TakerBucket

    digest_a, digest_b = "ab" * 32, "cd" * 32
    takers = [
        TakerBucket(
            open_ms=DAY0 + index * H4,
            buy_usd=D("100"),
            sell_usd=D("40"),
            row_sha256=digest_a,
        )
        for index in range(3)
    ]
    trace = taker_cvd(
        takers,
        asset="BTC",
        product=FlowProduct.SPOT,
        unit=FlowUnit.USD_NOTIONAL,
        source_key=SPOT_KEY,
    )
    assert [point.delta for point in trace.points] == [D("60")] * 3
    assert [point.segment_cvd for point in trace.points] == [D("60"), D("120"), D("180")]
    assert trace.points[0].row_digest == digest_a

    oi_rows = [
        QuantityOIBucket(
            open_ms=DAY0 + index * H4,
            open=D(100),
            high=D(110),
            low=D(90),
            close=D(100 + index),
            row_sha256=digest_b,
        )
        for index in range(6)
    ]
    (day,) = daily_open_interest_boundary(oi_rows)
    assert day.status == "complete"
    assert day.open_quantity == D("100")
    assert day.close_quantity == D("105")
    assert day.change_quantity == D("5")


def test_parser_schema_rejects_our_bad_oi_fixture_too():
    """反向核验：坏 OHLC 在解析器与 flow_context 两侧都被拒绝（口径一致）。"""
    from pydantic import ValidationError

    from app.schemas.research_participation import QuantityOIBucket

    with pytest.raises(ValidationError):
        QuantityOIBucket(
            open_ms=DAY0,
            open=D(100),
            high=D(101),
            low=D(99),
            close=D(105),
            row_sha256="ef" * 32,
        )
    with pytest.raises(FlowContextError) as info:
        daily_open_interest_boundary(
            [{"open_ms": DAY0, "open": D(100), "high": D(101), "low": D(99), "close": D(105)}]
        )
    assert info.value.code == "flow_oi_bucket_invalid"
