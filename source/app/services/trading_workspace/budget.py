"""全资金预算与线性产品数量求解（W2-B2 / P04：A12 资金、仓位与风险约束）。

依据 docs/trading-workspace-algorithm-spec-20261111.md §15（A12）、
docs/trading-workspace-acceptance-matrix-20261111.md G-R01—G-R04 与
docs/trading-workspace-p00-freeze-20261116.md §2/§3。对外条目类型只读消费
``app/schemas/trading_workspace.py`` 的 ``BudgetPolicy`` / ``Market`` / ``Direction``，
本模块不改合同、不写库、不下单。

一、全资金分池（G-R01）
-----------------------
``E`` 按 ``BudgetPolicy.horizon_weights`` 拆分：周线 0.50 / 日线 0.30 / 4h 0.10 /
现金 0.10（已确认参数 #1）。周线、日线池内再按 ``market_splits`` 配置市场占比：

- 每个池内市场占比合计必须 ``<= 1``；超出即拒绝（任一级不得超过父级）。
- 未分配的差额保留为**该级别的空闲预算**，不平均摊给其他市场、不跨级别调剂
  （待定 #2「是否允许跨市场调剂」未定，未定期间一律不调剂）。
- 4h 池只允许 CRYPTO（已确认 #2）；配置其他市场明确拒绝，不静默丢弃。
- 现金保留池与策略未使用预算**分账**（已确认 #27）：``cash_reserve`` 永不计入任何
  可分配池，也不用于补保证金。``CapitalPools`` 恒等式：
  ``allocated_total + idle_total + cash_reserve == total_capital``。

金额全程 Decimal，不做业务舍入（显示精度属于展示层）；权重合计必须精确等于 1。

二、线性产品数量求解（G-R02）
-----------------------------
严格按算法合同 §15 公式：

```text
R         = min(单计划风险额度, 本级别剩余, 本市场剩余, 全局剩余)
loss(q)   = q * |entry - stop| * multiplier * FX + costs(q)
q_risk    = 满足 loss(q) <= R 的最大合法数量
q_margin  = 可用计划保证金 / (entry * multiplier * FX) * leverage 内的最大合法数量
q         = 向下取合法步长(min(q_risk, q_margin, q_liquidity, q_exposure))
```

``costs(q)`` 含**每笔最低费用**，因此总费用不是常数比例：不能把费率乘名义额当
闭式解。求解口径：

1. 费用 = 入场佣金 ``max(名义额 * 费率, 最低费用)`` + 出场佣金（按止损价名义额）
   + 双边滑点。``max(线性, 常数)`` 在 q 上单调不减，价格风险项在
   ``|entry-stop| > 0`` 时严格递增，故 ``loss(q)`` 严格单调递增且有下界
   ``q * 每单位风险``，上界由此得到（``hi = R / 每手价格风险 + 1``）。
2. 在**手数整数域** ``[0, hi]`` 上二分求满足 ``loss(q) <= R`` 的最大手数——整数域
   天然等价于「向下取合法步长」，不存在实数根后再回退的舍入缝隙。
3. **回代核验**：求解后重新计算 ``loss(q) <= R`` 与 ``loss(q + lot) > R``；
   若因上下文精度出现 1 手偏差，做有限步修正，修正后仍不满足则抛
   ``BudgetInvariantError``（内部缺陷不得静默降级成越界数量）。
4. ``q`` 取各项上限的最小值并按 ``lot_size`` 向下取整，``quantity`` 恒为
   ``lot_count * lot_size`` 的精确倍数。

``q_liquidity`` 与 ``q_exposure`` 由调用方以「最大合法数量」「最大名义敞口」给出；
未提供表示该维度不设上限（不是缺失的风险参数），并在 notes 中如实标注。

三、缺失参数时的降级（G-R04 硬约束）
-------------------------------------
| 缺失/待定项 | 结果 | 原因码 |
|---|---|---|
| 单计划风险额度未配置 | ``quantity=None`` | ``PER_PLAN_RISK_UNCONFIGURED`` |
| 级别/市场/全局风险额度未配置 | ``quantity=None`` | ``HORIZON_RISK_LIMIT_UNCONFIGURED`` 等 |
| 逆势风险额度未配置 | ``quantity=None``（**不套用顺势额度**） | ``CONTRARIAN_LIMIT_UNCONFIGURED`` |
| 逆势/重试尝试上限未配置或已用尽 | ``quantity=None`` | ``RETRY_LIMIT_UNCONFIGURED`` 等 |
| 杠杆 3X/4X/5X 语义未确认（>1 且未确认） | ``quantity=None`` | ``LEVERAGE_UNCONFIRMED`` |
| 乘数 / 汇率未知 | ``quantity=None`` | ``MULTIPLIER_UNKNOWN`` / ``FX_RATE_UNKNOWN`` |
| 无权益输入 | 只给计划配置/情景风险，``current_drawdown=None`` | ``EQUITY_UNKNOWN``（notes） |

以上任一条成立时仍返回**价格结构**（entry/stop/距离/每单位风险）与 notes，
市场研究/条件展示不被额度缺失阻断（算法合同 §15 末段）。

现货研究默认 1X（待定 #3 备注）；只有显式声明 ``leverage_capable=True`` 的产品才
读取 ``leverage_policy``，且 ``> 1`` 的候选杠杆在语义未确认前一律不给数量。

四、同标的跨级别（G-R03）
-------------------------
``summarize_cross_horizon`` 同时给出 gross / net / 多空分项与共同下行情景损失。
名义对冲只影响 net，不把 gross 归零：共同情景下风险按 gross 计量，net 仅作
「若同时对冲成立」的对照，并明确标注对冲名义抵消不等于风险归零。

版本：``BUDGET_VERSION``（分池/风险额度口径）与 ``SIZING_VERSION``（数量求解口径）。
两者都进入结果 metadata；改口径必须发新版本号，不覆盖旧结果。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal, InvalidOperation, localcontext
from typing import Any, Final

from app.schemas.trading_workspace import BudgetPolicy, Direction, Market

# ---------------------------------------------------------------------------
# 版本与词表
# ---------------------------------------------------------------------------

BUDGET_VERSION = "trading-workspace-budget-v1"
SIZING_VERSION = "trading-workspace-linear-sizing-v1"

_WORKING_PRECISION = 60
_ZERO = Decimal(0)
_ONE = Decimal(1)

HORIZON_WEEKLY = "weekly"
HORIZON_DAILY = "daily"
HORIZON_H4 = "h4"
TRADING_HORIZONS: Final[tuple[str, ...]] = (HORIZON_WEEKLY, HORIZON_DAILY, HORIZON_H4)
CASH_POOL = "cash"
POOL_KEYS: Final[tuple[str, ...]] = (*TRADING_HORIZONS, CASH_POOL)
HORIZON_LABELS: Final[dict[str, str]] = {
    HORIZON_WEEKLY: "周线",
    HORIZON_DAILY: "日线",
    HORIZON_H4: "4h",
}

# 已确认参数 #2：4h 池只分给 CRYPTO（大宗/美股只有周/日视图）。
H4_ELIGIBLE_MARKETS: Final[tuple[Market, ...]] = (Market.CRYPTO,)

# 已确认参数 #5：全账户最大可接受回撤 40% 只是容忍边界，不是收益标准，
# 也不是自动动作阈值（动作方案待定 #5，本模块永不生成清仓/追保/自动止损指令）。
MAX_DRAWDOWN_TOLERANCE = Decimal("0.40")

# 形态：风险额度键名是 BudgetPolicy.risk_limits 的扁平字符串命名空间（v1）。
RISK_LIMIT_PER_PLAN = "per_plan"
RISK_LIMIT_GLOBAL = "global"
RISK_LIMIT_CONTRARIAN = "contrarian"
RISK_LIMIT_CONTRARIAN_ATTEMPTS = "contrarian_max_attempts"
RISK_LIMIT_MAX_ATTEMPTS = "max_attempts"
RISK_LIMIT_RETRY = "retry"
_HORIZON_LIMIT_PREFIX = "horizon."
_MARKET_LIMIT_PREFIX = "market."
_INTEGER_LIMIT_KEYS: Final[frozenset[str]] = frozenset(
    {RISK_LIMIT_CONTRARIAN_ATTEMPTS, RISK_LIMIT_MAX_ATTEMPTS}
)

# 限制来源（哪一项是约束）。顺序即并列时的报告优先级。
LIMITER_RISK = "risk"
LIMITER_MARGIN = "margin"
LIMITER_LIQUIDITY = "liquidity"
LIMITER_EXPOSURE = "exposure"
LIMITER_ORDER: Final[tuple[str, ...]] = (
    LIMITER_RISK,
    LIMITER_MARGIN,
    LIMITER_LIQUIDITY,
    LIMITER_EXPOSURE,
)

# blocked_reasons 词表（前端/解释层按码渲染，不得翻译成市场方向或市场失效）。
RISK_LIMIT_UNCONFIGURED = "RISK_LIMIT_UNCONFIGURED"
PER_PLAN_RISK_UNCONFIGURED = "PER_PLAN_RISK_UNCONFIGURED"
HORIZON_RISK_LIMIT_UNCONFIGURED = "HORIZON_RISK_LIMIT_UNCONFIGURED"
MARKET_RISK_LIMIT_UNCONFIGURED = "MARKET_RISK_LIMIT_UNCONFIGURED"
GLOBAL_RISK_LIMIT_UNCONFIGURED = "GLOBAL_RISK_LIMIT_UNCONFIGURED"
GLOBAL_RISK_LIMIT_EXHAUSTED = "GLOBAL_RISK_LIMIT_EXHAUSTED"
HORIZON_RISK_LIMIT_EXHAUSTED = "HORIZON_RISK_LIMIT_EXHAUSTED"
MARKET_RISK_LIMIT_EXHAUSTED = "MARKET_RISK_LIMIT_EXHAUSTED"
CONTRARIAN_LIMIT_UNCONFIGURED = "CONTRARIAN_LIMIT_UNCONFIGURED"
CONTRARIAN_ATTEMPT_LIMIT_UNCONFIGURED = "CONTRARIAN_ATTEMPT_LIMIT_UNCONFIGURED"
ATTEMPT_LIMIT_UNCONFIGURED = "ATTEMPT_LIMIT_UNCONFIGURED"
ATTEMPT_LIMIT_REACHED = "ATTEMPT_LIMIT_REACHED"
RETRY_LIMIT_UNCONFIGURED = "RETRY_LIMIT_UNCONFIGURED"
LEVERAGE_UNCONFIGURED = "LEVERAGE_UNCONFIGURED"
LEVERAGE_UNCONFIRMED = "LEVERAGE_UNCONFIRMED"
MULTIPLIER_UNKNOWN = "MULTIPLIER_UNKNOWN"
FX_RATE_UNKNOWN = "FX_RATE_UNKNOWN"
STOP_DISTANCE_NOT_POSITIVE = "STOP_DISTANCE_NOT_POSITIVE"
PROTECTIVE_STOP_NOT_ON_RISK_SIDE = "PROTECTIVE_STOP_NOT_ON_RISK_SIDE"
RISK_BUDGET_EXHAUSTED = "RISK_BUDGET_EXHAUSTED"
RISK_BUDGET_BELOW_MINIMUM_LOT = "RISK_BUDGET_BELOW_MINIMUM_LOT"
MARGIN_BUDGET_UNCONFIGURED = "MARGIN_BUDGET_UNCONFIGURED"
MARGIN_BUDGET_EXHAUSTED = "MARGIN_BUDGET_EXHAUSTED"
MARGIN_BUDGET_BELOW_MINIMUM_LOT = "MARGIN_BUDGET_BELOW_MINIMUM_LOT"
LIQUIDITY_LIMIT_BELOW_MINIMUM_LOT = "LIQUIDITY_LIMIT_BELOW_MINIMUM_LOT"
EXPOSURE_LIMIT_BELOW_MINIMUM_LOT = "EXPOSURE_LIMIT_BELOW_MINIMUM_LOT"
BELOW_MIN_NOTIONAL = "BELOW_MIN_NOTIONAL"
BUDGET_SCOPE_EXHAUSTED = "BUDGET_SCOPE_EXHAUSTED"

# 求解期允许的 1 手精度修正次数（上下文精度边界）；超出即内部缺陷。
_MAX_LOT_CORRECTIONS = 4
# 二分迭代上限：cap_lots 是 Python int，正常迭代 log2(cap_lots) 次。
_MAX_SEARCH_STEPS = 4096


# ---------------------------------------------------------------------------
# 错误类型
# ---------------------------------------------------------------------------


class BudgetContractError(ValueError):
    """预算/风险配置违反已冻结约束（比例合计、父级上限、市场资格）。"""


class BudgetInvariantError(RuntimeError):
    """回代核验失败：结果不满足约束（内部缺陷，禁止静默降级成越界数量）。"""


class SizingInputError(ValueError):
    """数量求解输入非法（float/非有限/负值/未知工具能力）。"""


# ---------------------------------------------------------------------------
# Decimal 基础设施
# ---------------------------------------------------------------------------


def _as_exact_decimal(
    name: str,
    value: Any,
    error_cls: type[ValueError] = SizingInputError,
) -> Decimal:
    """精确 Decimal 解析：float/bool 一律拒绝（金额、数量、价格禁 float）。"""
    if isinstance(value, bool) or isinstance(value, float):
        raise error_cls(f"{name} must be an exact Decimal/int/str, float is forbidden")
    if isinstance(value, Decimal):
        parsed = value
    elif isinstance(value, int):
        parsed = Decimal(value)
    elif isinstance(value, str):
        try:
            parsed = Decimal(value.strip())
        except InvalidOperation:
            raise error_cls(f"{name} is not a valid decimal: {value!r}") from None
    else:
        raise error_cls(f"{name} must be an exact Decimal/int/str, got {type(value).__name__}")
    if not parsed.is_finite():
        raise error_cls(f"{name} must be finite, got {parsed!r}")
    return parsed


def _precision_for(*values: Decimal) -> int:
    """按输入位数放大工作精度：保证乘法/除法在终止小数上精确。"""
    digits = 0
    scale = 0
    for value in values:
        exponent = value.as_tuple().exponent
        digits += len(value.as_tuple().digits)
        if isinstance(exponent, int):
            scale += abs(exponent)
    return max(_WORKING_PRECISION, digits + scale + 30)


def floor_to_lot(value: Decimal | int | str, lot_size: Decimal | int | str) -> Decimal:
    """向下取合法步长：返回 <= value 的最大 ``lot_size`` 整数倍。

    - ``value <= 0`` 返回 0（数量/敞口不为负，也不制造负仓）；
    - 除法后**回代核验** ``result <= value`` 且 ``result + lot > value``，
      修正上下文精度可能造成的 1 手偏差；修正后仍越界抛 BudgetInvariantError。
    """
    amount = _as_exact_decimal("value", value)
    lot = _as_exact_decimal("lot_size", lot_size)
    if lot <= 0:
        raise SizingInputError("lot_size must be > 0")
    if amount <= 0:
        return _ZERO
    with localcontext() as ctx:
        ctx.prec = _precision_for(amount, lot)
        lots = (amount / lot).to_integral_value(rounding=ROUND_FLOOR)
        for _ in range(_MAX_LOT_CORRECTIONS):
            if lots > 0 and lots * lot > amount:
                lots -= 1
                continue
            if (lots + 1) * lot <= amount:
                lots += 1
                continue
            break
        else:
            raise BudgetInvariantError(
                f"floor_to_lot did not converge for value={amount} lot={lot}"
            )
        result = lots * lot
        if result > amount or result + lot <= amount or result < 0:
            raise BudgetInvariantError(
                f"floor_to_lot verification failed for value={amount} lot={lot}: {result}"
            )
        return result


def _lots_for_quantity(quantity: Decimal, lot_size: Decimal) -> int:
    """把已按步长对齐的数量换回手数；非整倍数说明构造错误，明确拒绝。"""
    with localcontext() as ctx:
        ctx.prec = _precision_for(quantity, lot_size)
        lots = (quantity / lot_size).to_integral_value(rounding=ROUND_FLOOR)
        if lots * lot_size != quantity:
            raise BudgetInvariantError(
                f"quantity {quantity} is not a multiple of lot_size {lot_size}"
            )
        return int(lots)


def max_lots_within(
    budget: Decimal | int | str,
    cost_per_unit: Decimal | int | str,
    lot_size: Decimal | int | str,
) -> Decimal:
    """``quantity * cost_per_unit <= budget`` 约束下的最大合法数量（精确、向下）。

    用于保证金与敞口上限：``budget`` 是可用保证金×杠杆或最大名义敞口，
    ``cost_per_unit`` 是每 1 个产品单位占用的报告币种金额（= 单位名义额）。
    先在**手数整数域**取整（``lots = floor(budget / (cost_per_unit * lot))``），
    再用精确乘积双向回代核验——绝不因上下文舍入给出超过上限的数量，也不向上
    取整到多一手。
    """
    limit = _as_exact_decimal("budget", budget)
    unit = _as_exact_decimal("cost_per_unit", cost_per_unit)
    lot = _as_exact_decimal("lot_size", lot_size)
    if lot <= 0:
        raise SizingInputError("lot_size must be > 0")
    if unit <= 0:
        raise SizingInputError("cost_per_unit must be > 0")
    if limit <= 0:
        return _ZERO
    with localcontext() as ctx:
        ctx.prec = _precision_for(limit, unit, lot) + 10
        per_lot = unit * lot
        if per_lot <= 0:  # pragma: no cover - 单位/步长已校验为正
            raise BudgetInvariantError("per-lot cost must be > 0")
        lots = (limit / per_lot).to_integral_value(rounding=ROUND_FLOOR)
        for _ in range(_MAX_LOT_CORRECTIONS):
            if lots > 0 and lots * per_lot > limit:
                lots -= 1
                continue
            if (lots + 1) * per_lot <= limit:
                lots += 1
                continue
            break
        else:
            raise BudgetInvariantError(
                f"max_lots_within did not converge for budget={limit} per_lot={per_lot}"
            )
        quantity = lots * lot
        if quantity * unit > limit:
            raise BudgetInvariantError(
                f"lot-aligned quantity {quantity} exceeds cap {limit} at unit cost {unit}"
            )
        if (lots + 1) * per_lot <= limit:
            raise BudgetInvariantError("maximality violated for lot-aligned cap")
        return quantity


# ---------------------------------------------------------------------------
# 费用与线性估值（loss(q) 的唯一实现）
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CostModel:
    """线性产品费用模型：佣金 + 滑点，含每笔最低费用。

    最低费用按**每笔订单**计（入场、出场各算一次），所以 q 很小时总费用近似
    常数，不能把 ``costs(q)`` 当常数费率乘名义额——这正是需要单调有界求根的原因。
    滑点按名义额比例、双边各计；它进入风险估算，但不保证止损在指定价成交。
    """

    entry_fee_rate: Decimal = _ZERO
    exit_fee_rate: Decimal = _ZERO
    min_fee_per_order: Decimal = _ZERO
    entry_slippage_rate: Decimal = _ZERO
    exit_slippage_rate: Decimal = _ZERO

    def __post_init__(self) -> None:
        for name in (
            "entry_fee_rate",
            "exit_fee_rate",
            "min_fee_per_order",
            "entry_slippage_rate",
            "exit_slippage_rate",
        ):
            value = _as_exact_decimal(f"CostModel.{name}", getattr(self, name))
            if value < 0:
                raise SizingInputError(f"CostModel.{name} must be >= 0")
            object.__setattr__(self, name, value)


@dataclass(frozen=True, slots=True)
class CostBreakdown:
    """单次计划（入场 + 出场）的费用明细，报告币种。"""

    entry_fee: Decimal
    exit_fee: Decimal
    slippage: Decimal
    total: Decimal


_NO_COSTS = CostBreakdown(_ZERO, _ZERO, _ZERO, _ZERO)


@dataclass(frozen=True, slots=True)
class LinearValuation:
    """线性产品的估值事实 + 费用模型。

    ``multiplier`` / ``fx_rate`` 允许 None：未知时由求解器给出 blocked reason，
    并且仍然可以输出价格结构（entry/stop/距离），不阻断市场研究展示。
    ``gap_stress_multiplier`` 是对价格风险项的跳空压力倍数（默认 1 = 严格按
    算法合同公式）；放大后风险估算更高，但**不**意味着止损能在该价位成交。
    """

    entry_price: Decimal
    stop_price: Decimal
    multiplier: Decimal | None
    fx_rate: Decimal | None
    costs: CostModel = CostModel()
    gap_stress_multiplier: Decimal = _ONE

    def __post_init__(self) -> None:
        entry = _as_exact_decimal("entry_price", self.entry_price)
        stop = _as_exact_decimal("stop_price", self.stop_price)
        if entry <= 0:
            raise SizingInputError("entry_price must be > 0")
        if stop < 0:
            raise SizingInputError("stop_price must be >= 0")
        object.__setattr__(self, "entry_price", entry)
        object.__setattr__(self, "stop_price", stop)
        if self.multiplier is not None:
            multiplier = _as_exact_decimal("multiplier", self.multiplier)
            if multiplier <= 0:
                raise SizingInputError("multiplier must be > 0")
            object.__setattr__(self, "multiplier", multiplier)
        if self.fx_rate is not None:
            fx_rate = _as_exact_decimal("fx_rate", self.fx_rate)
            if fx_rate <= 0:
                raise SizingInputError("fx_rate must be > 0")
            object.__setattr__(self, "fx_rate", fx_rate)
        gap = _as_exact_decimal("gap_stress_multiplier", self.gap_stress_multiplier)
        if gap < 1:
            raise SizingInputError("gap_stress_multiplier must be >= 1")
        object.__setattr__(self, "gap_stress_multiplier", gap)

    @property
    def known_scale(self) -> bool:
        return self.multiplier is not None and self.fx_rate is not None

    def stop_distance(self) -> Decimal:
        return abs(self.entry_price - self.stop_price)

    def _require_scale(self) -> tuple[Decimal, Decimal]:
        if self.multiplier is None or self.fx_rate is None:
            raise SizingInputError("multiplier/fx_rate must be known before valuation")
        return self.multiplier, self.fx_rate

    def notional(self, quantity: Decimal | int | str) -> Decimal:
        """入场名义额（报告币种）：q * entry * multiplier * FX。"""
        qty = _as_exact_decimal("quantity", quantity)
        if qty <= 0:
            return _ZERO
        multiplier, fx_rate = self._require_scale()
        with localcontext() as ctx:
            ctx.prec = _precision_for(qty, self.entry_price, multiplier, fx_rate)
            return qty * self.entry_price * multiplier * fx_rate

    def exit_notional(self, quantity: Decimal | int | str) -> Decimal:
        """出场名义额（按保护止损价估值，报告币种）。"""
        qty = _as_exact_decimal("quantity", quantity)
        if qty <= 0:
            return _ZERO
        multiplier, fx_rate = self._require_scale()
        with localcontext() as ctx:
            ctx.prec = _precision_for(qty, self.stop_price, multiplier, fx_rate)
            return qty * self.stop_price * multiplier * fx_rate

    def fees(self, quantity: Decimal | int | str) -> CostBreakdown:
        """出入场佣金（各自 max(名义额*费率, 最低费用)）+ 双边滑点。"""
        qty = _as_exact_decimal("quantity", quantity)
        if qty <= 0:
            return _NO_COSTS
        notion = self.notional(qty)
        exit_notion = self.exit_notional(qty)
        costs = self.costs
        with localcontext() as ctx:
            ctx.prec = _precision_for(notion, exit_notion, costs.min_fee_per_order)
            entry_fee = max(notion * costs.entry_fee_rate, costs.min_fee_per_order)
            exit_fee = max(exit_notion * costs.exit_fee_rate, costs.min_fee_per_order)
            slippage = notion * costs.entry_slippage_rate + exit_notion * costs.exit_slippage_rate
            return CostBreakdown(
                entry_fee=entry_fee,
                exit_fee=exit_fee,
                slippage=slippage,
                total=entry_fee + exit_fee + slippage,
            )

    def price_risk_per_unit(self) -> Decimal:
        """每 1 个产品单位在止损距离上的价格风险（含跳空压力倍数）。"""
        multiplier, fx_rate = self._require_scale()
        with localcontext() as ctx:
            ctx.prec = _precision_for(
                self.entry_price, self.stop_price, multiplier, fx_rate, self.gap_stress_multiplier
            )
            return self.stop_distance() * self.gap_stress_multiplier * multiplier * fx_rate

    def price_risk(self, quantity: Decimal | int | str) -> Decimal:
        qty = _as_exact_decimal("quantity", quantity)
        if qty <= 0:
            return _ZERO
        with localcontext() as ctx:
            ctx.prec = _precision_for(qty, self.entry_price, self.stop_price)
            return qty * self.price_risk_per_unit()

    def loss(self, quantity: Decimal | int | str) -> Decimal:
        """``loss(q) = q * |entry-stop| * multiplier * FX * gap + costs(q)``。"""
        qty = _as_exact_decimal("quantity", quantity)
        if qty <= 0:
            return _ZERO
        with localcontext() as ctx:
            ctx.prec = _precision_for(qty, self.entry_price, self.stop_price) + 10
            return self.price_risk(qty) + self.fees(qty).total


# ---------------------------------------------------------------------------
# 数量求解（G-R02）
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PriceStructure:
    """价格结构：额度缺失时仍然可展示的研究信息（算法合同 §15 末段）。"""

    direction: Direction
    entry_price: Decimal
    stop_price: Decimal
    stop_distance: Decimal
    stop_distance_pct: Decimal | None
    risk_per_unit_report: Decimal | None
    gap_stress_multiplier: Decimal

    @property
    def risk_side_ok(self) -> bool:
        if self.direction == Direction.LONG:
            return self.stop_price < self.entry_price
        return self.stop_price > self.entry_price


def _price_structure(direction: Direction, valuation: LinearValuation) -> PriceStructure:
    distance = valuation.stop_distance()
    pct: Decimal | None = None
    if valuation.entry_price > 0:
        with localcontext() as ctx:
            ctx.prec = _precision_for(valuation.entry_price, distance)
            pct = distance / valuation.entry_price
    per_unit: Decimal | None = None
    if valuation.known_scale:
        per_unit = valuation.price_risk_per_unit()
    return PriceStructure(
        direction=direction,
        entry_price=valuation.entry_price,
        stop_price=valuation.stop_price,
        stop_distance=distance,
        stop_distance_pct=pct,
        risk_per_unit_report=per_unit,
        gap_stress_multiplier=valuation.gap_stress_multiplier,
    )


@dataclass(frozen=True, slots=True)
class SizingRequest:
    """单计划数量求解输入。

    - ``risk_budget``（R）由 ``BudgetBook.resolve_risk_budget`` 或调用方给出；
    - ``leverage`` 必须是**已确认**的候选杠杆（现货研究默认 1）；
    - ``liquidity_max_quantity`` / ``exposure_max_notional`` 为 None 表示不设上限。
    """

    direction: Direction
    valuation: LinearValuation
    lot_size: Decimal
    min_notional: Decimal = _ZERO
    risk_budget: Decimal | None = None
    available_margin: Decimal | None = None
    leverage: Decimal | None = None
    liquidity_max_quantity: Decimal | None = None
    exposure_max_notional: Decimal | None = None
    research_only: bool = True
    capital_basis: str = "plan_configuration"

    def __post_init__(self) -> None:
        lot = _as_exact_decimal("lot_size", self.lot_size)
        if lot <= 0:
            raise SizingInputError("lot_size must be > 0")
        object.__setattr__(self, "lot_size", lot)
        min_notional = _as_exact_decimal("min_notional", self.min_notional)
        if min_notional < 0:
            raise SizingInputError("min_notional must be >= 0")
        object.__setattr__(self, "min_notional", min_notional)
        for name in ("risk_budget", "available_margin", "liquidity_max_quantity"):
            raw = getattr(self, name)
            if raw is None:
                continue
            value = _as_exact_decimal(name, raw)
            object.__setattr__(self, name, value)
        if self.exposure_max_notional is not None:
            exposure = _as_exact_decimal("exposure_max_notional", self.exposure_max_notional)
            if exposure < 0:
                raise SizingInputError("exposure_max_notional must be >= 0")
            object.__setattr__(self, "exposure_max_notional", exposure)
        if self.leverage is not None:
            leverage = _as_exact_decimal("leverage", self.leverage)
            if leverage <= 0:
                raise SizingInputError("leverage must be > 0")
            object.__setattr__(self, "leverage", leverage)
        if not isinstance(self.direction, Direction):
            try:
                object.__setattr__(self, "direction", Direction(self.direction))
            except ValueError:
                raise SizingInputError(f"unknown direction {self.direction!r}") from None


@dataclass(frozen=True, slots=True)
class SizingResult:
    """数量求解结果：明细 + 限制来源 + 明确 blocked_reasons。

    ``quantity is None`` 表示**不给出可执行数量**（参数缺失或预算不足）；
    此时 ``price_structure`` 仍然有值，供市场研究/条件展示使用。
    """

    quantity: Decimal | None
    lot_count: int | None
    risk_budget: Decimal | None
    risk_amount: Decimal | None
    risk_headroom: Decimal | None
    price_risk: Decimal | None
    fees: CostBreakdown | None
    margin_required: Decimal | None
    notional: Decimal | None
    leverage: Decimal | None
    binding_constraints: tuple[str, ...]
    limiter: str | None
    quantity_risk_limit: Decimal | None
    quantity_margin_limit: Decimal | None
    quantity_liquidity_limit: Decimal | None
    quantity_exposure_limit: Decimal | None
    risk_binding: bool
    price_structure: PriceStructure
    blocked_reasons: tuple[str, ...]
    notes: tuple[str, ...]
    sizing_version: str = SIZING_VERSION

    @property
    def available(self) -> bool:
        return self.quantity is not None


def _search_max_lots(
    valuation: LinearValuation,
    lot_size: Decimal,
    risk_budget: Decimal,
) -> int:
    """求满足 ``loss(q) <= R`` 的**真实**最大手数（独立于保证金/流动性/敞口上限）。

    上界来源：``costs(q) >= 0``，故 ``loss(q) >= q * 每单位价格风险``。
    令 ``hi = floor(R / (lot * 每单位价格风险)) + 1``，则 ``loss(hi*lot) > R``
    必然成立（``hi`` 手的价格风险单项已超额）。这把「无限搜索」变成
    ``log2(hi)`` 次二分，对极小止损距离也有限且精确。

    返回的手数已双向回代核验：``loss(lots*lot) <= R`` 且 ``loss((lots+1)*lot) > R``。
    """
    per_unit_price_risk = valuation.price_risk_per_unit()
    if per_unit_price_risk <= 0:
        raise BudgetInvariantError("per-unit price risk must be > 0 for a positive stop distance")
    per_lot_price_risk = lot_size * per_unit_price_risk
    if per_lot_price_risk <= 0:  # pragma: no cover - 步长/风险已校验为正
        raise BudgetInvariantError("per-lot price risk must be > 0")
    if risk_budget <= 0:
        return 0

    with localcontext() as ctx:
        ctx.prec = _precision_for(risk_budget, per_lot_price_risk) + 20
        estimate = (risk_budget / per_lot_price_risk).to_integral_value(rounding=ROUND_FLOOR)
        hi = int(estimate) + 1
    if hi < 1:  # pragma: no cover - estimate >= 0 时 hi >= 1
        hi = 1
    if valuation.loss(hi * lot_size) <= risk_budget:  # pragma: no cover - 上界性质
        raise BudgetInvariantError(
            "analytic upper bound failed: loss(hi) must exceed the risk budget"
        )

    # 不变量：loss(lo*lot) <= R < loss(hi*lot)
    lo = 0
    steps = 0
    while hi - lo > 1:
        steps += 1
        if steps > _MAX_SEARCH_STEPS:
            raise BudgetInvariantError("risk search exceeded step budget")
        mid = (lo + hi) // 2
        if valuation.loss(mid * lot_size) <= risk_budget:
            lo = mid
        else:
            hi = mid

    # 上下文精度可能在边界留下 1 手误差：有限步修正后再核验两侧。
    for _ in range(_MAX_LOT_CORRECTIONS):
        if lo > 0 and valuation.loss(lo * lot_size) > risk_budget:
            lo -= 1
            continue
        if valuation.loss((lo + 1) * lot_size) <= risk_budget:
            lo += 1
            continue
        break
    else:
        raise BudgetInvariantError("risk search correction did not converge")

    if valuation.loss(lo * lot_size) > risk_budget:  # pragma: no cover - 已修正
        raise BudgetInvariantError(
            f"loss({lo} lots) exceeds risk budget {risk_budget} after back-substitution"
        )
    if valuation.loss((lo + 1) * lot_size) <= risk_budget:  # pragma: no cover - 已修正
        raise BudgetInvariantError(
            f"risk maximality violated: {lo + 1} lots still fit budget {risk_budget}"
        )
    return lo


def size_linear_plan(request: SizingRequest) -> SizingResult:
    """按算法合同 §15 公式求线性产品的计划数量。

    顺序：校验价格结构与估值事实 -> 求 R/保证金额度 -> 解 q_risk ->
    q_margin / q_liquidity / q_exposure -> 取最小并向下取步长 -> 回代核验。
    缺任一风险参数时返回 ``quantity=None`` + 明确原因，不返回 0 冒充可执行。
    """
    valuation = request.valuation
    structure = _price_structure(request.direction, valuation)
    reasons: list[str] = []
    notes: list[str] = []

    distance = structure.stop_distance
    if distance <= 0:
        # ATR=0 / 止损与入场同价：没有价格风险边界，不得推数量。
        reasons.append(STOP_DISTANCE_NOT_POSITIVE)
    elif not structure.risk_side_ok:
        # 多头止损必须在入场下方，空头镜像（A11 几何语义）。
        reasons.append(PROTECTIVE_STOP_NOT_ON_RISK_SIDE)

    if valuation.multiplier is None:
        reasons.append(MULTIPLIER_UNKNOWN)
    if valuation.fx_rate is None:
        reasons.append(FX_RATE_UNKNOWN)

    if request.risk_budget is None:
        reasons.append(RISK_LIMIT_UNCONFIGURED)
    elif request.risk_budget <= 0:
        reasons.append(RISK_BUDGET_EXHAUSTED)

    if request.available_margin is None:
        reasons.append(MARGIN_BUDGET_UNCONFIGURED)
    elif request.available_margin <= 0:
        reasons.append(MARGIN_BUDGET_EXHAUSTED)

    if request.leverage is None:
        reasons.append(LEVERAGE_UNCONFIGURED)

    if request.liquidity_max_quantity is None:
        notes.append("liquidity_cap_not_provided: 未提供流动性上限，数量不受该维度约束")
    if request.exposure_max_notional is None:
        notes.append("exposure_cap_not_provided: 未提供敞口上限，数量不受该维度约束")

    if reasons:
        return _blocked_result(request, structure, reasons, notes)

    # 到这里 R / 保证金 / 杠杆已确认，且乘数与汇率已知（由上方 reasons 保证）。
    if (
        request.risk_budget is None or request.available_margin is None or request.leverage is None
    ):  # pragma: no cover - 防御性分支，逻辑上不可达
        raise BudgetInvariantError("sizing preconditions not met after reason checks")
    risk_budget = request.risk_budget
    available_margin = request.available_margin
    leverage = request.leverage

    notional_per_unit = valuation.notional(_ONE)
    if notional_per_unit <= 0:
        raise BudgetInvariantError("notional per unit must be > 0")

    with localcontext() as ctx:
        ctx.prec = _precision_for(available_margin, leverage, notional_per_unit)
        margin_capacity = available_margin * leverage
    q_margin = max_lots_within(margin_capacity, notional_per_unit, request.lot_size)

    q_liquidity: Decimal | None = None
    if request.liquidity_max_quantity is not None:
        q_liquidity = floor_to_lot(request.liquidity_max_quantity, request.lot_size)

    q_exposure: Decimal | None = None
    if request.exposure_max_notional is not None:
        q_exposure = max_lots_within(
            request.exposure_max_notional, notional_per_unit, request.lot_size
        )

    competing: list[Decimal] = [q_margin]
    if q_liquidity is not None:
        competing.append(q_liquidity)
    if q_exposure is not None:
        competing.append(q_exposure)
    cap_quantity = min(competing)

    q_risk = _search_max_lots(valuation, request.lot_size, risk_budget) * request.lot_size
    quantity = min(q_risk, cap_quantity)
    if quantity <= 0:
        zero_reasons: list[str] = []
        if q_risk == 0:
            zero_reasons.append(RISK_BUDGET_BELOW_MINIMUM_LOT)
        if q_margin == 0:
            zero_reasons.append(MARGIN_BUDGET_BELOW_MINIMUM_LOT)
        if q_liquidity is not None and q_liquidity == 0:
            zero_reasons.append(LIQUIDITY_LIMIT_BELOW_MINIMUM_LOT)
        if q_exposure is not None and q_exposure == 0:
            zero_reasons.append(EXPOSURE_LIMIT_BELOW_MINIMUM_LOT)
        if not zero_reasons:  # pragma: no cover - 上式必有一项为 0
            zero_reasons.append(RISK_BUDGET_BELOW_MINIMUM_LOT)
        return _blocked_result(request, structure, zero_reasons, notes)

    notional = valuation.notional(quantity)
    if notional < request.min_notional:
        notes.append(
            "min_notional_rejected: 满足风险/保证金上限的最大数量名义额 "
            f"{notional} 低于产品最小名义 {request.min_notional}；"
            "放大到最小名义会突破风险额度，故不给出数量"
        )
        return _blocked_result(request, structure, [BELOW_MIN_NOTIONAL], notes)

    lot_count = _lots_for_quantity(quantity, request.lot_size)
    fees = valuation.fees(quantity)
    risk_amount = valuation.loss(quantity)
    price_risk = valuation.price_risk(quantity)
    with localcontext() as ctx:
        ctx.prec = _precision_for(notional, leverage)
        margin_required = notional / leverage

    # --- 回代核验（G-R02：越界 0 次） ---------------------------------------
    if risk_amount > risk_budget:
        raise BudgetInvariantError(
            f"risk_amount {risk_amount} exceeds budget {risk_budget} for quantity {quantity}"
        )
    if margin_required > available_margin:
        raise BudgetInvariantError(f"margin {margin_required} exceeds available {available_margin}")
    if q_liquidity is not None and quantity > q_liquidity:
        raise BudgetInvariantError("quantity exceeds liquidity cap")
    if q_exposure is not None and quantity > q_exposure:
        raise BudgetInvariantError("quantity exceeds exposure cap")
    if lot_count * request.lot_size != quantity:
        raise BudgetInvariantError("quantity is not lot-aligned")
    # 只有当风险项就是最终约束时才要求「再加一手必越界」；被其他上限截断时，
    # 风险上限本就高于最终数量，不能对最终数量断言最大性。
    if q_risk == quantity and valuation.loss(quantity + request.lot_size) <= risk_budget:
        raise BudgetInvariantError(
            "risk-maximality violated: one more lot would still fit the risk budget"
        )

    binding: list[str] = []
    if q_risk == quantity:
        binding.append(LIMITER_RISK)
    if q_margin == quantity:
        binding.append(LIMITER_MARGIN)
    if q_liquidity is not None and q_liquidity == quantity:
        binding.append(LIMITER_LIQUIDITY)
    if q_exposure is not None and q_exposure == quantity:
        binding.append(LIMITER_EXPOSURE)
    binding_tuple = tuple(name for name in LIMITER_ORDER if name in binding)
    # 各上限都严格大于数量时（例如风险上限与保证金同时宽松），风险项仍是
    # 决定谁能走到这一步的口径，按 risk 报告，避免给出空 limiter。
    limiter = binding_tuple[0] if binding_tuple else LIMITER_RISK

    if valuation.gap_stress_multiplier > 1:
        notes.append(
            "gap_stress_applied: 价格风险项已按 "
            f"{valuation.gap_stress_multiplier} 倍跳空压力放大；"
            "压力估算不保证止损在指定价成交"
        )
    notes.append(
        "research_plan_budget: 数量/保证金/敞口是按计划配置推算的研究参数，"
        "不是真实账户可用保证金、不是成交或下单指令"
        if request.research_only
        else "capital_basis_note: 数量/保证金按所给资本口径推算"
    )
    if request.capital_basis != "account_equity":
        notes.append(
            f"capital_basis={request.capital_basis}: 资本口径不是实时账户权益，"
            "不得据此声称实时回撤或真实可用保证金"
        )

    return SizingResult(
        quantity=quantity,
        lot_count=lot_count,
        risk_budget=risk_budget,
        risk_amount=risk_amount,
        risk_headroom=risk_budget - risk_amount,
        price_risk=price_risk,
        fees=fees,
        margin_required=margin_required,
        notional=notional,
        leverage=leverage,
        binding_constraints=binding_tuple,
        limiter=limiter,
        quantity_risk_limit=q_risk,
        quantity_margin_limit=q_margin,
        quantity_liquidity_limit=q_liquidity,
        quantity_exposure_limit=q_exposure,
        risk_binding=q_risk <= cap_quantity,
        price_structure=structure,
        blocked_reasons=(),
        notes=tuple(notes),
    )


def _blocked_result(
    request: SizingRequest,
    structure: PriceStructure,
    reasons: Iterable[str],
    notes: Iterable[str],
) -> SizingResult:
    """不给可执行数量，但保留价格结构与学生成原因（研究信息继续可用）。"""
    merged = tuple(dict.fromkeys(reasons))
    extra = list(notes)
    extra.append(
        "quantity_blocked: 未给出可执行数量；价格结构、触发条件与情景风险仍可展示，"
        "不得用 0 数量或默认数量替代"
    )
    return SizingResult(
        quantity=None,
        lot_count=None,
        risk_budget=request.risk_budget,
        risk_amount=None,
        risk_headroom=None,
        price_risk=None,
        fees=None,
        margin_required=None,
        notional=None,
        leverage=request.leverage,
        binding_constraints=(),
        limiter=None,
        quantity_risk_limit=None,
        quantity_margin_limit=None,
        quantity_liquidity_limit=None,
        quantity_exposure_limit=None,
        risk_binding=False,
        price_structure=structure,
        blocked_reasons=merged,
        notes=tuple(extra),
    )


def conservative_entry(
    direction: Direction,
    entry_zone_low: Decimal,
    entry_zone_high: Decimal,
) -> Decimal:
    """入场区的最保守成交价：多头取上沿，空头取下沿（风险按最不利入场估）。

    条件满足不等于已成交（contract-v1 Plan 语义）；这里只做计划风险约束下的
    保守取价，不表示已在该价位成交。
    """
    low = _as_exact_decimal("entry_zone_low", entry_zone_low)
    high = _as_exact_decimal("entry_zone_high", entry_zone_high)
    if low > high:
        raise SizingInputError("entry_zone_low must be <= entry_zone_high")
    return high if direction == Direction.LONG else low


# ---------------------------------------------------------------------------
# 全资金分池（G-R01）
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MarketAllocation:
    """某一级别池内的市场分配：capital = 父级资本 * share（精确 Decimal）。"""

    market: Market
    share: Decimal
    capital: Decimal


@dataclass(frozen=True, slots=True)
class HorizonPool:
    """一个交易级别的资金池：权重、资本、市场分配与未分配空闲预算。"""

    horizon: str
    weight: Decimal
    capital: Decimal
    allocations: tuple[MarketAllocation, ...]
    unallocated: Decimal
    eligible_markets: tuple[Market, ...]

    def allocation(self, market: Market) -> MarketAllocation | None:
        target = Market(market)
        for item in self.allocations:
            if item.market == target:
                return item
        return None

    def market_capital(self, market: Market) -> Decimal:
        item = self.allocation(market)
        return item.capital if item is not None else _ZERO


@dataclass(frozen=True, slots=True)
class CapitalPools:
    """全资金分池结果。

    恒等式（G-R01）：``allocated_total + idle_total + cash_reserve == total_capital``。
    现金保留池是独立账本：不出现在任何 ``HorizonPool.allocations`` 中，也不计入
    ``strategy_capital``，默认不允许挪用补保证金（已确认 #27）。
    """

    policy_version: str
    report_currency: str
    capital_basis: str
    total_capital: Decimal
    horizons: tuple[HorizonPool, ...]
    cash_reserve: Decimal
    cash_weight: Decimal
    strategy_capital: Decimal
    allocated_total: Decimal
    idle_total: Decimal
    notes: tuple[str, ...]
    budget_version: str = BUDGET_VERSION

    def horizon(self, name: str) -> HorizonPool:
        for pool in self.horizons:
            if pool.horizon == name:
                return pool
        raise BudgetContractError(
            f"unknown horizon {name!r}; expected one of {list(TRADING_HORIZONS)}"
        )

    def market_capital(self, horizon: str, market: Market) -> Decimal:
        return self.horizon(horizon).market_capital(market)

    def idle(self, horizon: str) -> Decimal:
        return self.horizon(horizon).unallocated

    def allocations(self) -> tuple[tuple[str, MarketAllocation], ...]:
        return tuple((pool.horizon, item) for pool in self.horizons for item in pool.allocations)


def _validate_horizon_weights(weights: Mapping[str, Any]) -> dict[str, Decimal]:
    missing = [key for key in POOL_KEYS if key not in weights]
    if missing:
        raise BudgetContractError(
            f"horizon_weights missing keys {missing}; "
            f"已确认分池为 weekly/daily/h4/cash（已确认参数 #1）"
        )
    unknown = [key for key in weights if key not in POOL_KEYS]
    if unknown:
        raise BudgetContractError(
            f"horizon_weights has unknown keys {unknown}; expected {list(POOL_KEYS)}"
        )
    parsed = {
        key: _as_exact_decimal(f"horizon_weights.{key}", weights[key], BudgetContractError)
        for key in POOL_KEYS
    }
    negative = [key for key, value in parsed.items() if value < 0]
    if negative:
        raise BudgetContractError(f"horizon_weights must be >= 0, got negative {negative}")
    total = sum(parsed.values(), _ZERO)
    if total != _ONE:
        raise BudgetContractError(f"horizon_weights must total exactly 1 (G-R01), got {total}")
    return parsed


def _validate_market_splits(
    splits: Mapping[str, Mapping[str, Any]],
) -> dict[str, tuple[tuple[Market, Decimal], ...]]:
    unknown_horizons = [key for key in splits if key not in TRADING_HORIZONS]
    if unknown_horizons:
        raise BudgetContractError(
            f"market_splits has unknown pool keys {unknown_horizons}; "
            f"现金池不接受市场分配，expected {list(TRADING_HORIZONS)}"
        )
    result: dict[str, tuple[tuple[Market, Decimal], ...]] = {}
    for horizon in TRADING_HORIZONS:
        raw = splits.get(horizon, {})
        if not isinstance(raw, Mapping):
            raise BudgetContractError(f"market_splits.{horizon} must be a mapping")
        parsed: dict[Market, Decimal] = {}
        for market_key, share_raw in raw.items():
            try:
                market = Market(str(market_key))
            except ValueError:
                raise BudgetContractError(
                    f"market_splits.{horizon} has unknown market {market_key!r}; "
                    f"expected {[member.value for member in Market]}"
                ) from None
            share = _as_exact_decimal(
                f"market_splits.{horizon}.{market.value}", share_raw, BudgetContractError
            )
            if share < 0:
                raise BudgetContractError(f"market_splits.{horizon}.{market.value} must be >= 0")
            parsed[market] = share
        if horizon == HORIZON_H4:
            ineligible = [m.value for m in parsed if m not in H4_ELIGIBLE_MARKETS]
            if ineligible:
                raise BudgetContractError(
                    f"4h pool may only be allocated to CRYPTO (已确认 #2), got {ineligible}"
                )
        subtotal = sum(parsed.values(), _ZERO)
        if subtotal > _ONE:
            raise BudgetContractError(
                f"market_splits.{horizon} shares total {subtotal} > 1: 任一级分配不得超过父级"
            )
        # 用 Market 枚举顺序输出，配置写入顺序不影响结果（确定性）。
        result[horizon] = tuple((m, parsed[m]) for m in Market if m in parsed)
    return result


def build_capital_pools(
    policy: BudgetPolicy,
    capital: Decimal | int | str,
) -> CapitalPools:
    """把全资金 ``E`` 拆成 级别 -> 市场 池，未分配保留为空闲预算。

    - 权重合计必须精确等于 1；池内市场占比合计 ``<= 1``；
    - 4h 只允许 CRYPTO，且未配置市场时整池保留为空闲（不自动给 CRYPTO）；
    - 现金池独立记账，不计入策略资本。
    """
    total = _as_exact_decimal("capital", capital, BudgetContractError)
    if total < 0:
        raise BudgetContractError("capital must be >= 0")
    weights = _validate_horizon_weights(policy.horizon_weights)
    splits = _validate_market_splits(policy.market_splits)

    scale_values = [total, *weights.values()]
    for entries in splits.values():
        scale_values.extend(share for _, share in entries)
    with localcontext() as ctx:
        ctx.prec = _precision_for(*scale_values)

        horizons: list[HorizonPool] = []
        for horizon in TRADING_HORIZONS:
            pool_capital = total * weights[horizon]
            allocations = tuple(
                MarketAllocation(market=market, share=share, capital=pool_capital * share)
                for market, share in splits[horizon]
            )
            allocated = sum((item.capital for item in allocations), _ZERO)
            unallocated = pool_capital - allocated
            if unallocated < 0:
                raise BudgetInvariantError(
                    f"{horizon} allocations {allocated} exceed pool capital {pool_capital}"
                )
            horizons.append(
                HorizonPool(
                    horizon=horizon,
                    weight=weights[horizon],
                    capital=pool_capital,
                    allocations=allocations,
                    unallocated=unallocated,
                    eligible_markets=(
                        H4_ELIGIBLE_MARKETS if horizon == HORIZON_H4 else tuple(Market)
                    ),
                )
            )

        cash_reserve = total * weights[CASH_POOL]

    strategy_capital = sum((pool.capital for pool in horizons), _ZERO)
    allocated_total = sum((item.capital for pool in horizons for item in pool.allocations), _ZERO)
    idle_total = sum((pool.unallocated for pool in horizons), _ZERO)
    reconciled = allocated_total + idle_total + cash_reserve
    if reconciled != total:
        raise BudgetInvariantError(
            f"capital pools do not reconcile: allocated {allocated_total} + idle "
            f"{idle_total} + cash {cash_reserve} = {reconciled} != {total}"
        )

    notes: list[str] = [
        "horizon_split_confirmed: weekly 0.50 / daily 0.30 / h4 0.10 / cash 0.10"
        "（已确认参数 #1）；预算 != 保证金 != 杠杆后名义",
        "cash_reserve_separate: 10% 现金保留池与策略未使用预算分账，"
        "不自动挪用补保证金（已确认 #27）",
        "idle_not_reallocated: 池内未分配占比保留为空闲预算，"
        "不平均摊给其他市场、不跨级别调剂（待定 #2）",
        f"h4_eligible_markets: {[m.value for m in H4_ELIGIBLE_MARKETS]}（已确认 #2）",
    ]
    for pool in horizons:
        if pool.allocations and pool.unallocated > 0:
            notes.append(
                f"{pool.horizon}_idle: 池内未分配 {pool.unallocated} "
                f"({pool.horizon} 资本 {pool.capital})"
            )
        if not pool.allocations and pool.capital > 0:
            notes.append(
                f"{pool.horizon}_market_split_unconfigured: 该级别未配置市场占比，"
                f"整池 {pool.capital} 保留为空闲预算（不私自平均分配）"
            )

    return CapitalPools(
        policy_version=policy.policy_version,
        report_currency=policy.report_currency,
        capital_basis=policy.capital_basis,
        total_capital=total,
        horizons=tuple(horizons),
        cash_reserve=cash_reserve,
        cash_weight=weights[CASH_POOL],
        strategy_capital=strategy_capital,
        allocated_total=allocated_total,
        idle_total=idle_total,
        notes=tuple(notes),
    )


# ---------------------------------------------------------------------------
# 风险额度与杠杆（G-R04 降级表）
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RiskLimits:
    """``BudgetPolicy.risk_limits`` 的解析结果（None = 明确未配置）。

    键名命名空间（v1）：``per_plan`` / ``global`` / ``horizon.<级别>`` /
    ``market.<市场>`` / ``contrarian`` / ``contrarian_max_attempts`` /
    ``max_attempts`` / ``retry``。未识别键进入 ``unrecognized_keys`` 如实上报，
    不猜测语义。
    """

    per_plan: Decimal | None
    global_cap: Decimal | None
    horizon_caps: tuple[tuple[str, Decimal], ...]
    market_caps: tuple[tuple[Market, Decimal], ...]
    contrarian_cap: Decimal | None
    contrarian_max_attempts: int | None
    max_attempts: int | None
    retry_cap: Decimal | None
    unrecognized_keys: tuple[str, ...]

    def horizon_cap(self, horizon: str) -> Decimal | None:
        for key, value in self.horizon_caps:
            if key == horizon:
                return value
        return None

    def market_cap(self, market: Market) -> Decimal | None:
        target = Market(market)
        for key, value in self.market_caps:
            if key == target:
                return value
        return None


def parse_risk_limits(policy: BudgetPolicy) -> RiskLimits:
    """解析风险额度；未配置一律保留 None，不用默认值冒充用户决定。"""
    raw: Mapping[str, Any] = policy.risk_limits or {}
    seen: set[str] = set()
    horizon_caps: list[tuple[str, Decimal]] = []
    market_caps: list[tuple[Market, Decimal]] = []
    unrecognized: list[str] = []

    def optional(key: str) -> Decimal | None:
        seen.add(key)
        value = raw.get(key)
        if value is None:
            return None
        parsed = _as_exact_decimal(f"risk_limits.{key}", value, BudgetContractError)
        if parsed < 0:
            raise BudgetContractError(f"risk_limits.{key} must be >= 0")
        return parsed

    per_plan = optional(RISK_LIMIT_PER_PLAN)
    global_cap = optional(RISK_LIMIT_GLOBAL)
    contrarian_cap = optional(RISK_LIMIT_CONTRARIAN)
    retry_cap = optional(RISK_LIMIT_RETRY)

    def optional_int(key: str) -> int | None:
        seen.add(key)
        value = raw.get(key)
        if value is None:
            return None
        parsed = _as_exact_decimal(f"risk_limits.{key}", value, BudgetContractError)
        if parsed < 0 or parsed != parsed.to_integral_value():
            raise BudgetContractError(f"risk_limits.{key} must be a non-negative integer")
        return int(parsed)

    contrarian_max_attempts = optional_int(RISK_LIMIT_CONTRARIAN_ATTEMPTS)
    max_attempts = optional_int(RISK_LIMIT_MAX_ATTEMPTS)

    for key in raw:
        if key in _INTEGER_LIMIT_KEYS:
            continue
        if key.startswith(_HORIZON_LIMIT_PREFIX):
            horizon = key[len(_HORIZON_LIMIT_PREFIX) :]
            if horizon not in TRADING_HORIZONS:
                raise BudgetContractError(
                    f"risk_limits.{key}: unknown horizon {horizon!r}; "
                    f"expected {list(TRADING_HORIZONS)}"
                )
            value = optional(key)
            if value is not None:
                horizon_caps.append((horizon, value))
        elif key.startswith(_MARKET_LIMIT_PREFIX):
            market_key = key[len(_MARKET_LIMIT_PREFIX) :]
            try:
                market = Market(market_key)
            except ValueError:
                raise BudgetContractError(
                    f"risk_limits.{key}: unknown market {market_key!r}; "
                    f"expected {[member.value for member in Market]}"
                ) from None
            value = optional(key)
            if value is not None:
                market_caps.append((market, value))
        elif key not in seen:
            unrecognized.append(key)

    return RiskLimits(
        per_plan=per_plan,
        global_cap=global_cap,
        horizon_caps=tuple(horizon_caps),
        market_caps=tuple(market_caps),
        contrarian_cap=contrarian_cap,
        contrarian_max_attempts=contrarian_max_attempts,
        max_attempts=max_attempts,
        retry_cap=retry_cap,
        unrecognized_keys=tuple(sorted(unrecognized)),
    )


@dataclass(frozen=True, slots=True)
class LeverageTerms:
    """候选杠杆及其确认状态；语义未确认时不得用于数量建议（待定 #3）。"""

    value: Decimal | None
    confirmed: bool
    source: str
    blocked_reason: str | None = None

    @property
    def usable(self) -> bool:
        return self.blocked_reason is None and self.value is not None


