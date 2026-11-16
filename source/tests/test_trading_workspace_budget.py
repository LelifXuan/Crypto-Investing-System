"""W2-B2 / P04 测试：全资金分池 + 线性产品数量求解 + 缺失参数降级。

覆盖验收矩阵 G-R01—G-R04 与算法合同 §15（A12）逐条公式：

G-R01（分池）
- 50/30/10/10 精确合计 1；任一级分配不超过父级；4h 只给 CRYPTO；
- 未分配保留为空闲预算（不私自平均分配）；现金保留池与策略预算分账；
- 恒等式 ``allocated_total + idle_total + cash_reserve == total_capital``；
- 零资金、汇率未知（乘数/汇率缺失不阻断分池）；
- 100 个计划竞争同一预算：顺序无关、总量守恒、不超各层上限。

G-R02（数量/成本/步长/最低费用）
- 手算样本：q_risk 是满足 ``loss(q) <= R`` 的最大整手数（回代 + 最大性双向核验）；
- 每笔最低费用 ⇒ 费用非线性，q 很小时单位费用更高（不能用常数比例乘名义额）；
- 向下取步长：结果永远是 lot_size 整数倍，且绝不向上取整；
- 10000 组固定种子性质样本：数量/成本/步长/最低费用回代越界 0 次。

G-R03（跨级别与预算竞争）
- 同标的三级别 + 多空并存：gross/net 同时报告，情景损失按 gross 计量；
- 逆势限额独立；同 episode 累计风险与尝试上限；
- 并发 100 计划：确定性（输入顺序无关）+ 守恒。

G-R04（缺参数降级）
- 单计划风险/逆势限额/杠杆语义未配置 ⇒ ``quantity is None`` + 明确 reason，
  但价格结构（入场/止损/距离/百分比）继续输出；
- 无权益输入 ⇒ ``current_drawdown is None``，不伪造实时回撤；
- 40% 只是容忍边界，``actions`` 恒为空（不生成清仓/追保/自动止损）；
- 未知乘数/汇率、ATR=0、零资金 ⇒ 拒绝给数量且原因可辨。

测试编号与 spec 条款的对应关系写在每个测试的 docstring 里，便于审计复核。
"""

from __future__ import annotations

import random
from decimal import Decimal

import pytest

from app.schemas.trading_workspace import BudgetPolicy, Direction, Market
from app.services.trading_workspace import budget as b

D = Decimal

# 已确认参数 #1 的分池（与 contract_v1_normal.json fixture 同值）。
CONFIRMED_WEIGHTS = {
    "weekly": D("0.50"),
    "daily": D("0.30"),
    "h4": D("0.10"),
    "cash": D("0.10"),
}

# 固定种子性质样本的规模（验收矩阵 §4：10000 组是边界探索工作量下限）。
PROPERTY_SAMPLES = 10000


# ---------------------------------------------------------------------------
# fixture 工厂
# ---------------------------------------------------------------------------


def make_policy(
    *,
    market_splits: dict[str, dict[str, Decimal]] | None = None,
    risk_limits: dict | None = None,
    leverage_policy: dict | None = None,
    capital_basis: str = "planned_total",
    pending_params: list[str] | None = None,
    horizon_weights: dict[str, Decimal] | None = None,
) -> BudgetPolicy:
    """构造 BudgetPolicy；默认使用已确认 50/30/10/10 与空市场配置。"""
    return BudgetPolicy(
        policy_version="global-budget-v1",
        report_currency="USD",
        capital_basis=capital_basis,
        horizon_weights=dict(horizon_weights or CONFIRMED_WEIGHTS),
        market_splits=market_splits if market_splits is not None else {},
        risk_limits=risk_limits if risk_limits is not None else {},
        leverage_policy=leverage_policy if leverage_policy is not None else {"default": "1"},
        pending_params=pending_params if pending_params is not None else [],
    )


def full_risk_limits(**overrides) -> dict:
    """配置齐全的风险额度（用于「参数齐备时能给出数量」的正例）。"""
    limits: dict = {
        "per_plan": D("500"),
        "global": D("5000"),
        "horizon.weekly": D("2000"),
        "horizon.daily": D("2000"),
        "horizon.h4": D("1000"),
        "market.crypto": D("3000"),
    }
    limits.update(overrides)
    return limits


def split_policy(**kwargs) -> BudgetPolicy:
    """两市场（crypto/equity）周/日内拆分配置：内部合计 < 1，留出空闲预算。"""
    return make_policy(
        market_splits={
            "weekly": {"crypto": D("0.60"), "equity": D("0.30")},
            "daily": {"crypto": D("0.50")},
            "h4": {"crypto": D("0.40")},
        },
        **kwargs,
    )


def default_valuation(
    *,
    entry: str = "100",
    stop: str = "95",
    multiplier: str | None = "1",
    fx_rate: str | None = "1",
    min_fee: str = "0",
    fee_rate: str = "0",
    slippage_rate: str = "0",
    gap_stress: str = "1",
) -> b.LinearValuation:
    """构造线性估值；费用按参数组合（默认零费用以便手算）。"""
    return b.LinearValuation(
        entry_price=D(entry),
        stop_price=D(stop),
        multiplier=None if multiplier is None else D(multiplier),
        fx_rate=None if fx_rate is None else D(fx_rate),
        costs=b.CostModel(
            entry_fee_rate=D(fee_rate),
            exit_fee_rate=D(fee_rate),
            min_fee_per_order=D(min_fee),
            entry_slippage_rate=D(slippage_rate),
            exit_slippage_rate=D(slippage_rate),
        ),
        gap_stress_multiplier=D(gap_stress),
    )


def size(
    *,
    direction: Direction = Direction.LONG,
    valuation: b.LinearValuation | None = None,
    lot_size: str = "1",
    risk_budget: str | None = "500",
    available_margin: str | None = "100000",
    leverage: str | None = "1",
    liquidity_max_quantity: str | None = None,
    exposure_max_notional: str | None = None,
    min_notional: str = "0",
) -> b.SizingResult:
    """构造 SizingRequest 并求解；None 值显式传达「未提供」。"""
    return b.size_linear_plan(
        b.SizingRequest(
            direction=direction,
            valuation=valuation or default_valuation(),
            lot_size=D(lot_size),
            min_notional=D(min_notional),
            risk_budget=None if risk_budget is None else D(risk_budget),
            available_margin=None if available_margin is None else D(available_margin),
            leverage=None if leverage is None else D(leverage),
            liquidity_max_quantity=(
                None if liquidity_max_quantity is None else D(liquidity_max_quantity)
            ),
            exposure_max_notional=(
                None if exposure_max_notional is None else D(exposure_max_notional)
            ),
        )
    )


# ===========================================================================
# G-R01：全资金分池
# ===========================================================================


def test_confirmed_horizon_weights_sum_to_exactly_one():
    """G-R01：50/30/10/10 精确合计 1（Decimal 精确，不容忍 0.999999）。"""
    assert sum(CONFIRMED_WEIGHTS.values()) == D("1")
    pools = b.build_capital_pools(make_policy(), D("100000"))
    assert [pool.weight for pool in pools.horizons] == [D("0.50"), D("0.30"), D("0.10")]
    assert pools.cash_weight == D("0.10")


def test_capital_pools_split_exact_amounts():
    """G-R01：E 按权重精确拆分到级别；现金池独立且不计入策略资本。"""
    pools = b.build_capital_pools(make_policy(), D("100000"))
    assert pools.total_capital == D("100000")
    assert pools.horizon("weekly").capital == D("50000.00")
    assert pools.horizon("daily").capital == D("30000.00")
    assert pools.horizon("h4").capital == D("10000.00")
    assert pools.cash_reserve == D("10000.00")
    assert pools.strategy_capital == D("90000.00")


def test_capital_pools_identity_holds_allocated_idle_cash():
    """G-R01 恒等式：已分配 + 空闲 + 现金保留 == 全资金（无重复分配、无漏项）。"""
    pools = b.build_capital_pools(split_policy(), D("1000000"))
    assert pools.allocated_total + pools.idle_total + pools.cash_reserve == pools.total_capital
    # 具体数值：weekly 0.90 分配 + 0.10 空闲；daily 0.50 分配 + 0.50 空闲；
    # h4 0.40 分配 + 0.60 空闲；cash 0.10 独立。
    assert pools.horizon("weekly").unallocated == D("50000.0000")
    assert pools.horizon("daily").unallocated == D("150000.0000")
    assert pools.horizon("h4").unallocated == D("60000.0000")
    assert pools.cash_reserve == D("100000.00")


def test_market_split_never_exceeds_parent_pool():
    """G-R01：任一级（市场）分配不得超过父级（级别池）。"""
    pools = b.build_capital_pools(split_policy(), D("1000000"))
    for pool in pools.horizons:
        allocated = sum((item.capital for item in pool.allocations), D("0"))
        assert allocated <= pool.capital
        assert pool.unallocated >= 0


def test_market_split_over_one_is_rejected():
    """G-R01 反例：池内市场占比合计 > 1 明确拒绝（不得超父级）。"""
    policy = make_policy(market_splits={"weekly": {"crypto": D("0.70"), "equity": D("0.40")}})
    with pytest.raises(b.BudgetContractError, match="不得超过父级"):
        b.build_capital_pools(policy, D("100000"))


