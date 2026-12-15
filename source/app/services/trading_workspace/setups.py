"""交易工作区两类机会规则的状态判定（W2-B / P03.1：trading-workspace-setups-v1）。

依据 docs/trading-workspace-algorithm-spec-20261111.md §14（A11 机会识别）候选规则表
逐条实现，只做**纯计算状态判定**：不读库、不写库、不取数、不下单、不决定预算。

首版仅此两类规则（算法合同 §14 首段）：

规则一 趋势回调（``SetupType.TREND_PULLBACK``）
    1. 冻结基准：同向结构中最近已确认 HL 支撑 ``S``（空头为已确认 LH 阻力）；
       ATR 取建候选之前最后完整根。
    2. 等待区域 ``[S-0.25*ATR, S+0.25*ATR]``。
    3. 观察触碰：完整 K 线范围与区域相交，且未触及候选保护边界。
    4. 确认触发：触碰之后**另一根**收盘 ``>区域上沿`` 且 ``>前一根收盘``。
    5. 候选保护边界 ``S-0.50*ATR``，按产品 tick 向保守方向取整（多头向下）。
    6. 追价上限：执行参考价不得高于确认收盘 ``+0.50*冻结ATR``（空头镜像为下限）。
    7. 目标：上方最近可核验结构目标；无目标则不生成完整金额计划（明确缺口）。
    8. 初始筛选：``net_reward/net_risk >= 2``，用入场区最不利价格与相同费用口径。

规则二 突破复测（``SetupType.BREAKOUT_RETEST``）
    1. 冻结基准：突破前已确认阻力 ``B``；ATR 取突破根之前最后完整根。
    2. 突破要求收盘 ``>B+0.10*ATR``；复测区 ``[B-0.25*ATR, B+0.25*ATR]``。
    3. 观察触碰：突破之后**另一根**完整 K 线与复测区相交（突破根自身不能充当复测根）。
    4. 确认触发：复测根收盘 ``>B+0.10*ATR``。
    5. 候选保护边界 ``B-0.50*ATR``，按 tick 向保守方向取整。
    6/7/8 同规则一（追价上限 / 目标几何 / 初始筛选）。

共同约束：
- 空头按多头逐条镜像；``Instrument.shortable=False`` 时**不产空头机会**（普通未借券
  现货不能凭空做空，算法合同 §14）。
- 全部参数标记 ``research_only=True``：试验起点，不是已验证交易参数；集中为
  ``SETUP_RULES`` 常量并整体版本化为 ``SETUP_RULES_VERSION``，调参必须发新版本号。
- 每步判定返回可解释结构 ``ConditionCheck``（机器可读名称 + 状态 + 观测值/阈值），
  便于 G-O01 真值表逐条件核对"哪个必要条件未满足"。
- 候选保护边界在入场前被触及 → 该候选终止（``INVALIDATED``），不因后续价格恢复复活。
- 禁止未来数据：只用 ``closed_at <= as_of`` 的已闭合 K 线；结构位只有在
  ``confirmed_at_index`` 落在可用窗口内时才可参与判定，晚确认结构一律忽略。

口径显式化（规格文本未逐字规定、本版本固定下来的分支；改判须发新版本号）：

- **ATR 冻结根**：规格对规则一写"建候选之前最后完整根"、对规则二写"突破根之前最后
  完整根"。本版本统一为**候选事件根的前一根**：规则一取支撑确认根 ``-1``，规则二取
  突破根 ``-1``。两侧都是严格因果值，不与事件根自身共用 ATR。
- **突破根判定**：突破需要"前一根收盘尚未越过缓冲"的越位事实（``prev_close <= B``）。
  否则价格长期位于阻力上方时每根都会被当成新突破根，复测永远无法成立。
- **失效区**：规格只写"收盘跌回失效区"。本版本把多头失效区定义为复测区下沿
  ``B-0.25*ATR``（收盘跌破即失效），空头镜像为上沿；与候选保护边界
  （``B-0.50*ATR``）分开报告，不混为一谈。
- **同根双触**：一根 K 线同时触及保护边界与满足确认时路径不可知（可能先被打掉再
  反转）。本版本按保守口径终止候选并标 ``path_uncertain=True``，不假设有利顺序。
- **无目标不否决机会**：规格 §14 只说"无目标则不生成完整金额计划"，故目标缺失时
  机会照常给出状态，但 ``PlanGeometry.complete=False`` 且 ``rr_screen`` 为
  ``undefined_no_target``；真正被否决的是 ``net_reward/net_risk < 2`` 的候选。
- **费用口径**：``fee_rate_per_side`` 是研究占位值（单边同费率、按名义额计），
  真实产品费率/最低费用/滑点由 A12/P04 接，本模块不声称已校准。

本模块不做的事（属其他任务卡）：episode 身份与终态复活（P03.2 lifecycle.py）、
期限管理（A13）、预算与数量（A12/P04）、回放成交（A15）、排序与解释（A14）。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_EVEN, Decimal, localcontext
from enum import Enum
from typing import Any

from app.schemas.trading_workspace import (
    Direction,
    Instrument,
    Market,
    Opportunity,
    OpportunityState,
    SetupType,
)
from app.services.trading_workspace.profiles import ViewProfile

# ---------------------------------------------------------------------------
# 规则版本与参数（全量 research_only：试验起点，非已校准参数）
# ---------------------------------------------------------------------------

SETUP_RULES_VERSION = "trading-workspace-setups-v1"

#: 与 features.py 同口径计算精度：50 位有效数字 + ROUND_HALF_EVEN。
WORKING_PRECISION = 50


@dataclass(frozen=True, slots=True)
class SetupRuleParameters:
    """算法合同 §14 候选规则表的全部数值参数（集中为常量，禁止散落魔数）。

    每个字段直接对应规格表格的一行/一格；``research_only`` 恒为 True，表示这些
    数字是试验起点而不是已验证交易参数（G-V04：不得据 pytest 通过宣称规则优势）。
    调参必须整体发布新的 ``rules_version``，旧版本保留可回放。
    """

    # 规则一：等待区域半宽 = 0.25*ATR；保护边界距离 = 0.50*ATR。
    pullback_zone_atr_mult: Decimal = Decimal("0.25")
    pullback_stop_atr_mult: Decimal = Decimal("0.50")
    # 规则二：突破缓冲 0.10*ATR；复测区半宽 0.25*ATR；保护边界 0.50*ATR。
    breakout_buffer_atr_mult: Decimal = Decimal("0.10")
    retest_zone_atr_mult: Decimal = Decimal("0.25")
    retest_stop_atr_mult: Decimal = Decimal("0.50")
    # 两条规则共用：追价上限 0.50*冻结ATR；初始净收益风险下限 2.0。
    chase_limit_atr_mult: Decimal = Decimal("0.50")
    min_net_reward_risk: Decimal = Decimal("2")
    # 费用口径：单边费率（入场/出场同费率，按名义额计），研究占位值。
    fee_rate_per_side: Decimal = Decimal("0.001")
    research_only: bool = True
    rules_version: str = SETUP_RULES_VERSION

    def as_metadata(self) -> dict[str, str]:
        """稳定字符串化参数表（发布/回放登记用；Decimal 不落 float）。"""
        return {
            "rules_version": self.rules_version,
            "research_only": "true" if self.research_only else "false",
            "trend_pullback.zone_atr_mult": str(self.pullback_zone_atr_mult),
            "trend_pullback.structural_stop_atr_mult": str(self.pullback_stop_atr_mult),
            "breakout_retest.buffer_atr_mult": str(self.breakout_buffer_atr_mult),
            "breakout_retest.retest_zone_atr_mult": str(self.retest_zone_atr_mult),
            "breakout_retest.structural_stop_atr_mult": str(self.retest_stop_atr_mult),
            "shared.chase_limit_atr_mult": str(self.chase_limit_atr_mult),
            "shared.min_net_reward_risk": str(self.min_net_reward_risk),
            "shared.fee_rate_per_side": str(self.fee_rate_per_side),
        }


#: 全模块唯一参数实例；消费方只能读取，不能就地改值（frozen dataclass）。
SETUP_RULES = SetupRuleParameters()

#: 判定顺序（``evaluate_setups`` 输出顺序；稳定顺序便于真值表与快照回放）。
SETUP_ORDER: tuple[tuple[SetupType, Direction], ...] = (
    (SetupType.TREND_PULLBACK, Direction.LONG),
    (SetupType.TREND_PULLBACK, Direction.SHORT),
    (SetupType.BREAKOUT_RETEST, Direction.LONG),
    (SetupType.BREAKOUT_RETEST, Direction.SHORT),
)


# ---------------------------------------------------------------------------
# 输入侧枚举（结构服务给出的已确认结论；本模块只消费不重算）
# ---------------------------------------------------------------------------


class StructureTrend(str, Enum):
    """结构方向结论。``mixed``/``unknown`` 是"过渡/未确认"，不是方向票。"""

    UP = "up"
    DOWN = "down"
    MIXED = "mixed"
    UNKNOWN = "unknown"


class LevelKind(str, Enum):
    """已确认结构位角色。方向与角色错配即结构冲突（不得互换使用）。"""

    SUPPORT = "support"
    RESISTANCE = "resistance"


class ConditionStatus(str, Enum):
    """单个必要条件的判定状态；UNKNOWN 只用于缺输入无法判定的分支。"""

    PASS = "pass"
    FAIL = "fail"
    UNKNOWN = "unknown"


class RRScreen(str, Enum):
    """初始净收益风险筛选结果（不把"未定义"写成 0 或失败）。"""

    PASS = "pass"
    FAIL = "fail"
    # 无可核验结构目标：规格要求"不生成完整金额计划"，故未定义而非失败。
    UNDEFINED_NO_TARGET = "undefined_no_target"
    # 突破尚未发生：冻结入场区还不存在，无法计算（不是失败）。
    PENDING = "pending"


# ---------------------------------------------------------------------------
# 输入结构（K 线 / 结构位 / 结构快照）
# ---------------------------------------------------------------------------


def _to_decimal(value: Decimal | int | str, name: str) -> Decimal:
    """精确 Decimal 转换：float/bool 一律拒绝（金额/价格/数量禁 float）。"""
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError(f"{name} must be an exact Decimal/int/str, float is forbidden")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, str):
        try:
            result = Decimal(value.strip())
        except ArithmeticError:
            raise ValueError(f"{name} is not a valid decimal: {value!r}") from None
    else:
        raise TypeError(f"{name} must be Decimal/int/str, got {type(value).__name__}")
    if not result.is_finite():
        raise ValueError(f"{name} must be finite, got {value!r}")
    return result


def _require_utc(name: str, value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError(f"{name} must be datetime, got {type(value).__name__}")
    if value.tzinfo is None:
        raise ValueError(f"{name} must be UTC-aware (naive time is rejected)")
    return value.astimezone(timezone.utc)


def _scale(value: Decimal, factor: Decimal) -> Decimal:
    """Decimal 精确乘（工作精度内，避免 0.1/0.25 之类系数引入 float 行为）。"""
    with localcontext() as ctx:
        ctx.prec = WORKING_PRECISION
        ctx.rounding = ROUND_HALF_EVEN
        return value * factor


def _ratio(numerator: Decimal, denominator: Decimal) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = WORKING_PRECISION
        ctx.rounding = ROUND_HALF_EVEN
        return numerator / denominator


def floor_to_tick(price: Decimal, tick: Decimal) -> Decimal:
    """向下取整到 tick 的整数倍（多头保护边界用：更低 = 更保守）。"""
    if price <= 0:
        raise ValueError(f"price must be > 0, got {price}")
    if tick <= 0:
        raise ValueError(f"tick must be > 0, got {tick}")
    with localcontext() as ctx:
        ctx.prec = WORKING_PRECISION
        ctx.rounding = ROUND_HALF_EVEN
        steps = (price / tick).to_integral_value(rounding=ROUND_FLOOR)
        return steps * tick


def ceil_to_tick(price: Decimal, tick: Decimal) -> Decimal:
    """向上取整到 tick 的整数倍（空头保护边界用：更高 = 更保守）。"""
    if price <= 0:
        raise ValueError(f"price must be > 0, got {price}")
    if tick <= 0:
        raise ValueError(f"tick must be > 0, got {tick}")
    with localcontext() as ctx:
        ctx.prec = WORKING_PRECISION
        ctx.rounding = ROUND_HALF_EVEN
        steps = (price / tick).to_integral_value(rounding=ROUND_CEILING)
        return steps * tick


def conservative_stop(price: Decimal, tick: Decimal, direction: Direction) -> Decimal:
    """按产品 tick 向保守方向取整：多头向下（floor）、空头向上（ceil）。

    保守 = 让候选保护边界离入场区更远（风险距离更大），绝不因为取整把边界挪进
    入场区；Plan 合同要求保护止损不得落在入场区内。
    """
    if direction is Direction.LONG:
        return floor_to_tick(price, tick)
    return ceil_to_tick(price, tick)


def structural_stop(
    reference: Decimal, atr: Decimal, mult: Decimal, direction: Direction
) -> Decimal:
    """结构位 −/＋ mult*ATR 的**未取整**保护边界（空头对称为结构位 + mult*ATR）。

    多头把保护边界放在结构支撑下方，空头镜像放在结构阻力上方：两条规则都让
    保护边界与入场区位于结构位的同一侧之外，方向不对称会直接把止损放进入场区。
    """
    offset = _scale(atr, mult)
    return reference - offset if direction is Direction.LONG else reference + offset


@dataclass(frozen=True, slots=True)
class Bar:
    """一根**已闭合** K 线（OHLC 全 Decimal，禁止 float）。

    ``index`` 必须从 0 连续编号（本模块据此把结构位的 ``bar_index`` /
    ``confirmed_at_index`` 直接当位置用）；``closed_at`` 严格递增且 UTC aware。
    ``high >= max(open, close)``、``low <= min(open, close)``、价格 > 0 属输入
    自洽检查，违反即拒绝——坏值不静默归零。
    """

    index: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    closed_at: datetime

    def __post_init__(self) -> None:
        if isinstance(self.index, bool) or not isinstance(self.index, int):
            raise TypeError("bar.index must be int")
        if self.index < 0:
            raise ValueError("bar.index must be >= 0")
        for name in ("open", "high", "low", "close"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, Decimal):
                raise TypeError(f"bar.{name} must be Decimal, got {type(value).__name__}")
            if not value.is_finite():
                raise ValueError(f"bar.{name} must be finite, got {value!r}")
            if value <= 0:
                raise ValueError(f"bar.{name} must be > 0, got {value}")
        if self.high < self.low:
            raise ValueError(f"bar {self.index}: high {self.high} < low {self.low}")
        if self.high < max(self.open, self.close):
            raise ValueError(f"bar {self.index}: high {self.high} below open/close")
        if self.low > min(self.open, self.close):
            raise ValueError(f"bar {self.index}: low {self.low} above open/close")
        object.__setattr__(self, "closed_at", _require_utc("bar.closed_at", self.closed_at))

    @classmethod
    def from_ohlc(
        cls,
        index: int,
        open_: Decimal | int | str,
        high: Decimal | int | str,
        low: Decimal | int | str,
        close: Decimal | int | str,
        closed_at: datetime,
    ) -> Bar:
        """便捷构造：接受 str/int/Decimal，float 明确拒绝。"""
        return cls(
            index=index,
            open=_to_decimal(open_, "bar.open"),
            high=_to_decimal(high, "bar.high"),
            low=_to_decimal(low, "bar.low"),
            close=_to_decimal(close, "bar.close"),
            closed_at=closed_at,
        )


@dataclass(frozen=True, slots=True)
class StructureLevel:
    """一个已确认结构位（由 A03 结构服务产生，本模块只消费冻结值）。

    - ``bar_index``：该摆动点所在的已闭合 K 线；
    - ``confirmed_at_index``：该点被**确认**（当时可知）的 K 线索引，必须
      ``>= bar_index``；晚于可用窗口的确认一律忽略（禁止未来数据）。
    """

    kind: LevelKind
    price: Decimal
    bar_index: int
    confirmed_at_index: int
    label: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.kind, LevelKind):
            raise TypeError(f"level.kind must be LevelKind, got {type(self.kind).__name__}")
        if isinstance(self.price, bool) or not isinstance(self.price, Decimal):
            raise TypeError("level.price must be Decimal (float is forbidden)")
        if not self.price.is_finite() or self.price <= 0:
            raise ValueError(f"level.price must be finite and > 0, got {self.price!r}")
        for name in ("bar_index", "confirmed_at_index"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"level.{name} must be int")
            if value < 0:
                raise ValueError(f"level.{name} must be >= 0")
        if self.confirmed_at_index < self.bar_index:
            raise ValueError(
                f"level {self.label or self.kind.value}: confirmed_at_index "
                f"{self.confirmed_at_index} earlier than bar_index {self.bar_index}"
            )

    @classmethod
    def of(
        cls,
        kind: LevelKind | str,
        price: Decimal | int | str,
        bar_index: int,
        confirmed_at_index: int,
        label: str = "",
    ) -> StructureLevel:
        """便捷构造：kind 接受 LevelKind 或 "support"/"resistance" 字面量。"""
        return cls(
            kind=kind if isinstance(kind, LevelKind) else LevelKind(kind),
            price=_to_decimal(price, "level.price"),
            bar_index=bar_index,
            confirmed_at_index=confirmed_at_index,
            label=label,
        )


@dataclass(frozen=True, slots=True)
class StructureContext:
    """结构快照：已确认趋势结论 + 已确认结构位集合（不含候选点/未确认锚点）。"""

    trend: StructureTrend
    levels: tuple[StructureLevel, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.trend, StructureTrend):
            raise TypeError(f"structure.trend must be StructureTrend, got {self.trend!r}")
        object.__setattr__(self, "levels", tuple(self.levels))
        for level in self.levels:
            if not isinstance(level, StructureLevel):
                raise TypeError(
                    f"structure.levels items must be StructureLevel, got {type(level).__name__}"
                )


@dataclass(frozen=True, slots=True)
class SetupInputs:
    """一次判定的全部输入快照（纯数据；无隐藏状态、无外部调用）。

    ``atr`` 必须与 ``bars`` 逐位对齐（由 features.atr_wilder 产出的 ATR14），
    缺值为 None；ATR=0 与缺值同等视为"无波动尺度"，不作为风险分母（算法合同 §5）。
    """

    instrument: Instrument
    profile: ViewProfile
    as_of: datetime
    bars: Sequence[Bar]
    atr: Sequence[Decimal | None]
    structure: StructureContext

    def __post_init__(self) -> None:
        if not isinstance(self.instrument, Instrument):
            raise TypeError("inputs.instrument must be contract-v1 Instrument")
        if not isinstance(self.profile, ViewProfile):
            raise TypeError("inputs.profile must be ViewProfile")
        if not isinstance(self.structure, StructureContext):
            raise TypeError("inputs.structure must be StructureContext")
        object.__setattr__(self, "as_of", _require_utc("inputs.as_of", self.as_of))
        bars = tuple(self.bars)
        atr = tuple(self.atr)
        if len(bars) != len(atr):
            raise ValueError(f"atr must align with bars: {len(atr)} != {len(bars)}")
        previous_close: datetime | None = None
        for position, bar in enumerate(bars):
            if not isinstance(bar, Bar):
                raise TypeError(f"bars[{position}] must be Bar, got {type(bar).__name__}")
            if bar.index != position:
                raise ValueError(
                    f"bars[{position}].index must be {position} (dense 0-based series), "
                    f"got {bar.index}"
                )
            if previous_close is not None and bar.closed_at <= previous_close:
                raise ValueError(f"bars[{position}].closed_at must increase strictly")
            previous_close = bar.closed_at
            value = atr[position]
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, Decimal):
                raise TypeError(
                    f"atr[{position}] must be Decimal or None, got {type(value).__name__}"
                )
            if not value.is_finite():
                raise ValueError(f"atr[{position}] must be finite, got {value!r}")
            if value < 0:
                raise ValueError(f"atr[{position}] must be >= 0, got {value}")
        object.__setattr__(self, "bars", bars)
        object.__setattr__(self, "atr", atr)

    def usable_window(self) -> tuple[tuple[Bar, ...], tuple[Decimal | None, ...], int]:
        """裁出 ``closed_at <= as_of`` 的前缀（禁止未来数据），并统计被忽略根数。

        ``closed_at`` 严格递增且索引连续，因此裁剪结果必然是前缀、索引不失真。
        """
        usable = 0
        for bar in self.bars:
            if bar.closed_at <= self.as_of:
                usable += 1
            else:
                break
        return self.bars[:usable], self.atr[:usable], len(self.bars) - usable


# ---------------------------------------------------------------------------
# 输出结构（可解释判定结果）
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ConditionCheck:
    """一条必要条件的判定证据：机器名 + 状态 + 观测值/阈值（便于真值表核对）。"""

    name: str
    status: ConditionStatus
    detail: str = ""
    observed: Decimal | None = None
    threshold: Decimal | None = None


@dataclass(frozen=True, slots=True)
class PlanGeometry:
    """冻结的计划几何（不是订单、不是模拟成交）。

    ``complete=False`` 表示缺少目标等必要元素：规格要求"不生成完整金额计划"，
    此时消费方不得反向凑目标或收益风险比。保护止损是独立的计划风险边界，
    不是已成交止损，也不是结构收盘失效位（两者须另列，算法合同 §14 末段）。

    冻结时机：几何在**候选创建根**（趋势回调 = 结构确认根，突破复测 = 突破根）
    一次算定，之后不随后续价格移动。突破尚未发生时入场区/保护边界还没有冻结
    事实，三者一律 None——不虚构待突破价位当止损。

    ``chase_limit`` 的方向语义：多头是**上限**（执行参考价必须 <= 该值），
    空头是**下限**（执行参考价必须 >= 该值）；确认之前为 None。
    """

    entry_zone_low: Decimal | None = None
    entry_zone_high: Decimal | None = None
    protective_stop: Decimal | None = None
    chase_limit: Decimal | None = None
    target: Decimal | None = None
    net_reward: Decimal | None = None
    net_risk: Decimal | None = None
    net_reward_risk: Decimal | None = None
    rr_screen: RRScreen = RRScreen.PENDING
    complete: bool = False
    gaps: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, str | None]:
        """字符串化（发布/对比用）：Decimal 不转 float，未定义保持 None。"""
        return {
            "entry_zone_low": None if self.entry_zone_low is None else str(self.entry_zone_low),
            "entry_zone_high": (
                None if self.entry_zone_high is None else str(self.entry_zone_high)
            ),
            "protective_stop": (
                None if self.protective_stop is None else str(self.protective_stop)
            ),
            "chase_limit": None if self.chase_limit is None else str(self.chase_limit),
            "target": None if self.target is None else str(self.target),
            "net_reward": None if self.net_reward is None else str(self.net_reward),
            "net_risk": None if self.net_risk is None else str(self.net_risk),
            "net_reward_risk": (
                None if self.net_reward_risk is None else str(self.net_reward_risk)
            ),
            "rr_screen": self.rr_screen.value,
            "complete": "true" if self.complete else "false",
        }


@dataclass(frozen=True, slots=True)
class SetupProvenance:
    """判定的身份与口径（可回放、可审计；不含任务执行时间等非确定元数据）。"""

    as_of: datetime
    market: Market
    instrument_id: str
    primary_horizon: str
    bar_interval: str
    profile_version: str
    rules_version: str = SETUP_RULES_VERSION
    research_only: bool = True
    bars_used: int = 0
    future_bars_ignored: int = 0


@dataclass(frozen=True, slots=True)
class SetupEvaluation:
    """一个 (setup, direction) 组合在 as_of 的判定结果。

    ``state=None`` 表示**没有产生机会**（必要条件在候选成立前就不满足）：做空
    工具缺失、profile/market 不适用、结构未确认或冲突、ATR 不可用、初始筛选
    不通过、数据不足。此时 ``failed_conditions`` 给出原因，``blocked_reasons``
    单列非市场性限制（不得被写成 invalidation 冒充市场失效）。
    """

    setup: SetupType
    direction: Direction
    state: OpportunityState | None
    reason: str
    provenance: SetupProvenance
    conditions: tuple[ConditionCheck, ...] = ()
    failed_conditions: tuple[str, ...] = ()
    blocked_reasons: tuple[str, ...] = ()
    gaps: tuple[str, ...] = ()
    geometry: PlanGeometry | None = None
    anchor: StructureLevel | None = None
    atr: Decimal | None = None
    atr_bar_index: int | None = None
    atr_frozen: bool = False
    touch_bar_index: int | None = None
    trigger_bar_index: int | None = None
    confirmation_close: Decimal | None = None
    path_uncertain: bool = False
    # Populated by the service from the source bar's explicit close clock.
    triggered_at: datetime | None = None
    trigger_review: dict[str, Any] | None = None
    review_anchor: dict[str, str] | None = None

    @property
    def produced(self) -> bool:
        """是否产生了机会（有状态）。终态 INVALIDATED 仍算产生过。"""
        return self.state is not None

    @property
    def plan_complete(self) -> bool:
        return self.geometry is not None and self.geometry.complete

    @property
    def unknown_conditions(self) -> tuple[str, ...]:
        return tuple(
            check.name for check in self.conditions if check.status is ConditionStatus.UNKNOWN
        )

    def condition(self, name: str) -> ConditionCheck | None:
        for check in self.conditions:
            if check.name == name:
                return check
        return None


class _Outcome(str, Enum):
    """内部路径扫描结果（映射到 OpportunityState，不直接对外）。"""

    WATCHING = "watching"
    ARMED = "armed"
    TRIGGERED = "triggered"
    INVALIDATED = "invalidated"


_STATE_BY_OUTCOME: dict[_Outcome, OpportunityState] = {
    _Outcome.WATCHING: OpportunityState.WATCHING,
    _Outcome.ARMED: OpportunityState.ARMED,
    _Outcome.TRIGGERED: OpportunityState.TRIGGERED,
    _Outcome.INVALIDATED: OpportunityState.INVALIDATED,
}

# 方向 → 规则一要求的锚定结构角色（多头 HL 支撑 / 空头 LH 阻力）。
_ANCHOR_KIND: dict[Direction, LevelKind] = {
    Direction.LONG: LevelKind.SUPPORT,
    Direction.SHORT: LevelKind.RESISTANCE,
}
# 方向 → 规则二要求的突破基准角色（多头确认阻力 / 空头确认支撑）。
_BREAKOUT_KIND: dict[Direction, LevelKind] = {
    Direction.LONG: LevelKind.RESISTANCE,
    Direction.SHORT: LevelKind.SUPPORT,
}
# 方向 → 目标所在的结构角色（多头取上方阻力 / 空头取下方支撑）。
_TARGET_KIND: dict[Direction, LevelKind] = {
    Direction.LONG: LevelKind.RESISTANCE,
    Direction.SHORT: LevelKind.SUPPORT,
}
_REQUIRED_TREND: dict[Direction, StructureTrend] = {
    Direction.LONG: StructureTrend.UP,
    Direction.SHORT: StructureTrend.DOWN,
}


# ---------------------------------------------------------------------------
# 判定小工具
# ---------------------------------------------------------------------------


def _check(
    name: str,
    satisfied: bool | None,
    detail: str = "",
    *,
    observed: Decimal | None = None,
    threshold: Decimal | None = None,
) -> ConditionCheck:
    if satisfied is None:
        status = ConditionStatus.UNKNOWN
    else:
        status = ConditionStatus.PASS if satisfied else ConditionStatus.FAIL
    return ConditionCheck(name, status, detail, observed, threshold)


def _failed(conditions: Sequence[ConditionCheck]) -> tuple[str, ...]:
    """未满足的必要条件名（只列 FAIL；UNKNOWN 走 ``unknown_conditions``）。"""
    return tuple(check.name for check in conditions if check.status is ConditionStatus.FAIL)


def _intersects(bar: Bar, zone_low: Decimal, zone_high: Decimal) -> bool:
    """完整 K 线范围与区域相交（含等号：触及边界即算触碰）。"""
    return bar.low <= zone_high and bar.high >= zone_low


def _protective_touched(bar: Bar, protective: Decimal, direction: Direction) -> bool:
    """候选保护边界被触及（含等号：触达即视为被打到，保守处理）。"""
    if direction is Direction.LONG:
        return bar.low <= protective
    return bar.high >= protective


def _beyond(price: Decimal, reference: Decimal, buffer: Decimal, direction: Direction) -> bool:
    """收盘是否越过"结构位 ± 缓冲"（含缓冲边界之外，严格不等）。"""
    if direction is Direction.LONG:
        return price > reference + buffer
    return price < reference - buffer


def _worst_entry(zone_low: Decimal, zone_high: Decimal, direction: Direction) -> Decimal:
    """入场区最不利价格：多头取上沿（买得最贵）、空头取下沿（卖得最便宜）。"""
    return zone_high if direction is Direction.LONG else zone_low


def _geometry_problem(
    zone_low: Decimal, zone_high: Decimal, raw_stop: Decimal, direction: Direction
) -> str | None:
    """区域/保护边界是否可用；返回问题描述或 None（不把非法几何带进 Plan）。

    规格未明说但必须成立的三个前提：区域下沿为正（价格为负无意义）、区域非退化，
    以及保护边界严格在入场区之外（Plan 合同禁止止损落在入场区内）。
    """
    if zone_low <= 0 or zone_high <= 0:
        return "waiting/retest zone bounds must be > 0"
    if zone_low > zone_high:
        return "zone lower bound must not exceed the upper bound"
    if raw_stop <= 0:
        return "protective boundary must be > 0"
    if direction is Direction.LONG and raw_stop >= zone_low:
        return "long protective boundary must sit strictly below the entry zone"
    if direction is Direction.SHORT and raw_stop <= zone_high:
        return "short protective boundary must sit strictly above the entry zone"
    return None


def _reject(
    setup: SetupType,
    direction: Direction,
    reason: str,
    conditions: Sequence[ConditionCheck],
    provenance: SetupProvenance,
    *,
    blocked_reasons: Sequence[str] = (),
    gaps: Sequence[str] = (),
    geometry: PlanGeometry | None = None,
    anchor: StructureLevel | None = None,
    atr: Decimal | None = None,
    atr_bar_index: int | None = None,
    atr_frozen: bool = False,
) -> SetupEvaluation:
    """构造"未产生机会"的判定结果（必要条件不满足，或工具能力不允许）。"""
    return SetupEvaluation(
        setup=setup,
        direction=direction,
        state=None,
        reason=reason,
        provenance=provenance,
        conditions=tuple(conditions),
        failed_conditions=_failed(conditions),
        blocked_reasons=tuple(blocked_reasons),
        gaps=tuple(gaps),
        geometry=geometry,
        anchor=anchor,
        atr=atr,
        atr_bar_index=atr_bar_index,
        atr_frozen=atr_frozen,
    )


@dataclass(frozen=True, slots=True)
class _GateResult:
    """两条规则共用门禁的结论：已通过的条件 + 首个未通过原因 + 独立限制集合。"""

    conditions: tuple[ConditionCheck, ...]
    failure: str | None = None
    gaps: tuple[str, ...] = ()
    blocked_reasons: tuple[str, ...] = ()


def _guard_common(inputs: SetupInputs, direction: Direction, bars: Sequence[Bar]) -> _GateResult:
    """两条规则共用的前置门禁：数据量 / market 适用性 / instrument 有效期 / 做空工具。

    这些条件与具体规则无关，所以只在门禁里判一次；任一不满足就不产生机会
    （``SetupEvaluation.state=None``），原因写在 ``failure``。
    """
    conditions: list[ConditionCheck] = []
    blocked: tuple[str, ...] = ()

    enough = len(bars) >= 2
    conditions.append(
        _check(
            "enough_closed_bars",
            enough,
            "at least two closed bars are needed to freeze a structural reference",
            observed=Decimal(len(bars)),
            threshold=Decimal(2),
        )
    )
    if not enough:
        return _GateResult(tuple(conditions), "insufficient_bars", ("insufficient_bars",))

    applicable = inputs.instrument.market in inputs.profile.markets
    conditions.append(
        _check(
            "profile_market_applicable",
            applicable,
            f"instrument market {inputs.instrument.market.value} must be covered by "
            f"profile {inputs.profile.profile_version} markets",
        )
    )
    if not applicable:
        return _GateResult(
            tuple(conditions), "profile_not_applicable", ("profile_market_not_applicable",)
        )

    instrument = inputs.instrument
    active = instrument.valid_from <= inputs.as_of and (
        instrument.valid_to is None or inputs.as_of <= instrument.valid_to
    )
    conditions.append(
        _check(
            "instrument_active_at_as_of",
            active,
            "analysis reference time must fall inside the instrument validity window",
        )
    )
    if not active:
        return _GateResult(tuple(conditions), "instrument_not_active", ("instrument_not_active",))

    if direction is Direction.SHORT:
        shortable = instrument.shortable
        conditions.append(
            _check(
                "short_tool_available",
                shortable,
                "no verified short instrument; an unborrowed spot product cannot be "
                "shorted out of thin air (alg-spec §14)",
            )
        )
        if not shortable:
            return _GateResult(
                tuple(conditions),
                "short_not_available",
                ("short_tool_missing",),
                ("short_not_supported",),
            )
        if instrument.borrow_uncertain:
            # 借券不确定性是独立限制：不否决研究结论，但必须显式列出。
            blocked = ("borrow_uncertain",)

    return _GateResult(tuple(conditions), None, (), blocked)


def _rejected_by_gate(
    setup: SetupType,
    direction: Direction,
    gate: _GateResult,
    provenance: SetupProvenance,
) -> SetupEvaluation:
    """把门禁失败转成"未产生机会"的判定（条件证据完整保留）。"""
    assert gate.failure is not None  # noqa: S101 - 调用点已判空，属内部不变量
    return _reject(
        setup,
        direction,
        gate.failure,
        gate.conditions,
        provenance,
        blocked_reasons=gate.blocked_reasons,
        gaps=gate.gaps,
    )


def _known_levels(structure: StructureContext, last_index: int) -> tuple[StructureLevel, ...]:
    """过滤掉在 as_of 可用窗口内尚未确认的结构位（禁止未来数据）。"""
    return tuple(
        level
        for level in structure.levels
        if level.confirmed_at_index <= last_index and level.bar_index <= last_index
    )


def _select_anchor(
    levels: Sequence[StructureLevel],
    kind: LevelKind,
    direction: Direction,
    bars: Sequence[Bar],
) -> StructureLevel | None:
    """规则一冻结基准：最近一个已确认、且确认当时位于价格正确一侧的结构位。

    - 多头取已确认 HL 支撑（SUPPORT），要求确认根收盘高于该支撑（支撑在下方）；
    - 空头镜像取已确认 LH 阻力（RESISTANCE），要求确认根收盘低于该阻力。
    多个候选时取 ``confirmed_at_index`` 最大者（最近），并列取离确认收盘更近者。
    """
    candidates: list[StructureLevel] = []
    for level in levels:
        if level.kind is not kind:
            continue
        reference_close = bars[level.confirmed_at_index].close
        if direction is Direction.LONG and level.price < reference_close:
            candidates.append(level)
        elif direction is Direction.SHORT and level.price > reference_close:
            candidates.append(level)
    if not candidates:
        return None

    def proximity(level: StructureLevel) -> Decimal:
        return abs(level.price - bars[level.confirmed_at_index].close)

    return max(candidates, key=lambda level: (level.confirmed_at_index, -proximity(level)))


def _select_target(
    levels: Sequence[StructureLevel],
    kind: LevelKind,
    reference_price: Decimal,
    direction: Direction,
    *,
    confirmed_upto: int,
) -> StructureLevel | None:
    """上方（空头为下方）最近的可核验结构目标；找不到就是缺口，不反向凑。"""
    candidates = [
        level
        for level in levels
        if level.kind is kind
        and level.confirmed_at_index <= confirmed_upto
        and (
            level.price > reference_price
            if direction is Direction.LONG
            else level.price < reference_price
        )
    ]
    if not candidates:
        return None
    return min(
        candidates,
        key=lambda level: (abs(level.price - reference_price), level.confirmed_at_index),
    )


def _net_reward(
    entry_price: Decimal, target: Decimal, direction: Direction, fee_rate: Decimal
) -> Decimal:
    """费用后收益：价格差减去入场/出场两侧按名义额计的同费率费用。"""
    gross = target - entry_price if direction is Direction.LONG else entry_price - target
    with localcontext() as ctx:
        ctx.prec = WORKING_PRECISION
        ctx.rounding = ROUND_HALF_EVEN
        return gross - fee_rate * (entry_price + target)


def _net_risk(
    entry_price: Decimal, protective: Decimal, direction: Direction, fee_rate: Decimal
) -> Decimal:
    """费用后风险：价格距离加上入场/出场两侧按名义额计的同费率费用。"""
    gross = entry_price - protective if direction is Direction.LONG else protective - entry_price
    with localcontext() as ctx:
        ctx.prec = WORKING_PRECISION
        ctx.rounding = ROUND_HALF_EVEN
        return gross + fee_rate * (entry_price + protective)


def _screen_geometry(
    *,
    direction: Direction,
    zone_low: Decimal,
    zone_high: Decimal,
    protective: Decimal,
    target: Decimal | None,
    fee_rate: Decimal,
    min_rr: Decimal,
) -> tuple[Decimal | None, Decimal | None, Decimal | None, RRScreen]:
    """按规格用入场区最不利价格做初始净收益风险筛选。"""
    if target is None:
        return None, None, None, RRScreen.UNDEFINED_NO_TARGET
    entry = _worst_entry(zone_low, zone_high, direction)
    net_reward = _net_reward(entry, target, direction, fee_rate)
    net_risk = _net_risk(entry, protective, direction, fee_rate)
    if net_risk <= 0:
        # 保护边界未落在入场区之外属几何矛盾，不得反推无穷倍率。
        return net_reward, net_risk, None, RRScreen.FAIL
    rr = _ratio(net_reward, net_risk)
    return net_reward, net_risk, rr, (RRScreen.PASS if rr >= min_rr else RRScreen.FAIL)


# ---------------------------------------------------------------------------
# 规则一：趋势回调
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _PathResult:
    """逐根回放的中间结果（两条规则共用形状）。"""

    outcome: _Outcome
    reason: str
    touch_index: int | None = None
    trigger_index: int | None = None
    confirmation_close: Decimal | None = None
    path_uncertain: bool = False
    end_index: int = 0
    invalidated_by: str | None = None


def _pullback_confirms(
    bar: Bar, previous_close: Decimal, zone_low: Decimal, zone_high: Decimal, direction: Direction
) -> bool:
    """确认触发：触碰之后另一根收盘越过区域远侧且强于前一根收盘。"""
    if direction is Direction.LONG:
        return bar.close > zone_high and bar.close > previous_close
    return bar.close < zone_low and bar.close < previous_close


def _scan_pullback_path(
    bars: Sequence[Bar],
    anchor_index: int,
    zone_low: Decimal,
    zone_high: Decimal,
    protective: Decimal,
    direction: Direction,
) -> _PathResult:
    """从结构确认根之后逐根回放触碰 / 确认 / 保护边界（只用已闭合 K 线）。

    单根内的判定顺序固定为"先判保护边界、再判触碰/确认"：一根既击穿保护边界又
    满足确认时路径不可知（可能先被打掉再反转），按同根双触的保守口径终止并标记
    ``path_uncertain``，不假设有利顺序。
    """
    touch_index: int | None = None
    last_index = len(bars) - 1
    for index in range(anchor_index + 1, last_index + 1):
        bar = bars[index]
        confirms = _pullback_confirms(bar, bars[index - 1].close, zone_low, zone_high, direction)
        if _protective_touched(bar, protective, direction):
            ambiguous = confirms and _intersects(bar, zone_low, zone_high)
            return _PathResult(
                outcome=_Outcome.INVALIDATED,
                reason=(
                    "invalidated_protective_touched_on_confirmation_bar"
                    if ambiguous
                    else "invalidated_protective_touched"
                ),
                touch_index=touch_index,
                path_uncertain=ambiguous,
                end_index=index,
                invalidated_by="protective_stop_touched",
            )
        if touch_index is None and _intersects(bar, zone_low, zone_high):
            touch_index = index
        if touch_index is not None and index > touch_index and confirms:
            return _PathResult(
                outcome=_Outcome.TRIGGERED,
                reason="triggered",
                touch_index=touch_index,
                trigger_index=index,
                confirmation_close=bar.close,
                end_index=index,
            )
    if touch_index is not None:
        return _PathResult(
            outcome=_Outcome.ARMED,
            reason="armed_awaiting_confirmation",
            touch_index=touch_index,
            end_index=last_index,
        )
    return _PathResult(outcome=_Outcome.WATCHING, reason="awaiting_pullback", end_index=last_index)


def evaluate_trend_pullback(
    inputs: SetupInputs, direction: Direction = Direction.LONG
) -> SetupEvaluation:
    """规则一：趋势回调在 as_of 的状态判定（纯函数；不产生订单或数量）。"""
    setup = SetupType.TREND_PULLBACK
    bars, atr, ignored = inputs.usable_window()
    provenance = _provenance(inputs, len(bars), ignored)
    gate = _guard_common(inputs, direction, bars)
    if gate.failure is not None:
        return _rejected_by_gate(setup, direction, gate, provenance)
    conditions: list[ConditionCheck] = list(gate.conditions)
    blocked = gate.blocked_reasons
    rules = SETUP_RULES

    # 1) 结构前提：本级别同向结构已确认；过渡/未确认与反向都是明确拒绝。
    required = _REQUIRED_TREND[direction]
    trend = inputs.structure.trend
    if trend is required:
        conditions.append(_check("structure_trend_confirmed", True, trend.value))
    elif trend in (StructureTrend.MIXED, StructureTrend.UNKNOWN):
        conditions.append(
            _check(
                "structure_trend_confirmed",
                False,
                f"structure is {trend.value} (transition/unconfirmed), not {required.value}",
            )
        )
        return _reject(
            setup,
            direction,
            "structure_not_confirmed",
            conditions,
            provenance,
            blocked_reasons=blocked,
        )
    else:
        conditions.append(
            _check(
                "structure_trend_confirmed",
                False,
                f"structure is {trend.value}, opposite to the {required.value} structure "
                "this pullback rule requires",
            )
        )
        return _reject(
            setup, direction, "structure_conflict", conditions, provenance, blocked_reasons=blocked
        )

    levels = _known_levels(inputs.structure, len(bars) - 1)

    # 2) 冻结基准：最近已确认 HL 支撑 S（空头为 LH 阻力）。
    anchor_kind = _ANCHOR_KIND[direction]
    anchor = _select_anchor(levels, anchor_kind, direction, bars)
    anchor_name = (
        "confirmed_higher_low_available"
        if direction is Direction.LONG
        else "confirmed_lower_high_available"
    )
    if anchor is None:
        conditions.append(
            _check(
                anchor_name,
                False,
                f"no confirmed {anchor_kind.value} on the required side of the price at "
                "its confirmation bar within the as_of window",
            )
        )
        return _reject(
            setup,
            direction,
            f"no_{anchor_name}",
            conditions,
            provenance,
            blocked_reasons=blocked,
        )
    conditions.append(
        _check(
            anchor_name,
            True,
            f"{anchor.kind.value} {anchor.price} confirmed at bar {anchor.confirmed_at_index}",
            observed=anchor.price,
        )
    )

    # 3) ATR 冻结根 = 建候选（结构确认）之前最后一根完整 K 线。
    freeze_index = anchor.confirmed_at_index - 1
    frozen_atr = atr[freeze_index] if freeze_index >= 0 else None
    if frozen_atr is None or frozen_atr <= 0:
        conditions.append(
            _check(
                "atr_available",
                False,
                f"ATR at freeze bar {freeze_index} is missing or <= 0; ATR=0/missing is "
                "not a usable risk scale",
            )
        )
        return _reject(
            setup,
            direction,
            "atr_unavailable",
            conditions,
            provenance,
            blocked_reasons=blocked,
            gaps=("atr_unavailable",),
            anchor=anchor,
            atr_bar_index=freeze_index,
        )
    conditions.append(
        _check("atr_available", True, f"frozen atr from bar {freeze_index}", observed=frozen_atr)
    )

    # 4) 等待区域与候选保护边界（tick 向保守方向取整）。
    zone_half = _scale(frozen_atr, rules.pullback_zone_atr_mult)
    zone_low = anchor.price - zone_half
    zone_high = anchor.price + zone_half
    raw_stop = structural_stop(anchor.price, frozen_atr, rules.pullback_stop_atr_mult, direction)
    geometry_problem = _geometry_problem(zone_low, zone_high, raw_stop, direction)
    if geometry_problem is not None:
        conditions.append(_check("zone_geometry_valid", False, geometry_problem))
        return _reject(
            setup,
            direction,
            "zone_geometry_invalid",
            conditions,
            provenance,
            blocked_reasons=blocked,
            gaps=("zone_geometry_invalid",),
            anchor=anchor,
            atr=frozen_atr,
            atr_bar_index=freeze_index,
            atr_frozen=True,
        )
    protective = conservative_stop(raw_stop, inputs.instrument.tick_size, direction)
    conditions.append(
        _check("zone_geometry_valid", True, "waiting zone and protective boundary are usable")
    )

    # 5) 目标：入场区最不利价格之外最近的可核验结构目标（冻结在候选创建时）。
    target_level = _select_target(
        levels,
        _TARGET_KIND[direction],
        _worst_entry(zone_low, zone_high, direction),
        direction,
        confirmed_upto=anchor.confirmed_at_index,
    )
    target = None if target_level is None else target_level.price

    net_reward, net_risk, rr, screen = _screen_geometry(
        direction=direction,
        zone_low=zone_low,
        zone_high=zone_high,
        protective=protective,
        target=target,
        fee_rate=rules.fee_rate_per_side,
        min_rr=rules.min_net_reward_risk,
    )
    gap_names: tuple[str, ...] = ()
    if target is None:
        gap_names = ("no_verifiable_target",)
        conditions.append(
            _check(
                "target_available",
                False,
                "no confirmed structure target on the trade side; a complete money plan "
                "is withheld instead of back-filling a target",
            )
        )
    else:
        conditions.append(
            _check("target_available", True, "nearest confirmed structure target", observed=target)
        )
    conditions.append(
        _check(
            "net_reward_risk_min",
            None if screen is RRScreen.UNDEFINED_NO_TARGET else screen is RRScreen.PASS,
            "net_reward/net_risk at the worst entry price of the waiting zone",
            observed=rr,
            threshold=rules.min_net_reward_risk,
        )
    )

    geometry = PlanGeometry(
        entry_zone_low=zone_low,
        entry_zone_high=zone_high,
        protective_stop=protective,
        chase_limit=None,
        target=target,
        net_reward=net_reward,
        net_risk=net_risk,
        net_reward_risk=rr,
        rr_screen=screen,
        complete=target is not None,
        gaps=gap_names,
    )

    # 6) 初始筛选不通过的候选不成立（"初始净收益风险筛选"是候选门禁）。
    if screen is RRScreen.FAIL:
        return _reject(
            setup,
            direction,
            "rr_below_threshold",
            conditions,
            provenance,
            blocked_reasons=blocked,
            gaps=gap_names,
            geometry=geometry,
            anchor=anchor,
            atr=frozen_atr,
            atr_bar_index=freeze_index,
            atr_frozen=True,
        )

    # 7) 逐根回放：触碰 → 另一根确认；保护边界先被触及则终止该候选。
    path = _scan_pullback_path(
        bars, anchor.confirmed_at_index, zone_low, zone_high, protective, direction
    )
    conditions.append(
        _check(
            "pullback_zone_touched",
            path.touch_index is not None,
            "full bar range intersects the frozen waiting zone",
            observed=None if path.touch_index is None else Decimal(path.touch_index),
        )
    )
    conditions.append(
        _check(
            "protective_not_touched",
            path.invalidated_by is None,
            f"candidate protective boundary {protective} must not be touched before entry",
            observed=protective,
        )
    )
    confirmation_threshold = zone_high if direction is Direction.LONG else zone_low
    conditions.append(
        _check(
            "confirmation_close_beyond_zone",
            path.trigger_index is not None,
            "another closed bar after the touch must close beyond the far side of the "
            "zone and beyond the previous close",
            observed=path.confirmation_close,
            threshold=confirmation_threshold,
        )
    )

    if path.outcome is not _Outcome.TRIGGERED:
        return SetupEvaluation(
            setup=setup,
            direction=direction,
            state=_STATE_BY_OUTCOME[path.outcome],
            reason=path.reason,
            provenance=provenance,
            conditions=tuple(conditions),
            failed_conditions=_failed(conditions),
            blocked_reasons=blocked,
            gaps=gap_names,
            geometry=geometry,
            anchor=anchor,
            atr=frozen_atr,
            atr_bar_index=freeze_index,
            atr_frozen=True,
            touch_bar_index=path.touch_index,
            path_uncertain=path.path_uncertain,
        )

    # 8) 触发后：冻结追价上限；目标已在确认收盘被吃穿时列为缺口（不反向凑目标）。
    confirmation_close = path.confirmation_close
    chase = None
    if confirmation_close is not None:
        offset = _scale(frozen_atr, rules.chase_limit_atr_mult)
        chase = (
            confirmation_close + offset
            if direction is Direction.LONG
            else confirmation_close - offset
        )
    triggered_geometry = PlanGeometry(
        entry_zone_low=zone_low,
        entry_zone_high=zone_high,
        protective_stop=protective,
        chase_limit=chase,
        target=target,
        net_reward=net_reward,
        net_risk=net_risk,
        net_reward_risk=rr,
        rr_screen=screen,
        complete=target is not None,
        gaps=gap_names,
    )
    if target is not None and confirmation_close is not None:
        reached = (
            confirmation_close >= target
            if direction is Direction.LONG
            else confirmation_close <= target
        )
        if reached:
            triggered_geometry = _append_gap(
                triggered_geometry, "target_already_reached_at_trigger", complete=False
            )
    return SetupEvaluation(
        setup=setup,
        direction=direction,
        state=OpportunityState.TRIGGERED,
        reason="triggered",
        provenance=provenance,
        conditions=tuple(conditions),
        failed_conditions=_failed(conditions),
        blocked_reasons=blocked,
        gaps=triggered_geometry.gaps,
        geometry=triggered_geometry,
        anchor=anchor,
        atr=frozen_atr,
        atr_bar_index=freeze_index,
        atr_frozen=True,
        touch_bar_index=path.touch_index,
        trigger_bar_index=path.trigger_index,
        confirmation_close=confirmation_close,
        path_uncertain=path.path_uncertain,
    )


def _append_gap(geometry: PlanGeometry, gap: str, *, complete: bool) -> PlanGeometry:
    gaps = geometry.gaps if gap in geometry.gaps else (*geometry.gaps, gap)
    return PlanGeometry(
        entry_zone_low=geometry.entry_zone_low,
        entry_zone_high=geometry.entry_zone_high,
        protective_stop=geometry.protective_stop,
        chase_limit=geometry.chase_limit,
        target=geometry.target,
        net_reward=geometry.net_reward,
        net_risk=geometry.net_risk,
        net_reward_risk=geometry.net_reward_risk,
        rr_screen=geometry.rr_screen,
        complete=complete and geometry.target is not None,
        gaps=gaps,
    )


def _provenance(inputs: SetupInputs, bars_used: int, future_bars_ignored: int) -> SetupProvenance:
    return SetupProvenance(
        as_of=inputs.as_of,
        market=inputs.instrument.market,
        instrument_id=inputs.instrument.instrument_id,
        primary_horizon=inputs.profile.primary_horizon,
        bar_interval=inputs.profile.bar_interval,
        profile_version=inputs.profile.profile_version,
        rules_version=SETUP_RULES.rules_version,
        research_only=SETUP_RULES.research_only,
        bars_used=bars_used,
        future_bars_ignored=future_bars_ignored,
    )


# ---------------------------------------------------------------------------
# 规则二：突破复测
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _BreakoutEvent:
    """一次已完成的突破事件及其冻结几何（突破根收盘时全部可知）。"""

    breakout_index: int
    level: StructureLevel
    frozen_atr: Decimal
    buffer: Decimal
    zone_low: Decimal
    zone_high: Decimal
    protective: Decimal
    path: _PathResult


def _crossed(
    close: Decimal, previous_close: Decimal, level_price: Decimal, direction: Direction
) -> bool:
    """越位事实：本根收盘越过结构位，且前一根收盘尚未越过。

    没有"前一根尚未越过"这一步，价格长期位于阻力上方时每根都会成为新突破根，
    复测永远不可能成立——因此它是突破身份的一部分，不是额外过滤。
    """
    if direction is Direction.LONG:
        return close > level_price and previous_close <= level_price
    return close < level_price and previous_close >= level_price


def _find_crossing(
    levels: Sequence[StructureLevel],
    bars: Sequence[Bar],
    start: int,
    direction: Direction,
) -> tuple[int, StructureLevel] | None:
    """按时间顺序找第一根越位 K 线；同根可越位多条结构位时取最近（最高/最低）。"""
    kind = _BREAKOUT_KIND[direction]
    last_index = len(bars) - 1
    for index in range(max(start, 1), last_index + 1):
        close = bars[index].close
        previous_close = bars[index - 1].close
        eligible = [
            level
            for level in levels
            if level.kind is kind
            and level.confirmed_at_index < index
            and _crossed(close, previous_close, level.price, direction)
        ]
        if not eligible:
            continue
        best = (
            max(eligible, key=lambda level: level.price)
            if direction is Direction.LONG
            else min(eligible, key=lambda level: level.price)
        )
        return index, best
    return None


def _scan_breakout_event(
    bars: Sequence[Bar],
    event: _BreakoutEvent,
    direction: Direction,
) -> _PathResult:
    """从突破根之后逐根回放复测 / 确认 / 失效（突破根自身不能充当复测根）。

    判定优先级（单根内）：
    1. 候选保护边界被触及 → 终止（同根又满足复测确认时路径不可知）；
    2. 收盘跌回失效区（复测区远侧之外）→ 突破失败终止；
    3. 与复测区相交且收盘守住缓冲 → 触发（复测根自身即确认根）；
    4. 仅相交未守住 → 记录触碰，继续等下一根。
    """
    touch_index: int | None = None
    last_index = len(bars) - 1
    for index in range(event.breakout_index + 1, last_index + 1):
        bar = bars[index]
        holds = _beyond(bar.close, event.level.price, event.buffer, direction)
        intersects = _intersects(bar, event.zone_low, event.zone_high)
        if _protective_touched(bar, event.protective, direction):
            ambiguous = holds and intersects
            return _PathResult(
                outcome=_Outcome.INVALIDATED,
                reason=(
                    "invalidated_protective_touched_on_confirmation_bar"
                    if ambiguous
                    else "invalidated_protective_touched"
                ),
                touch_index=touch_index,
                path_uncertain=ambiguous,
                end_index=index,
                invalidated_by="protective_stop_touched",
            )
        fell_back = (
            bar.close < event.zone_low
            if direction is Direction.LONG
            else bar.close > event.zone_high
        )
        if fell_back:
            # 收盘跌回失效区 = 突破失败；与保护边界分开报告。
            return _PathResult(
                outcome=_Outcome.INVALIDATED,
                reason="invalidated_fell_back_into_failure_zone",
                touch_index=touch_index,
                end_index=index,
                invalidated_by="failure_zone_close",
            )
        if intersects:
            if touch_index is None:
                touch_index = index
            if holds:
                # 规格「后续K线触及复测区、收盘守住」：同一根既触碰又守住缓冲才算
                # 确认；触碰根收在缓冲内侧时继续等下一根，不把"隔根守住"当确认。
                return _PathResult(
                    outcome=_Outcome.TRIGGERED,
                    reason="triggered",
                    touch_index=touch_index,
                    trigger_index=index,
                    confirmation_close=bar.close,
                    end_index=index,
                )
    if touch_index is not None:
        return _PathResult(
            outcome=_Outcome.ARMED,
            reason="armed_awaiting_retest_close",
            touch_index=touch_index,
            end_index=last_index,
        )
    return _PathResult(
        outcome=_Outcome.ARMED,
        reason="armed_awaiting_retest",
        end_index=last_index,
    )


def _watched_level(
    levels: Sequence[StructureLevel],
    bars: Sequence[Bar],
    direction: Direction,
    atr: Decimal | None,
) -> StructureLevel | None:
    """尚未完成有效突破的观察基准：最近一条仍未被"结构位 ± 缓冲"越过的确认结构位。

    判定用缓冲而不是裸结构位：收盘刚越过结构位但还没越过 0.10*ATR 时，该结构位
    仍是观察对象（等它收盘越过缓冲），不能被误判成"已经落在价格后方"。
    ATR 不可用时退回裸结构位比较（此时也不会产生突破候选）。
    """
    kind = _BREAKOUT_KIND[direction]
    close = bars[-1].close
    buffer = None if atr is None else _scale(atr, SETUP_RULES.breakout_buffer_atr_mult)
    candidates: list[StructureLevel] = []
    for level in levels:
        if level.kind is not kind:
            continue
        if buffer is None:
            watchable = (
                close <= level.price if direction is Direction.LONG else close >= level.price
            )
        else:
            watchable = not _beyond(close, level.price, buffer, direction)
        if watchable:
            candidates.append(level)
    if not candidates:
        return None
    return min(candidates, key=lambda level: (abs(level.price - close), level.confirmed_at_index))


def evaluate_breakout_retest(
    inputs: SetupInputs, direction: Direction = Direction.LONG
) -> SetupEvaluation:
    """规则二：突破复测在 as_of 的状态判定（纯函数；不产生订单或数量）。"""
    setup = SetupType.BREAKOUT_RETEST
    bars, atr, ignored = inputs.usable_window()
    provenance = _provenance(inputs, len(bars), ignored)
    gate = _guard_common(inputs, direction, bars)
    if gate.failure is not None:
        return _rejected_by_gate(setup, direction, gate, provenance)
    conditions: list[ConditionCheck] = list(gate.conditions)
    blocked = gate.blocked_reasons
    rules = SETUP_RULES
    levels = _known_levels(inputs.structure, len(bars) - 1)
    kind = _BREAKOUT_KIND[direction]
    opposite = LevelKind.SUPPORT if kind is LevelKind.RESISTANCE else LevelKind.RESISTANCE
    same_kind = tuple(level for level in levels if level.kind is kind)

    # 1) 结构前提：存在方向对应角色的已确认结构位（不可用反向角色顶替）。
    level_name = (
        "confirmed_resistance_available"
        if direction is Direction.LONG
        else "confirmed_support_available"
    )
    if not same_kind:
        has_opposite = any(level.kind is opposite for level in levels)
        conditions.append(
            _check(
                level_name,
                False,
                (
                    f"only confirmed {opposite.value} levels exist; a {kind.value} level is "
                    "required as the breakout base for this direction"
                )
                if has_opposite
                else f"no confirmed {kind.value} level within the as_of window",
            )
        )
        reason = "structure_conflict" if has_opposite else f"no_{level_name}"
        return _reject(setup, direction, reason, conditions, provenance, blocked_reasons=blocked)
    conditions.append(_check(level_name, True, f"{len(same_kind)} confirmed {kind.value} level(s)"))

    # 2) 按时间顺序找突破事件（越位 + 越过缓冲），ATR 冻结在突破根之前最后完整根。
    events: list[_BreakoutEvent] = []
    atr_blocked = 0
    cursor = 1
    while cursor <= len(bars) - 1:
        found = _find_crossing(levels, bars, cursor, direction)
        if found is None:
            break
        index, level = found
        freeze_index = index - 1
        frozen_atr = atr[freeze_index]
        if frozen_atr is None or frozen_atr <= 0:
            atr_blocked += 1
            cursor = index + 1
            continue
        buffer = _scale(frozen_atr, rules.breakout_buffer_atr_mult)
        if not _beyond(bars[index].close, level.price, buffer, direction):
            cursor = index + 1
            continue
        zone_half = _scale(frozen_atr, rules.retest_zone_atr_mult)
        event = _BreakoutEvent(
            breakout_index=index,
            level=level,
            frozen_atr=frozen_atr,
            buffer=buffer,
            zone_low=level.price - zone_half,
            zone_high=level.price + zone_half,
            protective=conservative_stop(
                structural_stop(level.price, frozen_atr, rules.retest_stop_atr_mult, direction),
                inputs.instrument.tick_size,
                direction,
            ),
            path=_PathResult(outcome=_Outcome.WATCHING, reason="pending", end_index=index),
        )
        path = _scan_breakout_event(bars, event, direction)
        events.append(
            _BreakoutEvent(
                breakout_index=event.breakout_index,
                level=event.level,
                frozen_atr=event.frozen_atr,
                buffer=event.buffer,
                zone_low=event.zone_low,
                zone_high=event.zone_high,
                protective=event.protective,
                path=path,
            )
        )
        if path.outcome is _Outcome.TRIGGERED:
            break
        cursor = path.end_index + 1

    if not events:
        return _evaluate_breakout_watching(
            inputs, direction, bars, atr, levels, conditions, provenance, blocked, atr_blocked
        )

    event = events[-1]
    level = event.level
    frozen_atr = event.frozen_atr
    conditions.append(
        _check(
            "breakout_close_beyond_buffer",
            True,
            f"close broke confirmed {level.kind.value} {level.price} by more than the "
            "frozen ATR buffer",
            observed=bars[event.breakout_index].close,
            threshold=level.price
            + (event.buffer if direction is Direction.LONG else -event.buffer),
        )
    )
    conditions.append(
        _check(
            "atr_available",
            True,
            f"frozen atr from bar {event.breakout_index - 1} (before the breakout bar)",
            observed=frozen_atr,
        )
    )

    # 3) 复测区 / 保护边界 / 目标 / 筛选（全部冻结在突破根收盘）。
    target_level = _select_target(
        levels,
        _TARGET_KIND[direction],
        _worst_entry(event.zone_low, event.zone_high, direction),
        direction,
        confirmed_upto=event.breakout_index - 1,
    )
    target = None if target_level is None else target_level.price
    net_reward, net_risk, rr, screen = _screen_geometry(
        direction=direction,
        zone_low=event.zone_low,
        zone_high=event.zone_high,
        protective=event.protective,
        target=target,
        fee_rate=rules.fee_rate_per_side,
        min_rr=rules.min_net_reward_risk,
    )
    gap_names: tuple[str, ...] = ()
    if target is None:
        gap_names = ("no_verifiable_target",)
        conditions.append(
            _check(
                "target_available",
                False,
                "no confirmed structure target beyond the retest zone (e.g. at new highs); "
                "a complete money plan is withheld instead of back-filling a target",
            )
        )
    else:
        conditions.append(
            _check("target_available", True, "nearest confirmed structure target", observed=target)
        )
    conditions.append(
        _check(
            "net_reward_risk_min",
            None if screen is RRScreen.UNDEFINED_NO_TARGET else screen is RRScreen.PASS,
            "net_reward/net_risk at the worst entry price of the retest zone",
            observed=rr,
            threshold=rules.min_net_reward_risk,
        )
    )
    conditions.append(
        _check(
            "retest_bar_after_breakout",
            event.path.touch_index is not None,
            "another closed bar after the breakout must intersect the retest zone "
            "(the breakout bar itself cannot be the retest bar)",
            observed=(None if event.path.touch_index is None else Decimal(event.path.touch_index)),
        )
    )
    conditions.append(
        _check(
            "protective_not_touched",
            event.path.invalidated_by is None,
            f"candidate protective boundary {event.protective} must not be touched before entry",
            observed=event.protective,
        )
    )
    conditions.append(
        _check(
            "retest_close_holds_buffer",
            event.path.trigger_index is not None,
            "the retest bar must close beyond the level plus the breakout buffer",
            observed=event.path.confirmation_close,
            threshold=level.price
            + (event.buffer if direction is Direction.LONG else -event.buffer),
        )
    )

    geometry = PlanGeometry(
        entry_zone_low=event.zone_low,
        entry_zone_high=event.zone_high,
        protective_stop=event.protective,
        chase_limit=None,
        target=target,
        net_reward=net_reward,
        net_risk=net_risk,
        net_reward_risk=rr,
        rr_screen=screen,
        complete=target is not None,
        gaps=gap_names,
    )

    # 4) 初始筛选不通过的候选不成立（与规则一同口径）。
    if screen is RRScreen.FAIL:
        return _reject(
            setup,
            direction,
            "rr_below_threshold",
            conditions,
            provenance,
            blocked_reasons=blocked,
            gaps=gap_names,
            geometry=geometry,
            anchor=level,
            atr=frozen_atr,
            atr_bar_index=event.breakout_index - 1,
            atr_frozen=True,
        )

    if event.path.outcome is not _Outcome.TRIGGERED:
        return SetupEvaluation(
            setup=setup,
            direction=direction,
            state=_STATE_BY_OUTCOME[event.path.outcome],
            reason=event.path.reason,
            provenance=provenance,
            conditions=tuple(conditions),
            failed_conditions=_failed(conditions),
            blocked_reasons=blocked,
            gaps=gap_names,
            geometry=geometry,
            anchor=level,
            atr=frozen_atr,
            atr_bar_index=event.breakout_index - 1,
            atr_frozen=True,
            touch_bar_index=event.path.touch_index,
            path_uncertain=event.path.path_uncertain,
        )

    # 5) 触发后：冻结追价上限；目标已在复测收盘被吃穿时列为缺口。
    confirmation_close = event.path.confirmation_close
    chase = None
    if confirmation_close is not None:
        offset = _scale(frozen_atr, rules.chase_limit_atr_mult)
        chase = (
            confirmation_close + offset
            if direction is Direction.LONG
            else confirmation_close - offset
        )
    triggered_geometry = PlanGeometry(
        entry_zone_low=event.zone_low,
        entry_zone_high=event.zone_high,
        protective_stop=event.protective,
        chase_limit=chase,
        target=target,
        net_reward=net_reward,
        net_risk=net_risk,
        net_reward_risk=rr,
        rr_screen=screen,
        complete=target is not None,
        gaps=gap_names,
    )
    if target is not None and confirmation_close is not None:
        reached = (
            confirmation_close >= target
            if direction is Direction.LONG
            else confirmation_close <= target
        )
        if reached:
            triggered_geometry = _append_gap(
                triggered_geometry, "target_already_reached_at_trigger", complete=False
            )
    return SetupEvaluation(
        setup=setup,
        direction=direction,
        state=OpportunityState.TRIGGERED,
        reason="triggered",
        provenance=provenance,
        conditions=tuple(conditions),
        failed_conditions=_failed(conditions),
        blocked_reasons=blocked,
        gaps=triggered_geometry.gaps,
        geometry=triggered_geometry,
        anchor=level,
        atr=frozen_atr,
        atr_bar_index=event.breakout_index - 1,
        atr_frozen=True,
        touch_bar_index=event.path.touch_index,
        trigger_bar_index=event.path.trigger_index,
        confirmation_close=confirmation_close,
        path_uncertain=event.path.path_uncertain,
    )


def _evaluate_breakout_watching(
    inputs: SetupInputs,
    direction: Direction,
    bars: Sequence[Bar],
    atr: Sequence[Decimal | None],
    levels: Sequence[StructureLevel],
    conditions: list[ConditionCheck],
    provenance: SetupProvenance,
    blocked: tuple[str, ...],
    atr_blocked: int,
) -> SetupEvaluation:
    """没有突破事件：要么 ATR 全线不可用（必要条件缺失），要么还在等待突破。"""
    setup = SetupType.BREAKOUT_RETEST
    if atr_blocked:
        conditions.append(
            _check(
                "atr_available",
                False,
                "ATR at every breakout freeze bar is missing or <= 0",
            )
        )
        return _reject(
            setup,
            direction,
            "atr_unavailable",
            conditions,
            provenance,
            blocked_reasons=blocked,
            gaps=("atr_unavailable",),
        )
    watched = _watched_level(levels, bars, direction, atr[-1])
    if watched is None:
        conditions.append(
            _check(
                "breakout_level_watchable",
                False,
                "every confirmed level of the required role is already behind the price; "
                "no breakout base is left to watch",
            )
        )
        return _reject(
            setup,
            direction,
            "no_watched_level",
            conditions,
            provenance,
            blocked_reasons=blocked,
            gaps=("no_watched_level",),
        )
    provisional = atr[-1]
    usable = provisional is not None and provisional > 0
    buffer = _scale(provisional, SETUP_RULES.breakout_buffer_atr_mult) if usable else None
    conditions.append(
        _check(
            "breakout_close_beyond_buffer",
            False,
            "waiting for a close beyond the confirmed level plus the breakout buffer",
            observed=bars[-1].close,
            threshold=(
                None
                if buffer is None
                else watched.price + (buffer if direction is Direction.LONG else -buffer)
            ),
        )
    )
    conditions.append(
        _check(
            "atr_available",
            None if usable else False,
            "provisional ATR at the last complete bar (not frozen: no breakout bar yet)",
            observed=None if provisional is None else provisional,
        )
    )
    # 突破尚未发生：只给出"观察中的基准位"，不虚构入场区/止损（未冻结即不存在）。
    geometry = PlanGeometry(
        chase_limit=None,
        target=None,
        rr_screen=RRScreen.PENDING,
        complete=False,
        gaps=("breakout_not_confirmed",),
    )
    return SetupEvaluation(
        setup=setup,
        direction=direction,
        state=OpportunityState.WATCHING,
        reason="awaiting_breakout",
        provenance=provenance,
        conditions=tuple(conditions),
        failed_conditions=_failed(conditions),
        blocked_reasons=blocked,
        gaps=("breakout_not_confirmed",),
        geometry=geometry,
        anchor=watched,
        atr=provisional if usable else None,
        atr_bar_index=len(bars) - 1 if usable else None,
        atr_frozen=False,
    )


# ---------------------------------------------------------------------------
# 公共入口
# ---------------------------------------------------------------------------


def evaluate_setups(inputs: SetupInputs) -> tuple[SetupEvaluation, ...]:
    """两规则 × 多空在 as_of 的完整判定（稳定顺序见 ``SETUP_ORDER``）。

    G-O01 真值表用这个入口：每个组合都能独立核对前置条件、路径状态与几何。
    """
    return tuple(
        evaluate_trend_pullback(inputs, direction)
        if setup is SetupType.TREND_PULLBACK
        else evaluate_breakout_retest(inputs, direction)
        for setup, direction in SETUP_ORDER
    )


def to_opportunity(
    evaluation: SetupEvaluation,
    *,
    opportunity_id: str,
    episode_id: str,
    expires_at: datetime | None = None,
) -> Opportunity | None:
    """把产生机会的判定映射为 contract-v1 ``Opportunity``（未产生机会时返回 None）。

    只搬运已冻结字段并标注 ``research_only``/``rules_version``；不生成 Plan/数量/
    预算，也不把 ``blocked_reasons`` 混进 ``invalidation``（合同 §2 硬性语义）。
    """
    if evaluation.state is None:
        return None
    if not opportunity_id or not episode_id:
        raise ValueError("opportunity_id and episode_id must not be empty")
    geometry = evaluation.geometry
    trigger: dict[str, Decimal | str | None] = {
        "rules_version": SETUP_RULES_VERSION,
        "research_only": "true",
        "rr_screen": None if geometry is None else geometry.rr_screen.value,
    }
    invalidation: dict[str, Decimal | str | None] = {
        "rules_version": SETUP_RULES_VERSION,
        "reference_level": None if evaluation.anchor is None else evaluation.anchor.price,
    }
    if geometry is not None:
        trigger["entry_zone_low"] = geometry.entry_zone_low
        trigger["entry_zone_high"] = geometry.entry_zone_high
        trigger["chase_limit"] = geometry.chase_limit
        trigger["target"] = geometry.target
        invalidation["protective_stop"] = geometry.protective_stop
    if evaluation.atr is not None:
        invalidation["atr"] = evaluation.atr
    if evaluation.touch_bar_index is not None:
        trigger["touch_bar_index"] = str(evaluation.touch_bar_index)
    if evaluation.trigger_bar_index is not None:
        trigger["trigger_bar_index"] = str(evaluation.trigger_bar_index)
    if evaluation.confirmation_close is not None:
        trigger["confirmation_close"] = evaluation.confirmation_close
    return Opportunity(
        opportunity_id=opportunity_id,
        episode_id=episode_id,
        market=evaluation.provenance.market,
        primary_horizon=evaluation.provenance.primary_horizon,
        direction=evaluation.direction,
        setup=evaluation.setup,
        state=evaluation.state,
        trigger=trigger,
        invalidation=invalidation,
        expires_at=expires_at,
        blocked_reasons=list(evaluation.blocked_reasons),
    )