def resolve_leverage(
    policy: BudgetPolicy,
    horizon: str,
    *,
    leverage_capable: bool,
) -> LeverageTerms:
    """解析某级别的候选杠杆。

    - 非杠杆产品（现货研究）永远按已确认的 **1X** 处理，不读取 3X/4X/5X 讨论值；
    - 杠杆产品只接受 ``leverage_policy[horizon]`` 或 ``leverage_policy["default"]``；
      未配置 -> ``LEVERAGE_UNCONFIGURED``；``> 1`` 且语义未确认 -> ``LEVERAGE_UNCONFIRMED``。
    """
    if horizon not in TRADING_HORIZONS:
        raise BudgetContractError(f"unknown horizon {horizon!r}")
    if not leverage_capable:
        # 待定 #3 备注：研究现货默认 1X；以外杠杆需先确认工具能力。
        return LeverageTerms(
            value=_ONE,
            confirmed=True,
            source="spot_research_default_1x",
        )

    policy_map: Mapping[str, Any] = policy.leverage_policy or {}
    for key in (horizon, "default"):
        if key not in policy_map:
            continue
        raw = policy_map[key]
        if raw is None:
            return LeverageTerms(
                value=None,
                confirmed=False,
                source=f"leverage_policy.{key}",
                blocked_reason=LEVERAGE_UNCONFIGURED,
            )
        value = _as_exact_decimal(f"leverage_policy.{key}", raw, BudgetContractError)
        if value <= 0:
            raise BudgetContractError(f"leverage_policy.{key} must be > 0")
        if value <= _ONE:
            return LeverageTerms(
                value=value,
                confirmed=True,
                source=f"leverage_policy.{key}",
            )
        return LeverageTerms(
            value=value,
            confirmed=False,
            source=f"leverage_policy.{key}",
            blocked_reason=LEVERAGE_UNCONFIRMED,
        )

    return LeverageTerms(
        value=None,
        confirmed=False,
        source="leverage_policy",
        blocked_reason=LEVERAGE_UNCONFIGURED,
    )