def test_horizon_weights_not_summing_to_one_is_rejected():
    """G-R01 反例：权重合计 != 1 明确拒绝（不是静默归一化）。"""
    for bad in (
        {"weekly": D("0.50"), "daily": D("0.30"), "h4": D("0.10"), "cash": D("0.20")},
        {"weekly": D("0.50"), "daily": D("0.30"), "h4": D("0.05"), "cash": D("0.10")},
    ):
        with pytest.raises(b.BudgetContractError, match="total exactly 1"):
            b.build_capital_pools(make_policy(horizon_weights=bad), D("100000"))


def test_horizon_weights_missing_pool_key_is_rejected():
    """G-R01 反例：缺 cash 等池键明确拒绝，不隐式补 0 或猜分池。"""
    with pytest.raises(b.BudgetContractError, match="missing keys"):
        b.build_capital_pools(
            make_policy(horizon_weights={"weekly": D("0.60"), "daily": D("0.30"), "h4": D("0.10")}),
            D("100000"),
        )


def test_cash_pool_rejects_market_allocation():
    """G-R01：现金保留池不接受市场分配（防「现金被重复分配」）。"""
    policy = make_policy(market_splits={"cash": {"crypto": D("1.00")}})
    with pytest.raises(b.BudgetContractError, match="现金池不接受市场分配"):
        b.build_capital_pools(policy, D("100000"))


def test_h4_pool_only_allocates_to_crypto():
    """已确认 #2：4h 只分给 CRYPTO；大宗/美股配置 4h 明确拒绝。"""
    ok = b.build_capital_pools(
        make_policy(market_splits={"h4": {"crypto": D("0.50")}}), D("100000")
    )
    assert ok.horizon("h4").market_capital(Market.CRYPTO) == D("5000.00")

    for bad_market in ("equity", "commodity"):
        policy = make_policy(market_splits={"h4": {bad_market: D("0.50")}})
        with pytest.raises(b.BudgetContractError, match="4h pool may only be allocated to CRYPTO"):
            b.build_capital_pools(policy, D("100000"))


def test_h4_pool_without_split_stays_idle_not_auto_crypto():
    """G-R01：未配置市场占比时整池保留空闲，不自动全给 CRYPTO。"""
    pools = b.build_capital_pools(make_policy(), D("100000"))
    h4 = pools.horizon("h4")
    assert h4.allocations == ()
    assert h4.unallocated == D("10000.00")
    assert h4.market_capital(Market.CRYPTO) == D("0")


def test_idle_budget_not_redistributed_to_other_markets():
    """G-R01/待定 #2：未分配部分不平均摊给其他市场（配置 0.50 就只分 0.50）。"""
    pools = b.build_capital_pools(
        make_policy(market_splits={"daily": {"crypto": D("0.50")}}), D("100000")
    )
    daily = pools.horizon("daily")
    assert daily.market_capital(Market.CRYPTO) == D("15000.00")
    assert daily.unallocated == D("15000.00")
    assert [item.market for item in daily.allocations] == [Market.CRYPTO]


def test_cash_reserve_separated_from_strategy_capital():
    """已确认 #27：现金保留池与策略未使用预算分账，不自动挪用补保证金。"""
    pools = b.build_capital_pools(split_policy(), D("1000000"))
    assert pools.cash_reserve == D("100000.00")
    # 现金不在任何级别池的 allocations 里，也不进 strategy_capital。
    for pool in pools.horizons:
        assert all(item.capital != pools.cash_reserve for item in pool.allocations)
    assert pools.strategy_capital + pools.cash_reserve == pools.total_capital
    notes = " ".join(pools.notes)
    assert "cash_reserve_separate" in notes
    assert "idle_not_reallocated" in notes


def test_zero_capital_produces_zero_pools_without_division_error():
    """G-R01：零资金不抛除零错误，所有池为 0，恒等式仍成立。"""
    pools = b.build_capital_pools(split_policy(), D("0"))
    assert pools.total_capital == D("0")
    assert pools.cash_reserve == D("0")
    assert pools.allocated_total == D("0")
    assert pools.idle_total == D("0")
    for pool in pools.horizons:
        assert pool.capital == D("0")
        assert pool.unallocated == D("0")


def test_negative_capital_is_rejected():
    """G-R01 反例：负资金拒绝（不制造负预算）。"""
    with pytest.raises(b.BudgetContractError, match="capital must be >= 0"):
        b.build_capital_pools(make_policy(), D("-1"))


def test_unknown_multiplier_or_fx_does_not_block_capital_pools():
    """G-R04：乘数/汇率未知属于工具事实缺失，不阻断分池（分池只需 E 与比例）。"""
    pools = b.build_capital_pools(make_policy(), D("100000"))
    out = size(valuation=default_valuation(multiplier=None))
    assert out.quantity is None
    assert b.MULTIPLIER_UNKNOWN in out.blocked_reasons
    # 分池结果照常可用（与工具事实无关）。
    assert pools.total_capital == D("100000")


def test_allocation_uses_enum_order_not_config_order():
    """同一配置换写入顺序，分池输出完全一致（确定性，便于快照比对）。"""
    first = b.build_capital_pools(
        make_policy(market_splits={"weekly": {"crypto": D("0.60"), "equity": D("0.30")}}),
        D("100000"),
    )
    second = b.build_capital_pools(
        make_policy(market_splits={"weekly": {"equity": D("0.30"), "crypto": D("0.60")}}),
        D("100000"),
    )
    assert first == second


# ===========================================================================
# 分池工具函数：向下取步长 / 上限求解
# ===========================================================================


def test_floor_to_lot_never_rounds_up():
    """G-R02：向下取合法步长，绝不向上取整（0.999 手不能变成 1 手）。"""
    assert b.floor_to_lot(D("9.99"), D("1")) == D("9")
    assert b.floor_to_lot(D("0.999"), D("1")) == D("0")
    assert b.floor_to_lot(D("1.999999"), D("0.001")) == D("1.999")
    assert b.floor_to_lot(D("3"), D("0.5")) == D("3")
    assert b.floor_to_lot(D("2.9"), D("0.5")) == D("2.5")


def test_floor_to_lot_clamps_non_positive_to_zero():
    """数量不为负：<= 0 的输入返回 0，不产生负仓。"""
    assert b.floor_to_lot(D("0"), D("1")) == D("0")
    assert b.floor_to_lot(D("-5"), D("1")) == D("0")


def test_floor_to_lot_rejects_float_and_bad_lot():
    """金额禁 float；lot_size <= 0 明确拒绝。"""
    with pytest.raises(b.SizingInputError, match="float is forbidden"):
        b.floor_to_lot(1.5, D("1"))
    with pytest.raises(b.SizingInputError, match="lot_size must be > 0"):
        b.floor_to_lot(D("10"), D("0"))


def test_max_lots_within_is_exact_and_maximal():
    """上限求解：quantity*unit <= limit 且再加一手即越界（精确回代）。"""
    # 1000 预算、每单位 3、步长 0.1 → 最多 333.3
    qty = b.max_lots_within(D("1000"), D("3"), D("0.1"))
    assert qty == D("333.3")
    assert qty * D("3") <= D("1000")
    assert (qty + D("0.1")) * D("3") > D("1000")


def test_max_lots_within_exact_boundary_is_inclusive():
    """恰好整除时取到边界值（<= 是闭区间，不是严格小于）。"""
    qty = b.max_lots_within(D("100"), D("10"), D("1"))
    assert qty == D("10")
    assert qty * D("10") == D("100")


# ===========================================================================
# G-R02：费用模型与最低费用非线性
# ===========================================================================


def test_cost_model_uses_minimum_fee_per_order():
    """G-R02：每笔最低费用生效——小额单按最低费用计，不是按费率归零。"""
    val = b.LinearValuation(
        entry_price=D("100"),
        stop_price=D("95"),
        multiplier=D("1"),
        fx_rate=D("1"),
        costs=b.CostModel(
            entry_fee_rate=D("0.001"),
            exit_fee_rate=D("0.001"),
            min_fee_per_order=D("5"),
        ),
    )
    # q=1：名义 100，费率佣金 0.1 < 5 → 入场费 5；出场名义 95，费率 0.095 < 5 → 5。
    fees = val.fees(D("1"))
    assert fees.entry_fee == D("5")
    assert fees.exit_fee == D("5")
    assert fees.total == D("10")
    # 小单的单位费用远高于大单 ⇒ 费用不是常数比例。
    per_unit_small = val.fees(D("1")).total / D("1")
    per_unit_large = val.fees(D("10000")).total / D("10000")
    assert per_unit_small > per_unit_large


def test_costs_are_not_a_constant_ratio_of_notional():
    """G-R02：总费用/名义额随数量变化（证明不能把费用当常数费率闭式求解）。"""
    val = b.LinearValuation(
        entry_price=D("100"),
        stop_price=D("98"),
        multiplier=D("1"),
        fx_rate=D("1"),
        costs=b.CostModel(
            entry_fee_rate=D("0.0005"),
            exit_fee_rate=D("0.0005"),
            min_fee_per_order=D("3"),
        ),
    )
    ratios = []
    for qty in ("1", "5", "50", "500", "5000"):
        fees = val.fees(D(qty)).total
        ratios.append(fees / val.notional(D(qty)))
    assert ratios[0] != ratios[-1]
    assert all(later <= earlier for earlier, later in zip(ratios, ratios[1:], strict=False))


def test_commission_is_assessed_once_per_order_each_side():
    """入场、出场各计一次最低费用（不是只计一次，也不是按根K线累计）。"""
    val = b.LinearValuation(
        entry_price=D("100"),
        stop_price=D("99"),
        multiplier=D("1"),
        fx_rate=D("1"),
        costs=b.CostModel(min_fee_per_order=D("2")),
    )
    assert val.fees(D("1")).total == D("4")


def test_slippage_applies_on_both_sides():
    """滑点双边各计，进入风险估算（但不保证止损在该价成交）。"""
    val = b.LinearValuation(
        entry_price=D("100"),
        stop_price=D("99"),
        multiplier=D("1"),
        fx_rate=D("1"),
        costs=b.CostModel(
            entry_slippage_rate=D("0.001"),
            exit_slippage_rate=D("0.001"),
        ),
    )
    fees = val.fees(D("10"))
    # 入场名义 1000 * 0.001 = 1；出场名义 990 * 0.001 = 0.99
    assert fees.slippage == D("1.990")
    assert fees.total == D("1.990")


def test_gap_stress_increases_price_risk_but_not_pretend_fill():
    """风险估算含跳空压力倍数；note 明确不保证止损在指定价成交。"""
    plain = size(valuation=default_valuation(gap_stress="1"), risk_budget="500")
    stressed = size(valuation=default_valuation(gap_stress="2"), risk_budget="500")
    assert plain.quantity is not None and stressed.quantity is not None
    assert stressed.quantity < plain.quantity
    assert any("gap_stress_applied" in note for note in stressed.notes)
    assert any("不保证止损在指定价成交" in note for note in stressed.notes)


# ===========================================================================
# G-R02：q_risk 求解（手算 + 最大性）
# ===========================================================================


def test_q_risk_matches_hand_calculation_without_costs():
    """G-R02 手算：entry=100 stop=95 mult=1 FX=1 零费用 → 每手风险 5，R=500 → 100 手。"""
    out = size(risk_budget="500", available_margin="1000000")
    assert out.quantity == D("100")
    assert out.lot_count == 100
    assert out.risk_amount == D("500")
    assert out.risk_budget == D("500")
    assert out.risk_headroom == D("0")


def test_q_risk_is_maximal_and_verified_by_back_substitution():
    """G-R02 最大性：q 满足 loss(q)<=R，且 loss(q+lot)>R（双向回代核验）。"""
    valuation = default_valuation(min_fee="2", fee_rate="0.001")
    out = size(valuation=valuation, risk_budget="500")
    assert out.quantity is not None
    assert valuation.loss(out.quantity) <= D("500")
    assert valuation.loss(out.quantity + D("1")) > D("500")
    assert out.risk_amount == valuation.loss(out.quantity)


def test_minimum_fee_makes_q_risk_smaller_than_constant_ratio_estimate():
    """G-R02：最低费用让可行数量小于「纯价格风险除法」的估计（回代才真实）。"""
    valuation = default_valuation(min_fee="20", fee_rate="0")
    out = size(valuation=valuation, risk_budget="500")
    naive = int(D("500") / D("5"))  # 忽略费用 = 100 手
    assert out.quantity is not None
    assert out.quantity < D(naive)
    assert valuation.loss(out.quantity) <= D("500")
    assert valuation.loss(D(naive)) > D("500")


def test_q_risk_with_multiplier_and_fx():
    """乘数与汇率同时进入每手风险：q * |entry-stop| * mult * FX。"""
    valuation = default_valuation(multiplier="0.01", fx_rate="7")
    # 每手风险 = 5 * 0.01 * 7 = 0.35
    out = size(valuation=valuation, risk_budget="35", available_margin="1000000")
    assert out.quantity == D("100")
    assert out.risk_amount == D("35")


def test_quantity_is_always_a_lot_multiple():
    """G-R02：数量恒为 lot_size 的整数倍（向下对齐，不留零头）。"""
    for lot, risk in (("0.001", "500"), ("0.37", "123.45"), ("7", "1000"), ("100", "1")):
        out = size(lot_size=lot, risk_budget=risk, available_margin="10000000")
        if out.quantity is None:
            continue
        assert out.quantity % D(lot) == 0, (lot, risk, out.quantity)


def test_small_risk_budget_below_one_lot_returns_none_not_zero():
    """G-R02：R 连一手都不够时不给数量（0 不是「可执行数量」）。"""
    out = size(risk_budget="4.99", lot_size="1")
    assert out.quantity is None
    assert b.RISK_BUDGET_BELOW_MINIMUM_LOT in out.blocked_reasons


def test_close_stop_gives_larger_quantity_wide_stop_smaller():
    """紧止损给更多数量、宽止损给更少（同一 R 下单调）。"""
    tight = size(valuation=default_valuation(stop="99.5"), risk_budget="500")
    wide = size(valuation=default_valuation(stop="90"), risk_budget="500")
    assert tight.quantity is not None and wide.quantity is not None
    assert tight.quantity > wide.quantity
    assert tight.risk_amount <= D("500")
    assert wide.risk_amount <= D("500")


def test_gigantic_capital_and_tiny_stop_is_bounded():
    """G-R02：极大资金 + 极紧止损有界求解（有限步内完成，且仍不越界）。

    资本须**高于风险隐含名义**（q_risk * entry = 1e12），否则收紧的是保证金而非
    风险，就测不到「风险项绑定 + 再加一手必越界」这条最大性。
    """
    valuation = default_valuation(entry="100", stop="99.9999")
    out = size(
        valuation=valuation,
        risk_budget="1000000",
        available_margin="100000000000000",  # 1e14 > q_risk(1e10) * entry(100)
        lot_size="0.001",
    )
    assert out.quantity is not None
    assert out.risk_binding is True
    assert valuation.loss(out.quantity) <= D("1000000")
    assert valuation.loss(out.quantity + D("0.001")) > D("1000000")


def test_short_direction_uses_absolute_stop_distance():
    """空头镜像：止损在入场上方，风险距离取绝对值（不因符号变化）。"""
    long_out = size(direction=Direction.LONG, valuation=default_valuation(entry="100", stop="95"))
    short_out = size(
        direction=Direction.SHORT, valuation=default_valuation(entry="100", stop="105")
    )
    assert long_out.quantity == short_out.quantity
    assert short_out.price_structure.stop_distance == D("5")
    assert short_out.price_structure.risk_side_ok is True


def test_stop_on_wrong_side_is_blocked():
    """A11 几何语义：多头止损在入场上方 / 空头止损在入场下方 → 不给数量。"""
    bad_long = size(direction=Direction.LONG, valuation=default_valuation(entry="100", stop="105"))
    bad_short = size(direction=Direction.SHORT, valuation=default_valuation(entry="100", stop="95"))
    for out in (bad_long, bad_short):
        assert out.quantity is None
        assert b.PROTECTIVE_STOP_NOT_ON_RISK_SIDE in out.blocked_reasons


def test_atr_zero_stop_equals_entry_is_blocked():
    """G-R02「ATR0」：止损与入场同价 → 无价格风险边界，不推无穷数量。"""
    out = size(valuation=default_valuation(entry="100", stop="100"))
    assert out.quantity is None
    assert b.STOP_DISTANCE_NOT_POSITIVE in out.blocked_reasons
    # 价格结构仍然可展示（研究信息不因几何退化而消失）。
    assert out.price_structure.stop_distance == D("0")


# ===========================================================================
# G-R02：各上限与限制来源
# ===========================================================================


def test_margin_cap_binds_when_smaller_than_risk_cap():
    """q_margin 生效时限制来源报 margin，且保证金占用不超过可用额。"""
    # 每手名义 100；可用保证金 200、杠杆 1 → q_margin = 2 手。
    out = size(risk_budget="500", available_margin="200", leverage="1")
    assert out.quantity == D("2")
    assert out.limiter == b.LIMITER_MARGIN
    assert out.binding_constraints == (b.LIMITER_MARGIN,)
    assert out.margin_required == D("200")
    assert out.quantity_risk_limit == D("100")


def test_leverage_scales_margin_capacity():
    """候选杠杆放大保证金能力：同一保证金下可持更多名义（杠杆须已确认）。"""
    plain = size(risk_budget="100000", available_margin="200", leverage="1")
    levered = size(risk_budget="100000", available_margin="200", leverage="2")
    assert plain.quantity == D("2")
    assert levered.quantity == D("4")
    assert levered.notional == D("400")


def test_liquidity_cap_binds():
    """q_liquidity 生效时限制来源报 liquidity。"""
    out = size(risk_budget="100000", available_margin="1000000", liquidity_max_quantity="7")
    assert out.quantity == D("7")
    assert out.limiter == b.LIMITER_LIQUIDITY
    assert out.quantity_liquidity_limit == D("7")