# ---------------------------------------------------------------------------
# 预算簿：剩余额度、预留/释放、并发竞争（G-R03）
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RiskBudgetResolution:
    """R = min(单计划, 级别剩余, 市场剩余, 全局剩余) 的分解与缺失原因。"""

    per_plan_cap: Decimal | None
    horizon_remaining: Decimal | None
    market_remaining: Decimal | None
    global_remaining: Decimal | None
    contrarian_cap: Decimal | None
    episode_remaining: Decimal | None
    effective: Decimal | None
    blocked_reasons: tuple[str, ...]
    notes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RiskReservation:
    """一笔已预留的风险/保证金额度（plan_id 幂等键）。"""

    plan_id: str
    episode_id: str
    horizon: str
    market: Market
    risk_amount: Decimal
    margin_amount: Decimal


@dataclass(frozen=True, slots=True)
class ReservationResult:
    granted: bool
    reservation: RiskReservation | None
    blocked_reasons: tuple[str, ...]
    reused: bool = False


@dataclass(frozen=True, slots=True)
class CompetingPlan:
    """预算竞争请求：风险额 + 保证金需求，priority 越大越先分配。"""

    plan_id: str
    episode_id: str
    horizon: str
    market: Market
    risk_amount: Decimal
    margin_amount: Decimal = _ZERO
    priority: int = 0