def test_exposure_cap_binds():
    """q_exposure 生效时限制来源报 exposure，名义敞口不超上限。"""
    out = size(risk_budget="100000", available_margin="1000000", exposure_max_notional="350")
    assert out.quantity == D("3")
    assert out.limiter == b.LIMITER_EXPOSURE
    assert out.notional <= D("350")


def test_multiple_binding_constraints_reported_in_fixed_order():
    """并列约束按固定优先级报告（risk → margin → liquidity → exposure）。

    三项必须**真的并列**才能测报告顺序：entry=100/stop=95 时每手价格风险 5，
    R=25 使 q_risk=5；保证金 500/杠杆 1 使 q_margin=5；流动性上限 5。
    """
    out = size(
        risk_budget="25",
        available_margin="500",
        leverage="1",
        liquidity_max_quantity="5",
    )
    assert out.quantity == D("5")
    assert out.limiter == b.LIMITER_RISK
    assert out.binding_constraints == (
        b.LIMITER_RISK,
        b.LIMITER_MARGIN,
        b.LIMITER_LIQUIDITY,
    )


def test_min_notional_rejects_quantity_instead_of_scaling_up():
    """产品最小名义：满足上限的最大数量名义不足时拒绝，不放大到最小名义破风险。

    entry=100/stop=99.9 且每笔最低费用 5：loss(4 手)=0.4+10=10.4，
    loss(5 手)=0.5+10=10.5；R=10.4 时最大合法数量恰为 4 手，名义 400 < 500。
    """
    valuation = default_valuation(entry="100", stop="99.9", min_fee="5", fee_rate="0.001")
    out = size(valuation=valuation, risk_budget="10.4", min_notional="500")
    assert out.quantity is None
    assert b.BELOW_MIN_NOTIONAL in out.blocked_reasons
    assert any("min_notional_rejected" in note for note in out.notes)


def test_risk_budget_exhausted_and_margin_exhausted_are_distinct():
    """预算不足与缺失分开：0 额度是 EXHAUSTED，None 是 UNCONFIGURED。"""
    zero_risk = size(risk_budget="0")
    assert b.RISK_BUDGET_EXHAUSTED in zero_risk.blocked_reasons
    assert b.RISK_LIMIT_UNCONFIGURED not in zero_risk.blocked_reasons

    missing_risk = size(risk_budget=None)
    assert b.RISK_LIMIT_UNCONFIGURED in missing_risk.blocked_reasons
    assert b.RISK_BUDGET_EXHAUSTED not in missing_risk.blocked_reasons

    zero_margin = size(available_margin="0")
    assert b.MARGIN_BUDGET_EXHAUSTED in zero_margin.blocked_reasons

    missing_margin = size(available_margin=None)
    assert b.MARGIN_BUDGET_UNCONFIGURED in missing_margin.blocked_reasons


# ===========================================================================
# G-R02：10000 组固定种子性质样本
# ===========================================================================


def _property_sample(rng: random.Random) -> dict:
    """生成一组采样参数（固定种子可复现，失败样本可缩小重放）。"""
    entry = D(str(round(rng.uniform(0.05, 250000), rng.choice([2, 4, 6]))))
    stop_pct = D(str(rng.choice(["0.00005", "0.0005", "0.005", "0.02", "0.08", "0.35"])))
    stop = (entry * (D("1") - stop_pct)).quantize(D("0.000001"))
    if stop <= 0:
        stop = entry * D("0.5")
    return {
        "entry": entry,
        "stop": stop,
        "lot": D(rng.choice(["1", "0.001", "0.01", "0.1", "10", "100"])),
        "multiplier": D(rng.choice(["1", "0.01", "0.1", "10", "100"])),
        "fx_rate": D(rng.choice(["1", "7.2", "0.92", "150", "1000"])),
        "risk_budget": D(str(round(rng.uniform(0.01, 250000), 2))),
        "margin": D(str(round(rng.uniform(1, 500000), 2))),
        "leverage": D(rng.choice(["1", "1.5", "2", "3"])),
        "fee_rate": D(rng.choice(["0", "0.0002", "0.001", "0.005"])),
        "min_fee": D(str(round(rng.uniform(0, 25), 2))),
        "slippage": D(rng.choice(["0", "0.0001", "0.001"])),
        "gap_stress": D(rng.choice(["1", "1", "1.5", "3"])),
        "liquidity": (None if rng.random() < 0.5 else D(str(round(rng.uniform(0.001, 5000), 3)))),
        "exposure": (None if rng.random() < 0.5 else D(str(round(rng.uniform(1, 1000000), 2)))),
    }


_LOW_BUDGET_REASONS = frozenset(
    {
        b.RISK_BUDGET_BELOW_MINIMUM_LOT,
        b.MARGIN_BUDGET_BELOW_MINIMUM_LOT,
        b.LIQUIDITY_LIMIT_BELOW_MINIMUM_LOT,
        b.EXPOSURE_LIMIT_BELOW_MINIMUM_LOT,
    }
)


def _assert_sizing_invariants(sample: dict, out: b.SizingResult) -> None:
    """逐条断言约束：越界 0 次、步长对齐、最低费用回代一致、最大性成立。"""
    valuation = b.LinearValuation(
        entry_price=sample["entry"],
        stop_price=sample["stop"],
        multiplier=sample["multiplier"],
        fx_rate=sample["fx_rate"],
        costs=b.CostModel(
            entry_fee_rate=sample["fee_rate"],
            exit_fee_rate=sample["fee_rate"],
            min_fee_per_order=sample["min_fee"],
            entry_slippage_rate=sample["slippage"],
            exit_slippage_rate=sample["slippage"],
        ),
        gap_stress_multiplier=sample["gap_stress"],
    )
    assert out.quantity is None or out.quantity > 0
    assert out.quantity is None or out.quantity % sample["lot"] == 0
    if out.quantity is None:
        # 拦下数量必须是因为「连一手都不够」这类预算不足，且原因码明确；
        # 本样本不含 min_notional，故不得出现 BELOW_MIN_NOTIONAL。
        assert out.blocked_reasons, "blocked result must carry an explicit reason"
        assert set(out.blocked_reasons) & _LOW_BUDGET_REASONS, out.blocked_reasons
        assert out.price_structure.stop_distance > 0
        # 关键：拦下必须是**真实不可行**（一手就超预算/超保证金/超流动性/超敞口），
        # 不是求解器把可行样本错误地判成 None。
        one_lot = sample["lot"]
        infeasible = (
            valuation.loss(one_lot) > sample["risk_budget"]
            or valuation.notional(one_lot) > sample["margin"] * sample["leverage"]
            or (sample["liquidity"] is not None and sample["liquidity"] < one_lot)
            or (sample["exposure"] is not None and valuation.notional(one_lot) > sample["exposure"])
        )
        assert infeasible, (
            f"one lot is feasible but the solver returned quantity=None: {out.blocked_reasons}"
        )
        return

    qty = out.quantity
    # 1) 风险越界 0 次（含最低费用的总损失）。
    assert valuation.loss(qty) <= sample["risk_budget"]
    assert out.risk_amount == valuation.loss(qty)
    # 2) 成本回代一致（报告值 == 重算值）。
    assert out.fees is not None
    assert out.fees.total == valuation.fees(qty).total
    # 3) 保证金越界 0 次。
    assert out.margin_required is not None
    assert out.margin_required <= sample["margin"]
    assert out.notional == valuation.notional(qty)
    # 4) §15 公式：q == 向下取步长(min(q_risk, q_margin, q_liquidity, q_exposure))。
    #    q_risk 本身已是手数对齐值，故等式必须精确成立（不是「<= min」）。
    caps = [out.quantity_margin_limit]
    if out.quantity_liquidity_limit is not None:
        caps.append(out.quantity_liquidity_limit)
    if out.quantity_exposure_limit is not None:
        caps.append(out.quantity_exposure_limit)
    assert min(caps) >= qty
    assert out.quantity_risk_limit is not None
    assert valuation.loss(out.quantity_risk_limit) <= sample["risk_budget"]
    assert qty == min([out.quantity_risk_limit, *caps])
    # 5) 最大性（双向）：风险 binding 时再加一手必越界；否则必有一项非风险上限
    #    恰好等于数量（q 由它截断），且 q_risk 严格宽松。
    if out.risk_binding:
        assert out.quantity_risk_limit == qty
        assert valuation.loss(qty + sample["lot"]) > sample["risk_budget"]
    else:
        assert out.quantity_risk_limit > qty
        assert any(cap == qty for cap in caps), (qty, caps)
    # 6) limiter 必须是真实并列约束之一，不能凭猜测给来源。
    assert out.limiter in out.binding_constraints, (out.limiter, out.binding_constraints)


def test_property_10000_fixed_seed_samples_never_breach_constraints():
    """G-R02 核心：10000 组固定种子性质样本，数量/成本/步长/最低费用回代越界 0 次。

    种子固定为 20261116（可复现）；样本覆盖极小/大资金、紧/宽止损、乘数/汇率
    组合、含最低费用与滑点、可选的流动性与敞口上限。断言内容见
    ``_assert_sizing_invariants``：任一越界会立即失败并保留可复现参数。
    """
    rng = random.Random(20261116)
    evaluated = 0
    quantities = 0
    risk_bound = 0
    blocked = 0
    limiters: set[str | None] = set()
    for index in range(PROPERTY_SAMPLES):
        sample = _property_sample(rng)
        valuation = b.LinearValuation(
            entry_price=sample["entry"],
            stop_price=sample["stop"],
            multiplier=sample["multiplier"],
            fx_rate=sample["fx_rate"],
            costs=b.CostModel(
                entry_fee_rate=sample["fee_rate"],
                exit_fee_rate=sample["fee_rate"],
                min_fee_per_order=sample["min_fee"],
                entry_slippage_rate=sample["slippage"],
                exit_slippage_rate=sample["slippage"],
            ),
            gap_stress_multiplier=sample["gap_stress"],
        )
        try:
            out = b.size_linear_plan(
                b.SizingRequest(
                    direction=Direction.LONG,
                    valuation=valuation,
                    lot_size=sample["lot"],
                    risk_budget=sample["risk_budget"],
                    available_margin=sample["margin"],
                    leverage=sample["leverage"],
                    liquidity_max_quantity=sample["liquidity"],
                    exposure_max_notional=sample["exposure"],
                )
            )
            _assert_sizing_invariants(sample, out)
        except AssertionError as exc:  # pragma: no cover - 失败时才触发
            raise AssertionError(f"sample #{index} violated constraints: {sample}: {exc}") from exc
        evaluated += 1
        if out.quantity is not None:
            quantities += 1
            limiters.add(out.limiter)
            if out.risk_binding:
                risk_bound += 1
        else:
            blocked += 1

    assert evaluated == PROPERTY_SAMPLES
    # 样本必须真的走到求解分支，否则「0 次越界」可能只是全被拦成 None。
    # 断言可执行样本数量下限（而非任意比例），同时要求**确有**被拦样本，
    # 两条路径都被覆盖；``_assert_sizing_invariants`` 已核验每次拦下都真实不可行。
    assert quantities >= 1000, f"only {quantities}/{evaluated} produced quantities"
    assert blocked >= 1000, f"only {blocked}/{evaluated} were blocked"
    assert quantities + blocked == evaluated
    # 且必须覆盖四种限制来源与风险 binding / 非 binding 两侧，避免只测一条路径。
    assert limiters == set(b.LIMITER_ORDER), limiters
    assert risk_bound > 0 and risk_bound < quantities, (risk_bound, quantities)


def test_property_seed_reproduces_identical_results():
    """性质样本可复现：同种子跑两次结果完全一致（失败样本可缩小重放）。"""

    def run_once() -> list[tuple]:
        rng = random.Random(424242)
        results = []
        for _ in range(200):
            sample = _property_sample(rng)
            valuation = b.LinearValuation(
                entry_price=sample["entry"],
                stop_price=sample["stop"],
                multiplier=sample["multiplier"],
                fx_rate=sample["fx_rate"],
                costs=b.CostModel(
                    entry_fee_rate=sample["fee_rate"],
                    exit_fee_rate=sample["fee_rate"],
                    min_fee_per_order=sample["min_fee"],
                    entry_slippage_rate=sample["slippage"],
                    exit_slippage_rate=sample["slippage"],
                ),
                gap_stress_multiplier=sample["gap_stress"],
            )
            out = b.size_linear_plan(
                b.SizingRequest(
                    direction=Direction.LONG,
                    valuation=valuation,
                    lot_size=sample["lot"],
                    risk_budget=sample["risk_budget"],
                    available_margin=sample["margin"],
                    leverage=sample["leverage"],
                )
            )
            results.append((out.quantity, out.risk_amount, out.blocked_reasons))
        return results

    assert run_once() == run_once()


# ===========================================================================
# G-R04：缺失参数降级表
# ===========================================================================


def test_missing_per_plan_risk_blocks_quantity_but_keeps_price_structure():
    """G-R04 核心：单计划风险未配置 ⇒ quantity=None + 明确 reason，价格结构保留。"""
    policy = make_policy(
        risk_limits={"per_plan": None},
        pending_params=["per_plan_risk", "contrarian_limit", "retry_allowance"],
    )
    out = b.size_plan(
        policy,
        D("100000"),
        b.PlanSizingRequest(
            plan_id="p1",
            opportunity_id="o1",
            episode_id="e1",
            instrument_id="btc-usdt-swap",
            market=Market.CRYPTO,
            horizon="daily",
            direction=Direction.LONG,
            entry_price=D("100"),
            stop_price=D("95"),
            lot_size=D("0.001"),
            multiplier=D("0.01"),
            fx_rate=D("1"),
        ),
    )
    assert out.quantity is None
    assert out.executable_quantity_available is False
    assert b.PER_PLAN_RISK_UNCONFIGURED in out.blocked_reasons
    # 市场研究可用信息继续输出（算法合同 §15 末段）。
    assert out.price_structure.entry_price == D("100")
    assert out.price_structure.stop_price == D("95")
    assert out.price_structure.stop_distance == D("5")
    assert out.price_structure.stop_distance_pct == D("0.05")
    assert out.price_structure.risk_per_unit_report == D("0.05")
    assert any("quantity_blocked" in note for note in out.sizing.notes)


def test_contrarian_without_its_own_limit_does_not_borrow_trend_limit():
    """G-R04：逆势额度未配置时只显示条件，不套用顺势额度。"""
    policy = make_policy(risk_limits=full_risk_limits(contrarian=None))
    book = b.BudgetBook(b.build_capital_pools(policy, D("100000")), b.parse_risk_limits(policy))
    trend = book.resolve_risk_budget(horizon="daily", market=Market.CRYPTO)
    contrarian = book.resolve_risk_budget(
        horizon="daily", market=Market.CRYPTO, is_contrarian=True, episode_id="e1"
    )
    # 顺势有额度（可给出数量）；逆势被拦，且原因不是「预算耗尽」。
    assert trend.effective == D("500")
    assert contrarian.effective is None
    assert b.CONTRARIAN_LIMIT_UNCONFIGURED in contrarian.blocked_reasons
    assert contrarian.per_plan_cap == D("500")  # 读取到但绝不用于逆势


def test_contrarian_uses_its_own_limit_when_configured():
    """逆势额度独立：配置后使用 contrarian 值，不是 per_plan 值。"""
    policy = make_policy(
        risk_limits=full_risk_limits(contrarian=D("120"), contrarian_max_attempts=2)
    )
    book = b.BudgetBook(b.build_capital_pools(policy, D("100000")), b.parse_risk_limits(policy))
    resolved = book.resolve_risk_budget(
        horizon="daily", market=Market.CRYPTO, is_contrarian=True, episode_id="e1"
    )
    assert resolved.effective == D("120")
    assert resolved.contrarian_cap == D("120")
    assert resolved.blocked_reasons == ()


def test_contrarian_attempt_limit_blocks_after_exhaustion():
    """逆势尝试上限：达到上限后不再给数量（不靠换名继续占额度）。"""
    policy = make_policy(
        risk_limits=full_risk_limits(contrarian=D("120"), contrarian_max_attempts=2)
    )
    book = b.BudgetBook(b.build_capital_pools(policy, D("100000")), b.parse_risk_limits(policy))
    ok = book.resolve_risk_budget(
        horizon="daily", market=Market.CRYPTO, is_contrarian=True, episode_id="e1", attempts=1
    )
    blocked = book.resolve_risk_budget(
        horizon="daily", market=Market.CRYPTO, is_contrarian=True, episode_id="e1", attempts=2
    )
    assert ok.effective == D("120")
    assert blocked.effective is None
    assert b.ATTEMPT_LIMIT_REACHED in blocked.blocked_reasons


def test_retry_attempts_without_limit_are_blocked():
    """G-R03：有重复尝试但缺少尝试上限时不给新额度（不无限重试）。"""
    policy = make_policy(risk_limits=full_risk_limits())
    book = b.BudgetBook(b.build_capital_pools(policy, D("100000")), b.parse_risk_limits(policy))
    first = book.resolve_risk_budget(horizon="daily", market=Market.CRYPTO, episode_id="e1")
    retry = book.resolve_risk_budget(
        horizon="daily", market=Market.CRYPTO, episode_id="e1", attempts=1
    )
    assert first.effective == D("500")
    assert retry.effective is None
    assert b.ATTEMPT_LIMIT_UNCONFIGURED in retry.blocked_reasons