@dataclass(frozen=True, slots=True)
class CompetitionGrant:
    plan_id: str
    granted: bool
    risk_amount: Decimal
    margin_amount: Decimal
    blocked_reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CompetitionResult:
    grants: tuple[CompetitionGrant, ...]
    granted_risk: Decimal
    granted_margin: Decimal
    global_risk_remaining: Decimal | None
    margin_remaining: tuple[tuple[str, str, Decimal], ...]
    conservation_ok: bool


class BudgetBook:
    """策略预算簿：跟踪风险/保证金占用，提供确定性并发竞争分配。

    约束语义：
    - 风险额度分四个 scope（全局 / 级别 / 市场 / episode 重试）分别累计；
    - 保证金只用**该池市场资本**，不挪用现金保留池、不挪用池内空闲预算，
      也不跨市场调剂（待定 #2 未定期间一律不调剂）；
    - ``plan_id`` 幂等：重复预留返回同一笔，不重复扣减（刷新/重放不归零）；
    - ``allocate`` 按 ``(-priority, plan_id)`` 稳定排序后再分配，结果与输入顺序无关，
      且 ``已分配 + 剩余 == 额度``（总量守恒）。
    """

    def __init__(
        self,
        pools: CapitalPools,
        limits: RiskLimits,
        *,
        policy_version: str | None = None,
        strict_aggregate_caps: bool = False,
    ) -> None:
        self._pools = pools
        self._limits = limits
        self._policy_version = policy_version or pools.policy_version
        # 严格模式用于「必须全程受聚合额度约束」的场景（如未来接真实账户）；
        # 默认非严格：聚合上限未配置时如实报 None，不禁用已确认的单计划额度。
        self._strict_aggregate_caps = strict_aggregate_caps
        self._risk_consumed_global = _ZERO
        self._risk_consumed_horizon: dict[str, Decimal] = {
            horizon: _ZERO for horizon in TRADING_HORIZONS
        }
        self._risk_consumed_market: dict[Market, Decimal] = {market: _ZERO for market in Market}
        self._episode_risk: dict[str, Decimal] = {}
        self._margin_consumed_pool: dict[tuple[str, Market], Decimal] = {}
        self._reservations: dict[str, RiskReservation] = {}

    # -- 只读视图 ---------------------------------------------------------

    @property
    def pools(self) -> CapitalPools:
        return self._pools

    @property
    def limits(self) -> RiskLimits:
        return self._limits

    @property
    def policy_version(self) -> str:
        return self._policy_version

    def global_risk_remaining(self) -> Decimal | None:
        cap = self._limits.global_cap
        if cap is None:
            return None
        return max(cap - self._risk_consumed_global, _ZERO)

    def horizon_risk_remaining(self, horizon: str) -> Decimal | None:
        cap = self._limits.horizon_cap(horizon)
        if cap is None:
            return None
        return max(cap - self._risk_consumed_horizon[horizon], _ZERO)

    def market_risk_remaining(self, market: Market) -> Decimal | None:
        cap = self._limits.market_cap(market)
        if cap is None:
            return None
        return max(cap - self._risk_consumed_market[Market(market)], _ZERO)

    def episode_risk_remaining(self, episode_id: str) -> Decimal | None:
        cap = self._limits.retry_cap
        if cap is None:
            return None
        return max(cap - self._episode_risk.get(episode_id, _ZERO), _ZERO)

    def margin_available(self, horizon: str, market: Market) -> Decimal:
        """该级别/市场池的剩余保证金能力（不含现金、不含空闲、不跨市场调剂）。"""
        pool_capital = self._pools.market_capital(horizon, Market(market))
        consumed = self._margin_consumed_pool.get((horizon, Market(market)), _ZERO)
        return max(pool_capital - consumed, _ZERO)

    def margin_consumed(self, horizon: str, market: Market) -> Decimal:
        return self._margin_consumed_pool.get((horizon, Market(market)), _ZERO)

    def total_margin_consumed(self) -> Decimal:
        return sum(self._margin_consumed_pool.values(), _ZERO)

    def global_margin_remaining(self) -> Decimal:
        """全局剩余：只统计已分配的策略资本，不含现金保留池与池内空闲预算。"""
        return max(self._pools.allocated_total - self.total_margin_consumed(), _ZERO)

    def episode_consumed(self, episode_id: str) -> Decimal:
        return self._episode_risk.get(episode_id, _ZERO)

    def reservation(self, plan_id: str) -> RiskReservation | None:
        return self._reservations.get(plan_id)

    # -- R 的分解 ---------------------------------------------------------

    def resolve_risk_budget(
        self,
        *,
        horizon: str,
        market: Market,
        is_contrarian: bool = False,
        episode_id: str = "",
        attempts: int = 0,
    ) -> RiskBudgetResolution:
        """R = min(单计划风险额度, 本级别剩余, 本市场剩余, 全局剩余)。

        阻断语义（G-R04，只针对用户未拍板的参数）：
        - 顺势：``risk_limits["per_plan"]`` 未配置 → 不给 R；
        - 逆势：``risk_limits["contrarian"]`` 未配置 → 不给 R，**不套用顺势额度**；
        - 重试尝试上限（顺势）：一旦该 episode 已有累计风险或 attempts>0，
          ``max_attempts``/``retry`` 未配置 → 不给 R（避免无限重试悄悄占用新额度）；
        - 逆势：尝试次数由独立的 ``contrarian_max_attempts`` 约束（算法合同 §15
          「逆势计划有单独风险上限和尝试上限」），不要求另配 ``retry`` 才生效；
          若用户确实配了 ``retry``，它仍作为 min() 项进一步收紧。

        聚合上限（``horizon.*`` / ``market.*`` / ``global``）是可选的安全层：
        未配置时如实报 ``None`` + note，表示「本级别不设聚合上限」，
        不让缺省的聚合配置变成阻塞用户已确认参数的原因。
        """
        if horizon not in TRADING_HORIZONS:
            raise BudgetContractError(f"unknown horizon {horizon!r}")
        if attempts < 0:
            raise SizingInputError("attempts must be >= 0")
        target_market = Market(market)
        reasons: list[str] = []
        notes: list[str] = []

        per_plan_cap = self._limits.per_plan
        contrarian_cap = self._limits.contrarian_cap
        if is_contrarian:
            cap = contrarian_cap
            if cap is None:
                reasons.append(CONTRARIAN_LIMIT_UNCONFIGURED)
                notes.append(
                    "contrarian_limit_unconfigured: 逆势计划有独立风险上限，"
                    "额度未配置时只显示条件，不套用顺势额度"
                )
            max_attempts = self._limits.contrarian_max_attempts
            if max_attempts is None:
                reasons.append(CONTRARIAN_ATTEMPT_LIMIT_UNCONFIGURED)
                notes.append(
                    "contrarian_attempt_limit_unconfigured: 逆势尝试上限未配置，"
                    "不给出数量、不无限重试"
                )
            elif attempts >= max_attempts:
                reasons.append(ATTEMPT_LIMIT_REACHED)
                notes.append(
                    f"contrarian_attempts={attempts} >= limit {max_attempts}: "
                    "该 episode 已用尽逆势尝试额度"
                )
        else:
            cap = per_plan_cap
            if cap is None:
                reasons.append(PER_PLAN_RISK_UNCONFIGURED)
            max_attempts = self._limits.max_attempts
            if max_attempts is not None:
                if attempts >= max_attempts:
                    reasons.append(ATTEMPT_LIMIT_REACHED)
                    notes.append(
                        f"attempts={attempts} >= limit {max_attempts}: 该 episode 已用尽尝试额度"
                    )
            elif attempts > 0:
                reasons.append(ATTEMPT_LIMIT_UNCONFIGURED)
                notes.append(
                    "attempt_limit_unconfigured: 重复尝试累计风险缺少上限，"
                    "不为第 "
                    f"{attempts + 1} 次尝试给出新数量额度"
                )

        horizon_remaining = self.horizon_risk_remaining(horizon)
        if horizon_remaining is None:
            notes.append(f"{horizon} 级聚合风险上限未配置：只受单计划/市场/全局额度约束")
            if self._strict_aggregate_caps:
                reasons.append(HORIZON_RISK_LIMIT_UNCONFIGURED)
        market_remaining = self.market_risk_remaining(target_market)
        if market_remaining is None:
            notes.append(
                f"{target_market.value} 市场聚合风险上限未配置：只受单计划/级别/全局额度约束"
            )
            if self._strict_aggregate_caps:
                reasons.append(MARKET_RISK_LIMIT_UNCONFIGURED)
        global_remaining = self.global_risk_remaining()
        if global_remaining is None:
            notes.append("全局聚合风险上限未配置：只受单计划/级别/市场额度约束")
            if self._strict_aggregate_caps:
                reasons.append(GLOBAL_RISK_LIMIT_UNCONFIGURED)

        # episode 累计风险额度（``retry``）是一层**可选**的累计风险上限：
        # - 顺势计划：一旦 attempts>0 或该 episode 已有累计风险，缺少该额度就
        #   无法阻止「重试无限累计」，故不给 R；
        # - 逆势计划：其尝试次数已由独立的 ``contrarian_max_attempts`` 约束，
        #   不能因为另配一个 ``retry`` 才让逆势额度可用（否则单一参数不可独立生效）。
        #   若用户确实配置了 ``retry``，它仍作为 min() 项参与收紧。
        episode_remaining: Decimal | None = None
        if attempts > 0 or self._episode_risk.get(episode_id, _ZERO) > 0:
            episode_remaining = self.episode_risk_remaining(episode_id)
            if episode_remaining is None and not is_contrarian:
                reasons.append(RETRY_LIMIT_UNCONFIGURED)
                notes.append(
                    "retry_limit_unconfigured: 同 episode 累计风险上限未配置，"
                    "不因刷新/换名继续占用新额度"
                )

        effective: Decimal | None = None
        if not reasons and cap is not None:
            terms = [cap]
            for term in (horizon_remaining, market_remaining, global_remaining):
                if term is not None:
                    terms.append(term)
            if episode_remaining is not None:
                terms.append(episode_remaining)
            effective = min(terms)

        return RiskBudgetResolution(
            per_plan_cap=per_plan_cap,
            horizon_remaining=horizon_remaining,
            market_remaining=market_remaining,
            global_remaining=global_remaining,
            contrarian_cap=contrarian_cap if is_contrarian else None,
            episode_remaining=episode_remaining,
            effective=effective,
            blocked_reasons=tuple(dict.fromkeys(reasons)),
            notes=tuple(notes),
        )

    # -- 预留 / 释放 ------------------------------------------------------

    def reserve(
        self,
        *,
        plan_id: str,
        episode_id: str,
        horizon: str,
        market: Market,
        risk_amount: Decimal | int | str,
        margin_amount: Decimal | int | str = _ZERO,
    ) -> ReservationResult:
        """预留风险与保证金额度；同 plan_id 幂等（不重复扣减）。"""
        existing = self._reservations.get(plan_id)
        if existing is not None:
            return ReservationResult(
                granted=True, reservation=existing, blocked_reasons=(), reused=True
            )
        risk = _as_exact_decimal("risk_amount", risk_amount)
        margin = _as_exact_decimal("margin_amount", margin_amount)
        if risk < 0 or margin < 0:
            raise SizingInputError("risk_amount/margin_amount must be >= 0")
        if horizon not in TRADING_HORIZONS:
            raise BudgetContractError(f"unknown horizon {horizon!r}")
        target_market = Market(market)

        reasons: list[str] = []
        global_remaining = self.global_risk_remaining()
        if global_remaining is not None and risk > global_remaining:
            reasons.append(GLOBAL_RISK_LIMIT_EXHAUSTED)
        horizon_remaining = self.horizon_risk_remaining(horizon)
        if horizon_remaining is not None and risk > horizon_remaining:
            reasons.append(HORIZON_RISK_LIMIT_EXHAUSTED)
        market_remaining = self.market_risk_remaining(target_market)
        if market_remaining is not None and risk > market_remaining:
            reasons.append(MARKET_RISK_LIMIT_EXHAUSTED)
        if margin > self.margin_available(horizon, target_market):
            reasons.append(MARGIN_BUDGET_EXHAUSTED)
        if margin > self.global_margin_remaining():
            reasons.append(BUDGET_SCOPE_EXHAUSTED)
        if reasons:
            return ReservationResult(
                granted=False, reservation=None, blocked_reasons=tuple(dict.fromkeys(reasons))
            )

        reservation = RiskReservation(
            plan_id=plan_id,
            episode_id=episode_id,
            horizon=horizon,
            market=target_market,
            risk_amount=risk,
            margin_amount=margin,
        )
        self._reservations[plan_id] = reservation
        self._risk_consumed_global += risk
        self._risk_consumed_horizon[horizon] += risk
        self._risk_consumed_market[target_market] += risk
        self._episode_risk[episode_id] = self._episode_risk.get(episode_id, _ZERO) + risk
        key = (horizon, target_market)
        self._margin_consumed_pool[key] = self._margin_consumed_pool.get(key, _ZERO) + margin
        return ReservationResult(granted=True, reservation=reservation, blocked_reasons=())

    def release(self, plan_id: str) -> bool:
        """释放一笔预留（撤下数量建议时调用，不删除计划本身）。"""
        reservation = self._reservations.pop(plan_id, None)
        if reservation is None:
            return False
        self._risk_consumed_global -= reservation.risk_amount
        self._risk_consumed_horizon[reservation.horizon] -= reservation.risk_amount
        self._risk_consumed_market[reservation.market] -= reservation.risk_amount
        episode_used = self._episode_risk.get(reservation.episode_id, _ZERO)
        remaining_episode = episode_used - reservation.risk_amount
        if remaining_episode > 0:
            self._episode_risk[reservation.episode_id] = remaining_episode
        else:
            self._episode_risk.pop(reservation.episode_id, None)
        key = (reservation.horizon, reservation.market)
        pool_used = self._margin_consumed_pool.get(key, _ZERO) - reservation.margin_amount
        if pool_used > 0:
            self._margin_consumed_pool[key] = pool_used
        else:
            self._margin_consumed_pool.pop(key, None)
        return True

    # -- 并发竞争 ---------------------------------------------------------

    def allocate(self, plans: Sequence[CompetingPlan]) -> CompetitionResult:
        """确定性预算竞争：先按 (-priority, plan_id) 稳定排序再逐笔预留。

        输入顺序不影响结果；``granted + remaining == 额度`` 由逐笔预留保证，
        返回 ``conservation_ok`` 供调用方断言。
        """
        ordered = sorted(plans, key=lambda item: (-item.priority, item.plan_id))
        grants: list[CompetitionGrant] = []
        granted_risk = _ZERO
        granted_margin = _ZERO
        for plan in ordered:
            result = self.reserve(
                plan_id=plan.plan_id,
                episode_id=plan.episode_id,
                horizon=plan.horizon,
                market=plan.market,
                risk_amount=plan.risk_amount,
                margin_amount=plan.margin_amount,
            )
            if result.granted and result.reservation is not None:
                if result.reused:
                    grants.append(
                        CompetitionGrant(
                            plan_id=plan.plan_id,
                            granted=True,
                            risk_amount=_ZERO,
                            margin_amount=_ZERO,
                            blocked_reasons=("ALREADY_RESERVED",),
                        )
                    )
                    continue
                granted_risk += result.reservation.risk_amount
                granted_margin += result.reservation.margin_amount
                grants.append(
                    CompetitionGrant(
                        plan_id=plan.plan_id,
                        granted=True,
                        risk_amount=result.reservation.risk_amount,
                        margin_amount=result.reservation.margin_amount,
                        blocked_reasons=(),
                    )
                )
            else:
                grants.append(
                    CompetitionGrant(
                        plan_id=plan.plan_id,
                        granted=False,
                        risk_amount=_ZERO,
                        margin_amount=_ZERO,
                        blocked_reasons=result.blocked_reasons,
                    )
                )

        margin_remaining: list[tuple[str, str, Decimal]] = []
        conservation_ok = True
        for horizon in TRADING_HORIZONS:
            for market in Market:
                pool_capital = self._pools.market_capital(horizon, market)
                consumed = self._margin_consumed_pool.get((horizon, market), _ZERO)
                remaining = max(pool_capital - consumed, _ZERO)
                margin_remaining.append((horizon, market.value, remaining))
                if pool_capital and remaining + consumed != pool_capital:
                    conservation_ok = False

        global_remaining = self.global_risk_remaining()
        if self._limits.global_cap is not None and global_remaining is not None:
            consumed_risk = sum((item.risk_amount for item in self._reservations.values()), _ZERO)
            if consumed_risk + global_remaining != self._limits.global_cap:
                conservation_ok = False

        return CompetitionResult(
            grants=tuple(grants),
            granted_risk=granted_risk,
            granted_margin=granted_margin,
            global_risk_remaining=global_remaining,
            margin_remaining=tuple(margin_remaining),
            conservation_ok=conservation_ok,
        )