def test_unconfirmed_leverage_never_produces_quantity():
    """G-R04 核心：3X/4X/5X 语义未确认（>1）⇒ 不给数量 + LEVERAGE_UNCONFIRMED。"""
    for candidate in ("3", "4", "5"):
        policy = make_policy(
            risk_limits=full_risk_limits(),
            leverage_policy={"default": candidate},
            pending_params=["leverage_3x_4x_5x_semantics"],
        )
        out = b.size_plan(
            policy,
            D("100000"),
            b.PlanSizingRequest(
                plan_id="p1",
                opportunity_id="o1",
                episode_id="e1",
                instrument_id="btc-usdt-swap",
                market=Market.CRYPTO,
                horizon="daily",
                direction=Direction.LONG,
                entry_price=D("100"),
                stop_price=D("95"),
                lot_size=D("1"),
                multiplier=D("1"),
                fx_rate=D("1"),
                leverage_capable=True,
            ),
        )
        assert out.quantity is None, candidate
        assert b.LEVERAGE_UNCONFIRMED in out.blocked_reasons
        assert out.leverage.confirmed is False
        assert out.leverage.blocked_reason == b.LEVERAGE_UNCONFIRMED
        assert any("leverage_not_applied" in note for note in out.notes)
        # 价格结构仍然存在。
        assert out.price_structure.stop_distance == D("5")


def test_spot_research_defaults_to_confirmed_one_x():
    """待定 #3 备注：研究现货默认 1X；即使 policy 写了 5X 也不采用。"""
    policy = make_policy(leverage_policy={"default": "5"})
    terms = b.resolve_leverage(policy, "daily", leverage_capable=False)
    assert terms.value == D("1")
    assert terms.confirmed is True
    assert terms.source == "spot_research_default_1x"
    assert terms.usable is True


def test_leverage_unconfigured_for_leveraged_product_is_blocked():
    """杠杆产品但 leverage_policy 未配置 ⇒ LEVERAGE_UNCONFIGURED（不是默认 5X）。"""
    policy = make_policy(leverage_policy={})
    terms = b.resolve_leverage(policy, "daily", leverage_capable=True)
    assert terms.value is None
    assert terms.blocked_reason == b.LEVERAGE_UNCONFIGURED
    assert terms.usable is False


def test_leverage_one_is_always_acceptable_for_leveraged_product():
    """1X 是明确的能力声明（不放大），无需 3X/4X/5X 语义确认。"""
    policy = make_policy(leverage_policy={"default": "1"})
    terms = b.resolve_leverage(policy, "h4", leverage_capable=True)
    assert terms.value == D("1") and terms.confirmed is True and terms.usable is True


def test_unknown_multiplier_and_fx_are_reported_separately():
    """G-R02/G-R04：乘数未知与汇率未知分别上报（不合并成一个模糊错误）。"""
    only_mult = size(valuation=default_valuation(multiplier=None))
    assert b.MULTIPLIER_UNKNOWN in only_mult.blocked_reasons
    assert b.FX_RATE_UNKNOWN not in only_mult.blocked_reasons

    only_fx = size(valuation=default_valuation(fx_rate=None))
    assert b.FX_RATE_UNKNOWN in only_fx.blocked_reasons
    assert b.MULTIPLIER_UNKNOWN not in only_fx.blocked_reasons

    both = size(valuation=default_valuation(multiplier=None, fx_rate=None))
    assert b.MULTIPLIER_UNKNOWN in both.blocked_reasons
    assert b.FX_RATE_UNKNOWN in both.blocked_reasons


def test_no_equity_input_reports_no_realtime_drawdown():
    """G-R04：无权益输入只输出计划配置/情景风险，current_drawdown 为 None。"""
    ctx = b.evaluate_equity_context(capital_basis="planned_total")
    assert ctx.available is False
    assert ctx.equity is None
    assert ctx.current_drawdown is None
    assert ctx.tolerance_breached is None
    assert any("EQUITY_UNKNOWN" in note for note in ctx.notes)
    assert ctx.tolerance == b.MAX_DRAWDOWN_TOLERANCE == D("0.40")


def test_equity_without_account_basis_does_not_fabricate_drawdown():
    """资本口径不是实时账户权益时，即使给了权益值也不算实时回撤。"""
    ctx = b.evaluate_equity_context(
        capital_basis="planned_total", equity=D("90000"), peak_equity=D("100000")
    )
    assert ctx.available is False
    assert ctx.current_drawdown is None


def test_account_equity_with_peak_computes_drawdown():
    """真账户口径 + 权益峰值才计算回撤（且 40% 仅作阈值比较）。"""
    ctx = b.evaluate_equity_context(
        capital_basis="account_equity", equity=D("55000"), peak_equity=D("100000")
    )
    assert ctx.available is True
    assert ctx.current_drawdown == D("0.45")
    assert ctx.tolerance_breached is True
    ctx_ok = b.evaluate_equity_context(
        capital_basis="account_equity", equity=D("80000"), peak_equity=D("100000")
    )
    assert ctx_ok.current_drawdown == D("0.20")
    assert ctx_ok.tolerance_breached is False


def test_zero_peak_equity_is_not_used_as_denominator():
    """权益峰值 0 时拒绝计算（不用 0 当分母伪造回撤）。"""
    ctx = b.evaluate_equity_context(
        capital_basis="account_equity", equity=D("100"), peak_equity=D("0")
    )
    assert ctx.available is False
    assert ctx.current_drawdown is None
    assert any("PEAK_EQUITY_INVALID" in note for note in ctx.notes)


def test_drawdown_actions_are_always_empty():
    """已确认 #6 / 待定 #5：40% 只是阈值，不生成清仓/追保/自动止损指令。"""
    for kwargs in (
        {"capital_basis": "planned_total"},
        {"capital_basis": "account_equity", "equity": D("1"), "peak_equity": D("100")},
        {"capital_basis": "account_equity", "equity": D("100"), "peak_equity": D("100")},
    ):
        ctx = b.evaluate_equity_context(**kwargs)
        assert ctx.actions == ()
    assert b.MAX_DRAWDOWN_TOLERANCE == D("0.40")


def test_drawdown_tolerance_outside_open_interval_is_rejected():
    """容忍边界必须是 (0,1) 内的比例；0 或 1 拒绝（避免伪阈值）。"""
    for bad in ("0", "1", "-0.1"):
        with pytest.raises(b.SizingInputError, match="tolerance must be within"):
            b.evaluate_equity_context(capital_basis="planned_total", tolerance=D(bad))


def test_sizing_never_returns_executable_quantity_when_policy_is_unconfigured():
    """G-R04 汇总：pending_params 全未定时，quantity 一律 None（0 次给可执行数量）。"""
    policy = make_policy(
        risk_limits={"per_plan": None},
        leverage_policy={"default": "4"},
        pending_params=[
            "per_plan_risk",
            "contrarian_limit",
            "retry_allowance",
            "leverage_3x_4x_5x_semantics",
        ],
    )
    for horizon in ("weekly", "daily", "h4"):
        for direction in (Direction.LONG, Direction.SHORT):
            out = b.size_plan(
                policy,
                D("100000"),
                b.PlanSizingRequest(
                    plan_id="p1",
                    opportunity_id="o1",
                    episode_id="e1",
                    instrument_id="btc-usdt-swap",
                    market=Market.CRYPTO,
                    horizon=horizon,
                    direction=direction,
                    entry_price=D("100"),
                    stop_price=D("95") if direction == Direction.LONG else D("105"),
                    lot_size=D("1"),
                    multiplier=D("1"),
                    fx_rate=D("1"),
                    leverage_capable=True,
                ),
            )
            assert out.quantity is None, (horizon, direction)
            assert out.blocked_reasons, (horizon, direction)


# ===========================================================================
# G-R03：预算簿、同 episode 累计风险、并发竞争
# ===========================================================================


def test_reservation_is_idempotent_per_plan():
    """同 plan_id 重复预留返回同一笔，不重复扣减（刷新/重放不归零重算）。"""
    policy = make_policy(risk_limits=full_risk_limits())
    book = b.BudgetBook(
        b.build_capital_pools(split_policy(), D("1000000")), b.parse_risk_limits(policy)
    )
    first = book.reserve(
        plan_id="p1",
        episode_id="e1",
        horizon="daily",
        market=Market.CRYPTO,
        risk_amount=D("100"),
        margin_amount=D("1000"),
    )
    second = book.reserve(
        plan_id="p1",
        episode_id="e1",
        horizon="daily",
        market=Market.CRYPTO,
        risk_amount=D("100"),
        margin_amount=D("1000"),
    )
    assert first.granted is True and first.reused is False
    assert second.granted is True and second.reused is True
    assert book.global_risk_remaining() == D("4900")
    assert book.margin_consumed("daily", Market.CRYPTO) == D("1000")


def test_release_restores_budget_and_removes_reservation():
    """释放预留恢复额度（撤下数量建议而不删除计划）。"""
    policy = make_policy(risk_limits=full_risk_limits())
    book = b.BudgetBook(
        b.build_capital_pools(split_policy(), D("1000000")), b.parse_risk_limits(policy)
    )
    book.reserve(
        plan_id="p1",
        episode_id="e1",
        horizon="daily",
        market=Market.CRYPTO,
        risk_amount=D("100"),
        margin_amount=D("1000"),
    )
    assert book.release("p1") is True
    assert book.release("p1") is False  # 已释放，二次释放不重复恢复
    assert book.global_risk_remaining() == D("5000")
    assert book.margin_consumed("daily", Market.CRYPTO) == D("0")
    assert book.episode_consumed("e1") == D("0")


def test_episode_accumulated_risk_reduces_retry_budget():
    """G-R03：同 episode 累计风险扣减重试额度（不能靠刷新归零）。"""
    policy = make_policy(risk_limits=full_risk_limits(retry=D("300"), max_attempts=5))
    book = b.BudgetBook(
        b.build_capital_pools(split_policy(), D("1000000")), b.parse_risk_limits(policy)
    )
    book.reserve(
        plan_id="p1",
        episode_id="e1",
        horizon="daily",
        market=Market.CRYPTO,
        risk_amount=D("200"),
    )
    assert book.episode_consumed("e1") == D("200")
    remaining = book.resolve_risk_budget(
        horizon="daily", market=Market.CRYPTO, episode_id="e1", attempts=1
    )
    assert remaining.episode_remaining == D("100")
    assert remaining.effective == D("100")


def test_reservation_rejects_beyond_pool_margin_and_does_not_borrow_cash():
    """已确认 #27：保证金只能来自该池该市场分配，不挪用现金/其他市场/空闲预算。"""
    policy = make_policy(risk_limits=full_risk_limits())
    pools = b.build_capital_pools(split_policy(), D("1000000"))
    book = b.BudgetBook(pools, b.parse_risk_limits(policy))
    daily_crypto = pools.market_capital("daily", Market.CRYPTO)
    # 超额一点即拒绝（即使全局已分配额度更大、现金池还有 10 万）。
    denied = book.reserve(
        plan_id="p1",
        episode_id="e1",
        horizon="daily",
        market=Market.CRYPTO,
        risk_amount=D("100"),
        margin_amount=daily_crypto + D("1"),
    )
    assert denied.granted is False
    assert b.MARGIN_BUDGET_EXHAUSTED in denied.blocked_reasons
    assert book.total_margin_consumed() == D("0")


def test_reservation_rejects_beyond_risk_caps():
    """风险额度逐层校验：超过单层上限即拒绝并给对应原因。"""
    policy = make_policy(risk_limits=full_risk_limits())
    book = b.BudgetBook(
        b.build_capital_pools(split_policy(), D("1000000")), b.parse_risk_limits(policy)
    )
    too_big_for_market = book.reserve(
        plan_id="p-big",
        episode_id="e1",
        horizon="daily",
        market=Market.CRYPTO,
        risk_amount=D("3500"),  # market.crypto 只有 3000
    )
    assert too_big_for_market.granted is False
    assert b.MARKET_RISK_LIMIT_EXHAUSTED in too_big_for_market.blocked_reasons


def _competing_plans(count: int, seed: int) -> list[b.CompetingPlan]:
    """生成 ``count`` 个跨级别/跨市场计划（固定种子可复现）。"""
    rng = random.Random(seed)
    plans = []
    for index in range(count):
        horizon = rng.choice(["weekly", "daily", "h4"])
        market = "crypto" if horizon == "h4" else rng.choice(["crypto", "equity"])
        plans.append(
            b.CompetingPlan(
                plan_id=f"plan-{index:03d}",
                episode_id=f"ep-{index:03d}",
                horizon=horizon,
                market=Market(market),
                risk_amount=D(str(rng.randint(20, 400))),
                margin_amount=D(str(rng.randint(100, 20000))),
                priority=rng.randint(0, 3),
            )
        )
    return plans


def test_100_concurrent_plans_are_deterministic_and_conserving():
    """G-R01/G-R03：100 计划竞争同一预算——输入顺序无关、总量守恒。

    对同一批计划做 5 次不同顺序的分配，授权结果必须逐字节一致；
    且各层「已用 + 剩余 == 额度」。
    """
    policy = make_policy(risk_limits=full_risk_limits())
    pools = b.build_capital_pools(split_policy(), D("1000000"))
    plans = _competing_plans(100, seed=2026)

    outcomes = []
    for trial in range(5):
        shuffled = list(plans)
        random.Random(trial).shuffle(shuffled)
        book = b.BudgetBook(pools, b.parse_risk_limits(policy))
        result = book.allocate(shuffled)
        assert result.conservation_ok is True
        outcomes.append(
            (
                result.granted_risk,
                result.granted_margin,
                tuple((g.plan_id, g.granted, g.risk_amount) for g in result.grants),
            )
        )
    assert len(set(outcomes)) == 1, "allocation must not depend on input order"


def test_concurrent_plans_never_exceed_any_layer_cap():
    """G-R03：并发分配后各层已用额度都不超上限（超限 0 次）。"""
    policy = make_policy(risk_limits=full_risk_limits())
    pools = b.build_capital_pools(split_policy(), D("1000000"))
    book = b.BudgetBook(pools, b.parse_risk_limits(policy))
    result = book.allocate(_competing_plans(100, seed=99))

    limits = b.parse_risk_limits(policy)
    consumed_global = sum((r.risk_amount for r in book._reservations.values()), D("0"))
    assert consumed_global <= limits.global_cap
    for horizon in ("weekly", "daily", "h4"):
        used = sum(
            (r.risk_amount for r in book._reservations.values() if r.horizon == horizon),
            D("0"),
        )
        cap = limits.horizon_cap(horizon)
        if cap is not None:
            assert used <= cap, horizon
    for market in Market:
        used = sum(
            (r.risk_amount for r in book._reservations.values() if r.market == market),
            D("0"),
        )
        cap = limits.market_cap(market)
        if cap is not None:
            assert used <= cap, market
        # 保证金不超过该池市场资本（不跨市场/不挪用现金）。
        assert book.margin_consumed("daily", market) <= pools.market_capital("daily", market)
        assert book.margin_consumed("weekly", market) <= pools.market_capital("weekly", market)
        assert book.margin_consumed("h4", market) <= pools.market_capital("h4", market)
    assert result.global_risk_remaining is not None
    assert consumed_global + result.global_risk_remaining == limits.global_cap


def test_priority_ordering_prefers_higher_priority_plan():
    """高优先级计划先获额度（可解释的确定性分配顺序）。"""
    policy = make_policy(
        risk_limits={
            "per_plan": D("500"),
            "global": D("500"),
            "horizon.daily": D("500"),
            "market.crypto": D("500"),
        }
    )
    book = b.BudgetBook(
        b.build_capital_pools(split_policy(), D("1000000")), b.parse_risk_limits(policy)
    )
    result = book.allocate(
        [
            b.CompetingPlan("low", "e1", "daily", Market.CRYPTO, D("400"), D("0"), priority=0),
            b.CompetingPlan("high", "e2", "daily", Market.CRYPTO, D("400"), D("0"), priority=9),
        ]
    )
    granted = {g.plan_id: g.granted for g in result.grants}
    assert granted["high"] is True
    assert granted["low"] is False


# ===========================================================================
# G-R03：同标的跨级别 gross/net 与共同情景
# ===========================================================================


def _three_horizon_rows() -> list[b.PositionExposure]:
    """同标的 BTC 三级别、多空并存（周多、日空、4h空）。"""
    return [
        b.PositionExposure(
            "w1", "e1", "btc", "crypto", "weekly", Direction.LONG, D("2"), D("100"), D("1"), D("1")
        ),
        b.PositionExposure(
            "d1", "e2", "btc", "crypto", "daily", Direction.SHORT, D("1"), D("100"), D("1"), D("1")
        ),
        b.PositionExposure(
            "h1", "e3", "btc", "crypto", "h4", Direction.SHORT, D("0.5"), D("100"), D("1"), D("1")
        ),
    ]


def test_same_instrument_across_horizons_reports_gross_and_net():
    """G-R03：同标的三级别同时报告 gross/net，并按级别分项。"""
    summary = b.summarize_cross_horizon(_three_horizon_rows())[0]
    assert summary.group_key == "btc"
    assert summary.long_notional == D("200")
    assert summary.short_notional == D("150.0")
    assert summary.gross_notional == D("350.0")
    assert summary.net_notional == D("50.0")
    horizons = {name: (gross, net) for name, gross, net in summary.by_horizon}
    assert horizons["weekly"] == (D("200"), D("200"))
    assert horizons["daily"] == (D("100"), D("-100"))
    assert horizons["h4"] == (D("50.0"), D("-50.0"))
    assert summary.plan_ids == ("d1", "h1", "w1")


def test_scenario_loss_is_measured_on_gross_not_net():
    """G-R03 核心：共同下行情景按 gross 计损，名义对冲不把风险归零。"""
    summary = b.summarize_cross_horizon(_three_horizon_rows(), down_move=D("0.10"))[0]
    scenario = summary.scenario
    # 净额只跌 10% * 50 = 5；gross 压力损失 10% * 350 = 35。
    assert scenario.down_loss == D("5.000")
    assert scenario.gross_loss == D("35.000")
    assert scenario.gross_loss > scenario.down_loss
    assert scenario.net_loss_if_perfect_offset == D("5.000")
    assert scenario.offset_benefit == D("30.000")
    assert any("scenario_loss_uses_gross" in note for note in summary.notes)
    assert any("名义抵消不等于风险归零" in note for note in summary.notes)