# ---------------------------------------------------------------------------
# 权益与回撤语义（G-R04：无权益不伪造实时回撤）
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EquityContext:
    """权益口径与回撤展示语义。

    - ``available=False`` 时 ``current_drawdown``/``tolerance_breached`` 均为 None：
      没有真实权益输入就只展示计划配置/情景风险，不伪造实时回撤；
    - ``tolerance`` 是用户 40% 容忍边界（已确认 #5），不是收益标准、不是可保证上限；
    - ``actions`` 恒为空：回撤动作方案待定 #5，禁止自动清仓/追保/自动止损。
    """

    capital_basis: str
    available: bool
    equity: Decimal | None
    peak_equity: Decimal | None
    current_drawdown: Decimal | None
    tolerance: Decimal
    tolerance_breached: bool | None
    actions: tuple[str, ...]
    notes: tuple[str, ...]


def evaluate_equity_context(
    *,
    capital_basis: str,
    equity: Decimal | int | str | None = None,
    peak_equity: Decimal | int | str | None = None,
    tolerance: Decimal | int | str = MAX_DRAWDOWN_TOLERANCE,
) -> EquityContext:
    """按权益输入决定能否展示实时回撤；缺输入时明确不可用。"""
    tolerance_value = _as_exact_decimal("tolerance", tolerance)
    if tolerance_value <= 0 or tolerance_value >= 1:
        raise SizingInputError("tolerance must be within (0, 1)")
    notes: list[str] = [
        "drawdown_tolerance_boundary_only: 40% 是用户容忍边界（已确认 #5），"
        "不是收益验证标准或可保证上限",
        "no_automatic_drawdown_actions: 回撤前/触及后措施待定 #5，"
        "本模块不生成清仓、追加保证金或自动止损指令",
    ]
    if equity is None:
        notes.append("EQUITY_UNKNOWN: 无真实权益输入，只输出计划配置/情景风险，不伪造实时回撤")
        return EquityContext(
            capital_basis=capital_basis,
            available=False,
            equity=None,
            peak_equity=None,
            current_drawdown=None,
            tolerance=tolerance_value,
            tolerance_breached=None,
            actions=(),
            notes=tuple(notes),
        )
    equity_value = _as_exact_decimal("equity", equity)
    if equity_value < 0:
        raise SizingInputError("equity must be >= 0")
    if capital_basis != "account_equity":
        notes.append(f"capital_basis={capital_basis}: 资本口径不是实时账户权益，不计算实时回撤")
        return EquityContext(
            capital_basis=capital_basis,
            available=False,
            equity=equity_value,
            peak_equity=None,
            current_drawdown=None,
            tolerance=tolerance_value,
            tolerance_breached=None,
            actions=(),
            notes=tuple(notes),
        )
    if peak_equity is None:
        notes.append("PEAK_EQUITY_UNKNOWN: 缺少权益峰值，无法计算回撤")
        return EquityContext(
            capital_basis=capital_basis,
            available=False,
            equity=equity_value,
            peak_equity=None,
            current_drawdown=None,
            tolerance=tolerance_value,
            tolerance_breached=None,
            actions=(),
            notes=tuple(notes),
        )
    peak_value = _as_exact_decimal("peak_equity", peak_equity)
    if peak_value <= 0:
        notes.append("PEAK_EQUITY_INVALID: 权益峰值必须 > 0，拒绝用 0 当分母")
        return EquityContext(
            capital_basis=capital_basis,
            available=False,
            equity=equity_value,
            peak_equity=None,
            current_drawdown=None,
            tolerance=tolerance_value,
            tolerance_breached=None,
            actions=(),
            notes=tuple(notes),
        )
    with localcontext() as ctx:
        ctx.prec = _precision_for(equity_value, peak_value)
        raw = (peak_value - equity_value) / peak_value
        drawdown = max(raw, _ZERO)
    return EquityContext(
        capital_basis=capital_basis,
        available=True,
        equity=equity_value,
        peak_equity=peak_value,
        current_drawdown=drawdown,
        tolerance=tolerance_value,
        tolerance_breached=drawdown >= tolerance_value,
        actions=(),
        notes=tuple(notes),
    )