def test_reverse_scenario_reports_up_loss_for_net_long():
    """净多头在上行情景中盈利、下跌情景中亏损（符号约定一致）。"""
    rows = [
        b.PositionExposure(
            "w1", "e1", "btc", "crypto", "weekly", Direction.LONG, D("1"), D("100"), D("1"), D("1")
        )
    ]
    summary = b.summarize_cross_horizon(rows, down_move=D("0.10"), up_move=D("0.20"))[0]
    assert summary.scenario.down_loss == D("10")
    assert summary.scenario.up_loss == D("-20")
    # gross 压力取更不利幅度。
    assert summary.scenario.gross_loss == D("20")


def test_identical_hedge_still_shows_gross_risk():
    """完全对冲（1 多 1 空同额）时 net=0，但 gross 与情景压力仍非零。"""
    rows = [
        b.PositionExposure(
            "a", "e1", "btc", "crypto", "weekly", Direction.LONG, D("1"), D("100"), D("1"), D("1")
        ),
        b.PositionExposure(
            "b", "e2", "btc", "crypto", "daily", Direction.SHORT, D("1"), D("100"), D("1"), D("1")
        ),
    ]
    summary = b.summarize_cross_horizon(rows, down_move=D("0.10"))[0]
    assert summary.net_notional == D("0")
    assert summary.gross_notional == D("200")
    assert summary.scenario.gross_loss == D("20")
    assert summary.scenario.net_loss_if_perfect_offset == D("0")


def test_correlation_group_aggregates_related_instruments():
    """G-R03：相关币种按相关性组聚合同一冲击（分组不是风险抵消许可）。"""
    rows = _three_horizon_rows() + [
        b.PositionExposure(
            "x1",
            "e4",
            "eth",
            "crypto",
            "daily",
            Direction.LONG,
            D("1"),
            D("100"),
            D("1"),
            D("1"),
            correlation_group="majors",
        )
    ]
    for row in rows:
        object.__setattr__(row, "correlation_group", "majors")
    grouped = b.summarize_cross_horizon(rows, group_by="correlation")
    assert len(grouped) == 1
    assert grouped[0].group_key == "majors"
    assert grouped[0].instrument_ids == ("btc", "eth")
    assert grouped[0].gross_notional == D("450.0")
    assert any("correlation_group_scope" in note for note in grouped[0].notes)


def test_unknown_multiplier_blocks_exposure_aggregation():
    """G-R03：乘数未知时明确报错，不用 1 当默认把敞口算小。"""
    row = b.PositionExposure(
        "w1", "e1", "btc", "crypto", "weekly", Direction.LONG, D("1"), D("100"), None, D("1")
    )
    with pytest.raises(b.SizingInputError, match="unknown multiplier/fx_rate"):
        b.summarize_cross_horizon([row])


# ===========================================================================
# 输入类型与精度守卫
# ===========================================================================


def test_float_input_is_rejected_everywhere():
    """金额禁 float：估值、请求、策略全链路拒绝 float。"""
    with pytest.raises(b.SizingInputError, match="float is forbidden"):
        b.LinearValuation(entry_price=100.5, stop_price=D("95"), multiplier=D("1"), fx_rate=D("1"))
    with pytest.raises(b.SizingInputError, match="float is forbidden"):
        b.SizingRequest(
            direction=Direction.LONG,
            valuation=default_valuation(),
            lot_size=1.0,
            risk_budget=D("500"),
            available_margin=D("1000"),
            leverage=D("1"),
        )
    with pytest.raises(b.SizingInputError, match="float is forbidden"):
        b.size_linear_plan(
            b.SizingRequest(
                direction=Direction.LONG,
                valuation=default_valuation(),
                lot_size=D("1"),
                risk_budget=500.0,
                available_margin=D("1000"),
                leverage=D("1"),
            )
        )


def test_non_finite_and_invalid_prices_are_rejected():
    """NaN/Inf/非正价格明确拒绝（不静默算成 0 或无穷）。"""
    with pytest.raises(b.SizingInputError, match="must be finite"):
        b.LinearValuation(
            entry_price=D("NaN"), stop_price=D("95"), multiplier=D("1"), fx_rate=D("1")
        )
    with pytest.raises(b.SizingInputError, match="entry_price must be > 0"):
        b.LinearValuation(entry_price=D("0"), stop_price=D("95"), multiplier=D("1"), fx_rate=D("1"))
    with pytest.raises(b.SizingInputError, match="lot_size must be > 0"):
        b.SizingRequest(
            direction=Direction.LONG,
            valuation=default_valuation(),
            lot_size=D("0"),
            risk_budget=D("500"),
            available_margin=D("1000"),
            leverage=D("1"),
        )


def test_gap_stress_below_one_is_rejected():
    """跳空压力倍数不得 < 1（不能悄悄把风险估小）。"""
    with pytest.raises(b.SizingInputError, match="gap_stress_multiplier must be >= 1"):
        b.LinearValuation(
            entry_price=D("100"),
            stop_price=D("95"),
            multiplier=D("1"),
            fx_rate=D("1"),
            gap_stress_multiplier=D("0.5"),
        )


def test_negative_cost_rates_are_rejected():
    """负费用/负最低费用明确拒绝（不能靠负成本放大数量）。"""
    with pytest.raises(b.SizingInputError, match="must be >= 0"):
        b.CostModel(min_fee_per_order=D("-1"))


def test_conservative_entry_uses_worst_price_of_zone():
    """入场区取最保守价：多头取上沿、空头取下沿（条件是条件，不是成交价）。"""
    assert b.conservative_entry(Direction.LONG, D("100"), D("102")) == D("102")
    assert b.conservative_entry(Direction.SHORT, D("100"), D("102")) == D("100")
    with pytest.raises(b.SizingInputError, match="entry_zone_low must be <="):
        b.conservative_entry(Direction.LONG, D("102"), D("100"))


def test_long_decimal_precision_is_preserved():
    """长小数精度保持：不因中间上下文丢位导致成本/风险失真。"""
    valuation = default_valuation(
        entry="100.123456789012345678901234567890",
        stop="95.000000000000000000000000001",
        multiplier="1",
        fx_rate="1",
    )
    out = size(
        valuation=valuation,
        risk_budget="500",
        available_margin="10000000",
        lot_size="0.000000000000000001",
    )
    assert out.quantity is not None
    assert valuation.loss(out.quantity) <= D("500")
    assert valuation.loss(out.quantity + D("0.000000000000000001")) > D("500")


def test_result_carries_version_metadata():
    """口径版本进结果 metadata（改口径必须发新版本号）。"""
    out = size()
    assert out.sizing_version == b.SIZING_VERSION
    policy = make_policy()
    pools = b.build_capital_pools(policy, D("100000"))
    assert pools.budget_version == b.BUDGET_VERSION
    outcome = b.size_plan(
        policy,
        D("100000"),
        b.PlanSizingRequest(
            plan_id="p1",
            opportunity_id="o1",
            episode_id="e1",
            instrument_id="btc",
            market=Market.CRYPTO,
            horizon="daily",
            direction=Direction.LONG,
            entry_price=D("100"),
            stop_price=D("95"),
            lot_size=D("1"),
            multiplier=D("1"),
            fx_rate=D("1"),
        ),
    )
    assert outcome.budget_version == b.BUDGET_VERSION
    assert outcome.policy_version == policy.policy_version


def test_risk_limit_namespace_rejects_unknown_market_and_horizon():
    """风险额度键名命名空间：未知市场/级别明确拒绝（防拼写错误静默失效）。"""
    with pytest.raises(b.BudgetContractError, match="unknown market"):
        b.parse_risk_limits(make_policy(risk_limits={"market.stocks": D("100")}))
    with pytest.raises(b.BudgetContractError, match="unknown horizon"):
        b.parse_risk_limits(make_policy(risk_limits={"horizon.monthly": D("100")}))


def test_unrecognized_risk_limit_keys_are_reported_not_silently_ignored():
    """未识别键如实上报，不猜测语义（避免「配了但不生效」）。"""
    limits = b.parse_risk_limits(make_policy(risk_limits={"per_plan": D("100"), "mystery": D("1")}))
    assert limits.unrecognized_keys == ("mystery",)


def test_plan_outcome_marks_research_only_and_capital_basis():
    """研究口径标注：数量不是下单指令；非账户口径不声称实时回撤。"""
    # 必须配 daily/crypto 市场分池，否则该池市场资本为 0（整池空闲），
    # 保证金会正确地耗尽——那是 G-R01「未分配留空闲」的另一条断言。
    policy = make_policy(
        risk_limits=full_risk_limits(),
        market_splits={"daily": {"crypto": D("1.00")}},
    )
    out = b.size_plan(
        policy,
        D("100000"),
        b.PlanSizingRequest(
            plan_id="p1",
            opportunity_id="o1",
            episode_id="e1",
            instrument_id="btc",
            market=Market.CRYPTO,
            horizon="daily",
            direction=Direction.LONG,
            entry_price=D("100"),
            stop_price=D("95"),
            lot_size=D("1"),
            multiplier=D("1"),
            fx_rate=D("1"),
        ),
    )
    assert out.quantity is not None
    assert out.equity.available is False
    assert out.equity.current_drawdown is None
    assert any("research_only_plan" in note for note in out.notes)
    assert any("research_plan_budget" in note for note in out.sizing.notes)
    assert any("capital_basis=planned_total" in note for note in out.sizing.notes)