# ---------------------------------------------------------------------------
# 同标的跨级别 gross / net 与共同情景（G-R03）
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PositionExposure:
    """一条计划敞口事实（plan 级，不是成交）。

    ``correlation_group`` 用于相关币种的一组情景聚合；缺省按 instrument 自身聚合。
    """

    plan_id: str
    episode_id: str
    instrument_id: str
    market: Market
    horizon: str
    direction: Direction
    quantity: Decimal
    entry_price: Decimal
    multiplier: Decimal | None
    fx_rate: Decimal | None
    correlation_group: str | None = None

    def __post_init__(self) -> None:
        quantity = _as_exact_decimal("quantity", self.quantity)
        if quantity <= 0:
            raise SizingInputError("quantity must be > 0 for an exposure row")
        object.__setattr__(self, "quantity", quantity)
        entry = _as_exact_decimal("entry_price", self.entry_price)
        if entry <= 0:
            raise SizingInputError("entry_price must be > 0")
        object.__setattr__(self, "entry_price", entry)
        for name in ("multiplier", "fx_rate"):
            raw = getattr(self, name)
            if raw is None:
                continue
            value = _as_exact_decimal(name, raw)
            if value <= 0:
                raise SizingInputError(f"{name} must be > 0")
            object.__setattr__(self, name, value)
        if not isinstance(self.direction, Direction):
            object.__setattr__(self, "direction", Direction(self.direction))
        if not isinstance(self.market, Market):
            object.__setattr__(self, "market", Market(self.market))

    @property
    def signed_notional(self) -> Decimal:
        """多头为正、空头为负（报告币种）；乘数/汇率未知时抛错。"""
        if self.multiplier is None or self.fx_rate is None:
            raise SizingInputError(
                f"exposure {self.plan_id} has unknown multiplier/fx_rate; cannot aggregate notional"
            )
        with localcontext() as ctx:
            ctx.prec = _precision_for(
                self.quantity, self.entry_price, self.multiplier, self.fx_rate
            )
            notional = self.quantity * self.entry_price * self.multiplier * self.fx_rate
        return notional if self.direction == Direction.LONG else -notional


@dataclass(frozen=True, slots=True)
class ScenarioLoss:
    """共同情景损失：同一冲击下按方向逐一计损，不做名义抵消。

    符号约定：**正数 = 亏损，负数 = 盈利**（报告币种）。

    - ``down_move`` / ``up_move``：情景冲击幅度（正数），如 0.10 = 10%；
    - ``down_loss``：整体价格下跌 ``down_move`` 时的净损失（多空共存时可以很小，
      这正是「净额对冲后好看」的假象来源）；
    - ``up_loss``：整体价格上涨 ``up_move`` 时的净损失；
    - ``gross_loss``：所有仓位**同时不利**（对冲失效 / 相关品种同向跳空）的压力
      损失，按 gross 名义额计量，是共同下行情景真正要覆盖的量；
    - ``net_loss_if_perfect_offset``：**假设对冲完美成立**时净敞口的最坏损失
      ``max(down_loss, up_loss)``，仍为正数即为净额风险——净额不为零时
      它不会是 0，只有 delta 完全中性时才为 0；
    - ``offset_benefit``：``gross_loss - net_loss_if_perfect_offset``，
      只表示「对冲成立能省多少」，**不代表风险归零**。
    """

    down_move: Decimal
    up_move: Decimal
    down_loss: Decimal
    up_loss: Decimal
    gross_loss: Decimal
    net_loss_if_perfect_offset: Decimal
    offset_benefit: Decimal


def _scenario_loss(
    signed_notional: Decimal,
    gross_notional: Decimal,
    down_move: Decimal,
    up_move: Decimal,
) -> ScenarioLoss:
    """按方向计算情景损失（正数 = 亏损，负数 = 盈利）。

    ``signed_notional`` 多头为正、空头为负。价格下跌 ``down_move`` 时净损失
    ``= signed_notional * down_move``（多头亏、空头赚）；上涨时取反。
    ``gross_loss`` 取两个方向中**更不利**的那个压力口径，即按 gross 名义额
    计算的最坏单边损失——对冲失效时实际可亏就是这个量级。
    """
    down_loss = signed_notional * down_move
    up_loss = -signed_notional * up_move
    gross_loss = gross_notional * max(down_move, up_move)
    net_loss_if_perfect_offset = max(down_loss, up_loss)
    return ScenarioLoss(
        down_move=down_move,
        up_move=up_move,
        down_loss=down_loss,
        up_loss=up_loss,
        gross_loss=gross_loss,
        net_loss_if_perfect_offset=net_loss_if_perfect_offset,
        offset_benefit=gross_loss - net_loss_if_perfect_offset,
    )


@dataclass(frozen=True, slots=True)
class ExposureSummary:
    """分组（instrument 或相关性组）的 gross/net/情景汇总。"""

    group_key: str
    instrument_ids: tuple[str, ...]
    plan_ids: tuple[str, ...]
    long_notional: Decimal
    short_notional: Decimal
    gross_notional: Decimal
    net_notional: Decimal
    by_horizon: tuple[tuple[str, Decimal, Decimal], ...]
    scenario: ScenarioLoss
    notes: tuple[str, ...]

    @property
    def hedge_offset_ratio(self) -> Decimal:
        if self.gross_notional <= 0:
            return _ZERO
        with localcontext() as ctx:
            ctx.prec = _precision_for(self.net_notional, self.gross_notional)
            return self.net_notional / self.gross_notional


def summarize_cross_horizon(
    positions: Sequence[PositionExposure],
    *,
    down_move: Decimal | int | str = Decimal("0.10"),
    up_move: Decimal | int | str | None = None,
    group_by: str = "instrument",
) -> tuple[ExposureSummary, ...]:
    """同标的跨级别同时报告 gross/net 与共同下行情景。

    ``group_by="instrument"`` 按 instrument 聚合；``"correlation"`` 按
    ``correlation_group`` 聚合（相关币种在同一冲击下一起受损）。共同情景损失按
    **gross** 计量——名义对冲只降低 net，不把风险归零（算法合同 §15）。
    ``up_move`` 缺省等于 ``down_move``（对称冲击）。
    """
    if group_by not in ("instrument", "correlation"):
        raise SizingInputError("group_by must be 'instrument' or 'correlation'")
    down = _as_exact_decimal("down_move", down_move)
    if down < 0:
        raise SizingInputError("down_move must be >= 0")
    if up_move is None:
        up = down
    else:
        up = _as_exact_decimal("up_move", up_move)
        if up < 0:
            raise SizingInputError("up_move must be >= 0")

    buckets: dict[str, list[PositionExposure]] = {}
    for position in positions:
        if group_by == "correlation":
            key = position.correlation_group or f"instrument:{position.instrument_id}"
        else:
            key = position.instrument_id
        buckets.setdefault(key, []).append(position)

    summaries: list[ExposureSummary] = []
    for key in sorted(buckets):
        rows = buckets[key]
        long_total = _ZERO
        short_total = _ZERO
        signed_total = _ZERO
        per_horizon: dict[str, list[Decimal]] = {}
        for row in rows:
            notional = abs(row.signed_notional)
            if row.direction == Direction.LONG:
                long_total += notional
            else:
                short_total += notional
            signed_total += row.signed_notional
            entry = per_horizon.setdefault(row.horizon, [_ZERO, _ZERO])
            entry[0] += notional
            entry[1] += row.signed_notional
        gross = long_total + short_total
        net = abs(signed_total)
        with localcontext() as ctx:
            ctx.prec = _precision_for(gross, down, up)
            scenario = _scenario_loss(signed_total, gross, down, up)
        by_horizon = tuple(
            (horizon, per_horizon[horizon][0], per_horizon[horizon][1])
            for horizon in TRADING_HORIZONS
            if horizon in per_horizon
        ) + tuple(
            (horizon, value[0], value[1])
            for horizon, value in sorted(per_horizon.items())
            if horizon not in TRADING_HORIZONS
        )
        notes = [
            "gross_net_reported_together: 同标的跨级别同时报告 gross/net，名义抵消不等于风险归零",
            "scenario_loss_uses_gross: 共同情景损失按 gross 计量；net 仅为「若同时对冲成立」的对照",
        ]
        if group_by == "correlation":
            notes.append(
                "correlation_group_scope: 相关品种不保证同向同步，"
                "分组只是情景聚合口径，不是风险抵消许可"
            )
        summaries.append(
            ExposureSummary(
                group_key=key,
                instrument_ids=tuple(sorted({row.instrument_id for row in rows})),
                plan_ids=tuple(sorted(row.plan_id for row in rows)),
                long_notional=long_total,
                short_notional=short_total,
                gross_notional=gross,
                net_notional=net,
                by_horizon=by_horizon,
                scenario=scenario,
                notes=tuple(notes),
            )
        )
    return tuple(summaries)


# ---------------------------------------------------------------------------
# 计划级编排：分池 -> R -> 杠杆 -> 数量 -> 权益语义
# ---------------------------------------------------------------------------

_RISK_SCOPE_REASONS: Final[frozenset[str]] = frozenset(
    {
        PER_PLAN_RISK_UNCONFIGURED,
        HORIZON_RISK_LIMIT_UNCONFIGURED,
        MARKET_RISK_LIMIT_UNCONFIGURED,
        GLOBAL_RISK_LIMIT_UNCONFIGURED,
        CONTRARIAN_LIMIT_UNCONFIGURED,
    }
)


@dataclass(frozen=True, slots=True)
class PlanSizingRequest:
    """计划级求解输入（对齐 contract-v1 Plan 与 Opportunity 的可消费字段）。"""

    plan_id: str
    opportunity_id: str
    episode_id: str
    instrument_id: str
    market: Market
    horizon: str
    direction: Direction
    entry_price: Decimal
    stop_price: Decimal
    lot_size: Decimal
    multiplier: Decimal | None = None
    fx_rate: Decimal | None = None
    min_notional: Decimal = _ZERO
    is_contrarian: bool = False
    attempts: int = 0
    leverage_capable: bool = False
    liquidity_max_quantity: Decimal | None = None
    exposure_max_notional: Decimal | None = None
    costs: CostModel = CostModel()
    gap_stress_multiplier: Decimal = _ONE
    research_only: bool = True


@dataclass(frozen=True, slots=True)
class PlanSizingOutcome:
    """计划数量结论：缺参数时 ``quantity is None`` 且原因明确；研究信息仍输出。"""

    plan_id: str
    opportunity_id: str
    episode_id: str
    instrument_id: str
    market: Market
    horizon: str
    direction: Direction
    quantity: Decimal | None
    executable_quantity_available: bool
    sizing: SizingResult
    risk_terms: RiskBudgetResolution
    leverage: LeverageTerms
    margin_available: Decimal | None
    equity: EquityContext
    blocked_reasons: tuple[str, ...]
    notes: tuple[str, ...]
    policy_version: str
    budget_version: str = BUDGET_VERSION

    @property
    def price_structure(self) -> PriceStructure:
        return self.sizing.price_structure


def size_plan(
    policy: BudgetPolicy,
    capital: Decimal | int | str,
    request: PlanSizingRequest,
    *,
    book: BudgetBook | None = None,
    equity: Decimal | int | str | None = None,
    peak_equity: Decimal | int | str | None = None,
) -> PlanSizingOutcome:
    """计划级数量结论：分池 -> R 分解 -> 杠杆 -> 数量 -> 权益语义。

    ``book`` 传入时复用其已占用额度（并发/刷新场景），否则按 policy+capital 新建。
    缺任一风险额度时返回 ``quantity=None``，但价格结构与条件展示信息继续可用。
    """
    if request.horizon not in TRADING_HORIZONS:
        raise BudgetContractError(f"unknown horizon {request.horizon!r}")
    active_book = book or BudgetBook(
        build_capital_pools(policy, capital), parse_risk_limits(policy)
    )
    resolution = active_book.resolve_risk_budget(
        horizon=request.horizon,
        market=request.market,
        is_contrarian=request.is_contrarian,
        episode_id=request.episode_id,
        attempts=request.attempts,
    )
    leverage = resolve_leverage(policy, request.horizon, leverage_capable=request.leverage_capable)
    margin_available = active_book.margin_available(request.horizon, request.market)

    extra_reasons: list[str] = []
    if leverage.blocked_reason is not None:
        extra_reasons.append(leverage.blocked_reason)

    sizing = size_linear_plan(
        SizingRequest(
            direction=request.direction,
            valuation=LinearValuation(
                entry_price=request.entry_price,
                stop_price=request.stop_price,
                multiplier=request.multiplier,
                fx_rate=request.fx_rate,
                costs=request.costs,
                gap_stress_multiplier=request.gap_stress_multiplier,
            ),
            lot_size=request.lot_size,
            min_notional=request.min_notional,
            risk_budget=resolution.effective,
            available_margin=margin_available,
            leverage=leverage.value if leverage.usable else None,
            liquidity_max_quantity=request.liquidity_max_quantity,
            exposure_max_notional=request.exposure_max_notional,
            research_only=request.research_only,
            capital_basis=policy.capital_basis,
        )
    )

    reasons: list[str] = list(resolution.blocked_reasons)
    reasons.extend(extra_reasons)
    for reason in sizing.blocked_reasons:
        # 具体 scope 原因已由 resolution/leverage 给出时，不再重复泛化码。
        if reason == RISK_LIMIT_UNCONFIGURED and any(
            item in _RISK_SCOPE_REASONS for item in reasons
        ):
            continue
        if reason == LEVERAGE_UNCONFIGURED and LEVERAGE_UNCONFIRMED in reasons:
            continue
        reasons.append(reason)
    blocked = tuple(dict.fromkeys(reasons))

    notes: list[str] = list(resolution.notes)
    notes.extend(sizing.notes)
    if request.research_only:
        notes.append("research_only_plan: 本工作区机会规则为研究用途，数量结论不是下单指令")
    if not leverage.usable and leverage.value is not None:
        notes.append(
            f"leverage_not_applied: 候选杠杆 {leverage.value}（{leverage.source}）"
            "语义未确认，未用于数量建议"
        )

    return PlanSizingOutcome(
        plan_id=request.plan_id,
        opportunity_id=request.opportunity_id,
        episode_id=request.episode_id,
        instrument_id=request.instrument_id,
        market=request.market,
        horizon=request.horizon,
        direction=request.direction,
        quantity=sizing.quantity,
        executable_quantity_available=sizing.quantity is not None,
        sizing=sizing,
        risk_terms=resolution,
        leverage=leverage,
        margin_available=margin_available,
        equity=evaluate_equity_context(
            capital_basis=policy.capital_basis, equity=equity, peak_equity=peak_equity
        ),
        blocked_reasons=blocked,
        notes=tuple(dict.fromkeys(notes)),
        policy_version=policy.policy_version,
    )
