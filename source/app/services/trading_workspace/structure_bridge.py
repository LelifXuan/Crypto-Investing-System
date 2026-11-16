"""交易工作区因果结构桥（W2-A2 / P02.2：A03 因果结构与关键位接线）。

依据 docs/trading-workspace-algorithm-spec-20261111.md §6（A03）与
docs/trading-workspace-acceptance-matrix-20261111.md G-A03。

本模块只做一件事：把**既有因果摆动链路已经产出的确认事实**翻译成 ``setups`` 需要的
``StructureContext``（已确认趋势结论 + 已确认结构位集合）。它**不重算摆动**：
ATR14 + 左右 2 根分形、候选项冻结阈值、逐层（local/intermediate/major）确认时钟全部
来自 ``app.services.research_swing`` 的 ``ResearchSwingFrame``（算法合同 §6 首句
「优先扩展此链路；不另写一套只供新页面使用的摆动识别」）。本模块不读库、不写库、
不取数、不调用网络、不生成方向票。

一、桥接口径（摆动事实 → 结构字段）
--------------------------------
- ``SwingLayer(degree).anchors`` → 候选集合。**只有已确认锚点**；
  ``layer.candidate``（候选尾端）一律不进集合（G-A03：候选点不是结构位）。
- ``SwingAnchor.point.kind == "low"`` → ``LevelKind.SUPPORT``：
  已确认摆动低点 = 支撑（HL / LL / EL / first_low 都可能）。
- ``SwingAnchor.point.kind == "high"`` → ``LevelKind.RESISTANCE``：
  已确认摆动高点 = 阻力（HH / LH / EH / first_high）。
- ``SwingAnchor.point.price`` → ``StructureLevel.price``：
  精确 Decimal，不做 float 投影、不做 tick 取整。
- ``SwingAnchor.point.open_ms`` 所在 K 线 → ``StructureLevel.bar_index``：
  按调用方 K 线序列中的**位置**定位（见二），不是时间戳反推。
- ``SwingAnchor.confirmed_close_ms`` 所在 K 线 → ``StructureLevel.confirmed_at_index``：
  确认时钟来自确认事实本身，**不是"现在"**。
- ``SwingAnchor.relation`` → ``StructureLevel.label``：
  ``f"{degree}:{relation}"``，保留 HH/HL/LH/LL/EH/EL 关系码。
- ``SwingAnchor.confirmed_close_ms`` 与 ``as_of`` 比较 → 未来数据门禁：
  晚于可用窗口的确认一律丢弃并留痕（``DroppedAnchor``）。

二、K 线定位口径（为什么不能只做算术）
------------------------------------
``ResearchSwingFrame`` 只给 epoch 毫秒；``setups.SetupInputs`` 要的是调用方序列里的
0-based 位置。两者一旦错位，``confirmed_at_index`` 就会指向错误的收盘价，``setups``
的"确认当时价格位于结构位正确一侧"判定随之失效。因此：

- 调用方用 ``bar_time_basis`` 声明 ``Bar.closed_at`` 的语义：``"close"`` 收盘时刻、
  ``"open"`` 开盘时刻（``service.build_bars`` 在缺 ``closed_at`` 时的回退口径），
  默认 ``"auto"`` 按首根相对帧起点的偏移**确定性地**判定（``0`` = open、
  ``duration`` = close）。三种都收敛成**真实收盘时刻**再比较，不隐式猜"差一根"。
- 每根 bar 的真实收盘时刻必须落在摆动帧的同一时间栅格上
  （``(close_ms - frame.origin_open_ms) % duration_ms == 0``），否则抛
  ``bar_grid_mismatch``——周期不同的序列不能"看起来像"而错位。
- 锚点位置用 ``ts_open + duration == 真实收盘时刻`` **精确查表**得到，不靠
  ``(open_ms - origin) // duration`` 反推；序列有缺口时宁可丢弃并记录
  ``anchor_bar_missing``，也不把结构位挂到错误的 K 线上。

三、趋势判定（算法合同 §6 第二、三条）
------------------------------------
只使用**同层**最近两个高点、最近两个低点（``relation`` 由摆动链路记录并被
``SwingLayer`` 的 ``swing_anchor_comparison_invalid`` 校验；桥接在保留集合内按同一
比较式复核，锚点被排除后不会把两个不相邻极值当成一对）：

- ``HH + HL`` → ``up``（高点抬高、低点抬高，两者必须同时成立）；
- ``LH + LL`` → ``down``（镜像）；
- 一侧等高（``EH`` / ``EL``）或两侧关系分叉（``HH+LL`` 扩张、``LH+HL`` 收敛）
  → ``mixed``（过渡），**不是**震荡结论；
- 同层已确认高点或低点不足两个 → ``unknown``（数据不足），**不是**震荡结论。

其中 ``mixed`` / ``unknown`` 只表示"不能确认方向"，绝不写成"震荡"。区间是独立
输出（见四），只有真实存在水平上下沿与触点时才会出现。

角色配对（"方向与角色错配"）：支撑必须位于阻力下方。若最近一个已确认低点价格
不低于最近一个已确认高点，方向结论降级为 ``mixed`` 并给出
``role_conflict_support_not_below_resistance``；本模块**从不交换**多空角色
（不会为了凑出 up 把高点当支撑）。这一点对 ``setups`` 是硬前提：``setups`` 会拿
``SUPPORT`` 当多头锚点、``RESISTANCE`` 当多头目标。

该分支的**可达性**要说清楚：摆动链路的锚点天然高低交替，而且一个低点只有被更高的
反弹确认后才会成为锚点，所以完整锚点序列里"最近低点 ≥ 最近高点"实际不会出现；
它能出现的唯一路径是某些中间锚点被排除（调用方序列缺根等），使保留集合里的"最近
低点/最近高点"跨越了原始交替结构。因此这条判定是**防御性门禁**，不是日常输出分支；
测试用显式 ``ConfirmedAnchorRecord`` 覆盖它，另有测试钉住"完整摆动帧上不出现该分支"。

四、区间识别（算法合同 §6 第三条「不把所有非趋势都归为震荡」）
----------------------------------------------------------
区间必须是**可核验的现有候选**：取同层已确认锚点末尾的 ``2k`` 个（k = 2/3/4），
要求上下沿各自成水平边：

- 上沿 = k 个已确认高点的均值，下沿 = k 个已确认低点的均值，上沿必须高于下沿；
- 边平坦度：``max(|high-上沿|, |low-下沿|, |首末漂移|) / (上沿-下沿) <= 20%``
  （漂移项用于拒绝"上下沿一起倾斜"的上升/下降通道被误报成箱体）；
- 宽度 ``(上沿-下沿)/中值`` 落在 ``[0.2%, 40%]``（候选参数，非校准值）；
- 提供触点（上下沿各自的已确认锚点及 K 线位置）与时间范围
  （``first_bar_index``/``last_bar_index``/``span_bars``）。

最多输出一个（偏差最小者，同位取跨度更大者）。没有任何候选满足 = 没有区间，
不返回"默认震荡"。``status`` 恒为 ``confirmed_anchor_candidate``：输入锚点已确认，
但"这是区间"仍是研究候选、不是已校准形态（G-A03 只证明因果性，不证明形态优势）。

五、未来数据防护（G-A03「已确认锚点的历史改写 0 次」）
--------------------------------------------------
- ``as_of`` 为唯一可用边界：真实收盘时刻 ``> as_of`` 的 K 线不进可用窗口
  （``future_bars_ignored`` 如实计数）；``anchor.confirmed_close_ms > as_of``
  的确认一律丢弃（``dropped`` 留痕，原因码 ``confirmation_after_as_of``）。
- 允许 ``as_of`` 早于 ``frame.as_of``：正是「较晚重建的帧按历史 as_of 裁剪」这一
  用法让 G-A03 的比较成立（摆动链路的已确认锚点不可改写、确认时钟单调）。
- 趋势与区间都只从**裁剪后**的锚点计算，因此历史 ``as_of`` 的结论不受后续追加影响；
- 确认时钟严格单调（``SwingLayer`` 已校验），所以"晚于 as_of"的丢弃必然只能落在
  锚点序列尾部；若实际不是尾部（帧被手工构造破坏），抛
  ``anchor_confirmation_not_monotonic`` 而不是悄悄产出一个半套结构；
- ``fingerprint()`` 只对 as_of 时点的结构结论（趋势、结构位、区间）做 sha256；
  排除 ``frame_id`` / ``frame_as_of`` / ``future_bars_ignored`` 等重建元数据，
  以及 ``dropped``——它记录"本轮输入里哪些锚点被排除"，尾部内容取决于调用方给了
  多少未来 K 线（截断序列根本看不到那些锚点），属审计留痕而非结构结论。把它算进
  指纹会让"截断重建"与"全量重建后裁剪"必然不同，那正是 G-A03 要禁止的假差异。
  因此两者必须逐位相同（见 ``_business_payload`` 注释）。

六、本模块不做的事
----------------
价格越位 / 收盘突破 / 后续复测（属 A03 的独立输出，由 ``setups`` 用结构位自行判定）、
结构失效的所属级别收盘条件、AVWAP 锚点（A04）、动量背离（A05）、机会状态机
（P03）、预算与数量（P04）。也不把本地结构写入任何发布快照——P02.2 只交付纯函数桥。
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from enum import Enum
from hashlib import sha256

from app.schemas.research_swing import ResearchSwingFrame, SwingAnchor, SwingLayer
from app.services.trading_workspace.setups import (
    Bar,
    LevelKind,
    StructureContext,
    StructureLevel,
    StructureTrend,
)

__all__ = [
    "BAR_TIME_BASES",
    "BRIDGE_PARAMETERS",
    "DEGREES",
    "STRUCTURE_BRIDGE_VERSION",
    "WORKING_PRECISION",
    "BridgeParameters",
    "ConfirmedAnchorRecord",
    "DropReason",
    "DroppedAnchor",
    "RangeStatus",
    "StructureBridgeError",
    "StructureBridgeResult",
    "StructureRange",
    "TrendEvidence",
    "build_structure_bridge",
    "build_structure_context",
]

#: 桥接口径版本：改变"哪些摆动事实映射到哪些结构字段"或区间候选参数必须发新版本号。
STRUCTURE_BRIDGE_VERSION = "trading-workspace-structure-bridge-v1"

#: 摆动链路固定三层（``SwingRules.strength_atr_multiples`` = 1/2/4 ATR）。
DEGREES: tuple[str, ...] = ("local", "intermediate", "major")

#: 与 features.py / setups.py 同口径计算精度：50 位有效数字 + ROUND_HALF_EVEN。
WORKING_PRECISION = 50


class StructureBridgeError(ValueError):
    """桥接**契约**违反（调用方输入错、帧结构不自洽）。

    数据层面的合法排除（晚确认、K 线缺失、价格不匹配）不抛异常，而是进
    ``StructureBridgeResult.dropped``：它们是可审计的正常分支，不是崩溃。
    """

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


class DropReason(str, Enum):
    """锚点未进入结构位集合的原因码（稳定字符串，可回放/可统计）。"""

    #: 确认时间晚于本次可用窗口（未来数据门禁的主要分支）。
    CONFIRMATION_AFTER_AS_OF = "confirmation_after_as_of"
    #: 锚点自身 K 线收盘已晚于 as_of（确认必然更晚，提前拦下更易解释）。
    ANCHOR_BAR_AFTER_AS_OF = "anchor_bar_after_as_of"
    #: 调用方序列里没有锚点所在 K 线（序列更短，或中间缺根）。
    ANCHOR_BAR_MISSING = "anchor_bar_missing"
    #: 调用方序列里没有确认根（确认发生在序列之外）。
    CONFIRMATION_BAR_MISSING = "confirmation_bar_missing"
    #: 锚点价格与该 K 线的 high/low 不一致：不是同一来源序列，拒绝挂位。
    ANCHOR_PRICE_MISMATCH = "anchor_price_mismatch"
    #: 确认根位置不在锚点根之后（帧被破坏时的自洽性兜底）。
    CONFIRMATION_BEFORE_ANCHOR = "confirmation_before_anchor"


class RangeStatus(str, Enum):
    """区间结论的等级：输入锚点已确认，但"这是区间"仍是研究候选。"""

    CONFIRMED_ANCHOR_CANDIDATE = "confirmed_anchor_candidate"


@dataclass(frozen=True, slots=True)
class BridgeParameters:
    """区间候选参数（research_only：试验起点，不是已校准形态阈值）。

    集中为常量并整体版本化；调参必须发新的 ``STRUCTURE_BRIDGE_VERSION``，
    旧版本结果保留可回放（与 ``SETUP_RULES`` 同口径）。
    """

    #: 上下沿各自允许的候选触点数（k）：末 2k 个已确认锚点 = k 个高点 + k 个低点。
    range_touch_candidates: tuple[int, ...] = (2, 3, 4)
    #: 边平坦度上限：最大偏差（含首末漂移）相对带宽的比例。
    range_edge_tolerance_ratio: Decimal = Decimal("0.20")
    #: 带宽相对中值的允许区间：过窄不算区间，过宽只是"没有结构"。
    range_min_width_ratio: Decimal = Decimal("0.002")
    range_max_width_ratio: Decimal = Decimal("0.40")
    #: 试验性参数标记（G-V04：pytest 通过不等于形态优势）。
    research_only: bool = True
    version: str = STRUCTURE_BRIDGE_VERSION

    def __post_init__(self) -> None:
        touches = tuple(self.range_touch_candidates)
        object.__setattr__(self, "range_touch_candidates", touches)
        if not touches or any(
            isinstance(item, bool) or not isinstance(item, int) or item < 2 for item in touches
        ):
            raise ValueError("range_touch_candidates must be ints >= 2")
        if len(set(touches)) != len(touches):
            raise ValueError("range_touch_candidates must be unique")
        for name in (
            "range_edge_tolerance_ratio",
            "range_min_width_ratio",
            "range_max_width_ratio",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, Decimal):
                raise TypeError(f"{name} must be Decimal (float is forbidden)")
            if not value.is_finite() or value <= 0:
                raise ValueError(f"{name} must be finite and > 0, got {value!r}")
        if self.range_min_width_ratio >= self.range_max_width_ratio:
            raise ValueError("range_min_width_ratio must be below range_max_width_ratio")
        if not self.version:
            raise ValueError("version must not be empty")

    def as_metadata(self) -> dict[str, str]:
        """稳定字符串化参数表（发布/回放登记用；Decimal 不落 float）。"""
        return {
            "version": self.version,
            "research_only": "true" if self.research_only else "false",
            "range.touch_candidates": ",".join(str(item) for item in self.range_touch_candidates),
            "range.edge_tolerance_ratio": str(self.range_edge_tolerance_ratio),
            "range.min_width_ratio": str(self.range_min_width_ratio),
            "range.max_width_ratio": str(self.range_max_width_ratio),
        }


#: 全模块唯一参数实例；消费方只读（frozen dataclass）。
BRIDGE_PARAMETERS = BridgeParameters()


# ---------------------------------------------------------------------------
# 精确数值与身份小工具
# ---------------------------------------------------------------------------


def _decimal_text(value: Decimal) -> str:
    """规范化 Decimal 文本（``100``/``100.0``/``1E+2`` 视为同一数值）。

    与 ``research_swing._decimal_text`` 同口径：先 ``format(value, "f")`` 得到非指数
    形式，再去掉小数尾零。不能用 ``Decimal.normalize()``——它受调用方精度上下文
    影响，恶意 context 下会截断。
    """
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _digest(payload: object) -> str:
    return sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


def _to_ms(value: datetime) -> int:
    """UTC aware datetime → epoch 毫秒（与 ``research_swing._milliseconds`` 同式）。"""
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    elapsed = value - epoch
    return (elapsed.days * 86400 + elapsed.seconds) * 1000 + elapsed.microseconds // 1000


def _require_utc(name: str, value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError(f"{name} must be datetime, got {type(value).__name__}")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be UTC-aware (naive time is rejected)")
    return value.astimezone(timezone.utc)


def _scale(numerator: Decimal, denominator: Decimal) -> Decimal:
    """工作精度内的精确除法（两者同输入 → 同输出，指纹可复现）。"""
    with localcontext() as ctx:
        ctx.prec = WORKING_PRECISION
        ctx.rounding = ROUND_HALF_EVEN
        return numerator / denominator


def _mean(values: Sequence[Decimal]) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = WORKING_PRECISION
        ctx.rounding = ROUND_HALF_EVEN
        return sum(values, Decimal(0)) / len(values)


# ---------------------------------------------------------------------------
# 输出结构
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ConfirmedAnchorRecord:
    """一个**已确认**摆动锚点及其在调用方 K 线序列中的位置。

    保留 ``anchor_id`` 与 ``reversal_threshold`` 是为了让下游（A04 AVWAP 锚点、
    复盘归因）能指回摆动链路里的原始事实，而不必从价格反猜。
    """

    anchor_id: str
    degree: str
    kind: str
    relation: str
    price: Decimal
    bar_index: int
    confirmed_at_index: int
    open_ms: int
    confirmed_close_ms: int
    reversal_threshold: Decimal
    level: StructureLevel

    @property
    def is_high(self) -> bool:
        return self.kind == "high"


@dataclass(frozen=True, slots=True)
class DroppedAnchor:
    """未进入结构位集合的已确认锚点（可审计的排除记录）。"""

    anchor_id: str
    degree: str
    kind: str
    price: Decimal
    open_ms: int
    confirmed_close_ms: int
    reason: DropReason

    def as_dict(self) -> dict[str, str]:
        return {
            "anchor_id": self.anchor_id,
            "degree": self.degree,
            "kind": self.kind,
            "price": _decimal_text(self.price),
            "open_ms": str(self.open_ms),
            "confirmed_close_ms": str(self.confirmed_close_ms),
            "reason": self.reason.value,
        }


@dataclass(frozen=True, slots=True)
class TrendEvidence:
    """趋势结论的完整证据（不是方向票；reason 是机器可读的判定分支）。

    ``relation_source`` 记录关系码来源：``retained_anchor_prices`` 表示重算结果与
    摆动链路记录的关系码一致（正常路径）；``recomputed_after_drop`` 表示有中间
    锚点被排除、比较对象只能在保留集合内取，此时关系码是重算值。
    """

    trend: StructureTrend
    reason: str
    confirmed_highs: int
    confirmed_lows: int
    high_relation: str | None = None
    low_relation: str | None = None
    last_high: ConfirmedAnchorRecord | None = None
    last_low: ConfirmedAnchorRecord | None = None
    detail: str = ""
    relation_source: str = "retained_anchor_prices"

    def as_dict(self) -> dict[str, object]:
        return {
            "trend": self.trend.value,
            "reason": self.reason,
            "confirmed_highs": self.confirmed_highs,
            "confirmed_lows": self.confirmed_lows,
            "high_relation": self.high_relation,
            "low_relation": self.low_relation,
            "last_high_price": (
                None if self.last_high is None else _decimal_text(self.last_high.price)
            ),
            "last_low_price": None if self.last_low is None else _decimal_text(self.last_low.price),
            "relation_source": self.relation_source,
            "detail": self.detail,
        }


@dataclass(frozen=True, slots=True)
class StructureRange:
    """由已确认锚点核验出的水平区间候选（上下沿 + 触点 + 时间范围）。

    ``lower_edge``/``upper_edge`` 是触点价格的均值，不是画线后的近似值；触点列表
    保留每个已确认锚点（含 ``bar_index`` 与确认时钟），供"区间是否仍有效"复核。
    """

    status: RangeStatus
    degree: str
    lower_edge: Decimal
    upper_edge: Decimal
    lower_touches: tuple[ConfirmedAnchorRecord, ...]
    upper_touches: tuple[ConfirmedAnchorRecord, ...]
    width: Decimal
    width_ratio: Decimal
    deviation_ratio: Decimal
    edge_tolerance_ratio: Decimal
    first_bar_index: int
    last_bar_index: int
    confirmed_at_index: int

    @property
    def touches_per_edge(self) -> int:
        return len(self.upper_touches)

    @property
    def span_bars(self) -> int:
        return self.last_bar_index - self.first_bar_index + 1

    def as_dict(self) -> dict[str, object]:
        return {
            "status": self.status.value,
            "degree": self.degree,
            "lower_edge": _decimal_text(self.lower_edge),
            "upper_edge": _decimal_text(self.upper_edge),
            "width": _decimal_text(self.width),
            "width_ratio": _decimal_text(self.width_ratio),
            "deviation_ratio": _decimal_text(self.deviation_ratio),
            "edge_tolerance_ratio": _decimal_text(self.edge_tolerance_ratio),
            "touches_per_edge": str(self.touches_per_edge),
            "lower_touch_bar_indices": [str(item.bar_index) for item in self.lower_touches],
            "upper_touch_bar_indices": [str(item.bar_index) for item in self.upper_touches],
            "lower_anchor_ids": [item.anchor_id for item in self.lower_touches],
            "upper_anchor_ids": [item.anchor_id for item in self.upper_touches],
            "first_bar_index": str(self.first_bar_index),
            "last_bar_index": str(self.last_bar_index),
            "span_bars": str(self.span_bars),
            "confirmed_at_index": str(self.confirmed_at_index),
        }


@dataclass(frozen=True, slots=True)
class StructureBridgeResult:
    """一次桥接的完整产物：可交给 ``setups`` 的 ``StructureContext`` + 审计证据。"""

    as_of: datetime
    degree: str
    context: StructureContext
    evidence: TrendEvidence
    ranges: tuple[StructureRange, ...]
    anchors: tuple[ConfirmedAnchorRecord, ...]
    dropped: tuple[DroppedAnchor, ...]
    bars_used: int
    future_bars_ignored: int
    frame_id: str
    frame_as_of: datetime
    frame_event_time_ms: int
    ambiguous_bar_count: int
    parameters: BridgeParameters

    @property
    def trend(self) -> StructureTrend:
        return self.context.trend

    @property
    def levels(self) -> tuple[StructureLevel, ...]:
        return self.context.levels

    @property
    def range(self) -> StructureRange | None:
        return self.ranges[0] if self.ranges else None

    def _business_payload(self) -> dict[str, object]:
        """业务内容（指纹输入）：排除重建元数据，保证截断/全量裁剪可逐位比较。

        ``dropped`` 不进指纹：它记录"本轮输入里有哪些已确认锚点被排除"，其尾部内容
        取决于调用方给了多少 talking-after-as_of 的 K 线（截断序列看不到那些锚点），
        属于审计留痕而不是 as_of 时点的结构结论。把它算进指纹会让「截断重建」与
        「全量重建后按同一 as_of 裁剪」必然不同——那正是 G-A03 要禁止的假差异。
        同理 ``frame_id`` / ``frame_as_of`` / ``frame_event_time_ms`` 也不进指纹。
        """
        return {
            "version": self.parameters.version,
            "research_only": self.parameters.research_only,
            "as_of": self.as_of.isoformat(),
            "degree": self.degree,
            "bars_used": self.bars_used,
            "ambiguous_bar_count": self.ambiguous_bar_count,
            "parameters": self.parameters.as_metadata(),
            "trend": self.evidence.as_dict(),
            "levels": [
                {
                    "kind": level.kind.value,
                    "price": _decimal_text(level.price),
                    "bar_index": level.bar_index,
                    "confirmed_at_index": level.confirmed_at_index,
                    "label": level.label,
                }
                for level in self.context.levels
            ],
            "ranges": [item.as_dict() for item in self.ranges],
        }

    def fingerprint(self) -> str:
        """业务内容 sha256（G-A03：历史 as_of 结果一致性的比较口径）。"""
        return _digest(self._business_payload())

    def as_dict(self) -> dict[str, object]:
        """完整可序列化视图（含重建元数据；发布/审计登记用）。"""
        return {
            "version": self.parameters.version,
            "as_of": self.as_of.isoformat(),
            "degree": self.degree,
            "trend": self.trend.value,
            "trend_evidence": self.evidence.as_dict(),
            "levels": [
                {
                    "kind": level.kind.value,
                    "price": _decimal_text(level.price),
                    "bar_index": str(level.bar_index),
                    "confirmed_at_index": str(level.confirmed_at_index),
                    "label": level.label,
                }
                for level in self.context.levels
            ],
            "ranges": [item.as_dict() for item in self.ranges],
            "anchors": [
                {
                    "anchor_id": item.anchor_id,
                    "relation": item.relation,
                    "bar_index": str(item.bar_index),
                    "confirmed_at_index": str(item.confirmed_at_index),
                    "reversal_threshold": _decimal_text(item.reversal_threshold),
                }
                for item in self.anchors
            ],
            "dropped": [item.as_dict() for item in self.dropped],
            "bars_used": self.bars_used,
            "future_bars_ignored": self.future_bars_ignored,
            "ambiguous_bar_count": self.ambiguous_bar_count,
            "frame": {
                "frame_id": self.frame_id,
                "as_of": self.frame_as_of.isoformat(),
                "event_time_ms": str(self.frame_event_time_ms),
            },
            "parameters": self.parameters.as_metadata(),
        }


# ---------------------------------------------------------------------------
# 输入校验
# ---------------------------------------------------------------------------

#: ``Bar.closed_at`` 的合法语义（显式声明，不靠猜）。
#:
#: - ``"close"``：字段就是该 K 线的**收盘时刻**（``SetupInputs.usable_window`` 的
#:   原生语义，语义直接对应）；
#: - ``"open"``：字段是 ``ts_open``（``service.build_bars`` 在缺 ``closed_at`` 时的
#:   回退口径），真实收盘时刻按 ``ts_open + duration`` 推得；
#: - ``"auto"``（默认）：由首根 K 线相对帧起点的**绝对偏移**判定——``0`` = 开盘
#:   口径、``duration`` = 收盘口径。这是生产路径要用的模式：``service.build_bars``
#:   两种都可能产出，而声明死一种就会在另一条路径上抛错或整体错位一根。``auto``
#:   只在偏移能唯一确定口径时生效（见 ``_check_declared_basis``），其它起点退化为
#:   ``"close"`` 并由锚点价格同一性检查兜底——不静默猜"差一根"。
BAR_TIME_BASES: tuple[str, ...] = ("auto", "close", "open")


def _resolve_bar_time_basis(
    frame: ResearchSwingFrame, rows: Sequence[Bar], bar_time_basis: str, duration: int
) -> str:
    """把 ``"auto"`` 解析成 ``"close"`` / ``"open"``；显式声明则原样校验。

    自动判定只看首根（``index == 0``）相对帧起点的偏移：``0`` 只可能是开盘口径，
    ``duration`` 只可能是收盘口径。两者都不是（序列从帧中段开始、或首根就是别的
    位置）时无法反推——此时退回 ``"close"``，而不是拿"差一格"当猜测。
    """
    if bar_time_basis != "auto":
        return bar_time_basis
    if not rows or rows[0].index != 0:
        return "close"
    first_offset = _to_ms(rows[0].closed_at) - frame.origin_open_ms
    implied = {0: "open", duration: "close"}.get(first_offset)
    return implied if implied is not None else "close"


def _bar_close_ms(bar: Bar, bar_time_basis: str, duration: int) -> int:
    """``Bar.closed_at`` → 该 K 线的**真实收盘时刻**（epoch ms）。

    ``setups`` 的可用窗口按 ``closed_at <= as_of`` 裁剪；本模块必须与它用同一根
    边界，否则结构位的 ``confirmed_at_index`` 会指向 ``setups`` 认为尚未收盘的根。
    因此这里把两种合法字段口径都收敛成"真实收盘时刻"再比较，并在
    ``bar_time_basis`` 上显式声明，不做隐式猜测（猜错就是未来数据泄漏）。
    """
    open_or_close_ms = _to_ms(bar.closed_at)
    return open_or_close_ms + duration if bar_time_basis == "open" else open_or_close_ms


def _validate_bars(
    frame: ResearchSwingFrame, bars: Sequence[Bar], bar_time_basis: str
) -> tuple[tuple[Bar, ...], tuple[int, ...]]:
    """K 线序列必须与摆动帧同栅格、索引稠密、收盘时刻严格递增。

    返回 ``(rows, close_ms_by_position)``：收盘时刻算一次就复用，避免后续每处
    比较各自再算（口径只在一个地方定义）。

    ``bar_time_basis`` 必须已经解析成 ``"close"`` / ``"open"``（``"auto"`` 由
    ``_resolve_bar_time_basis`` 在入口处消解）：错一格会让每个结构位整体错位一根，
    而错位后的位置恰好仍在栅格上，纯网格检查发现不了——所以口径必须唯一确定。
    """
    rows = tuple(bars)
    duration = frame.series.duration_ms
    origin = frame.origin_open_ms
    closes: list[int] = []
    for position, bar in enumerate(rows):
        if not isinstance(bar, Bar):
            raise TypeError(f"bars[{position}] must be setups.Bar, got {type(bar).__name__}")
        if bar.index != position:
            raise ValueError(
                f"bars[{position}].index must be {position} (dense 0-based series), got {bar.index}"
            )
        close_ms = _bar_close_ms(bar, bar_time_basis, duration)
        if closes and close_ms <= closes[-1]:
            raise ValueError(f"bars[{position}] close time must increase strictly")
        offset = close_ms - origin
        if offset % duration:
            raise StructureBridgeError(
                "bar_grid_mismatch",
                f"bars[{position}] close time is not on the swing frame grid "
                f"(offset {offset} ms, duration {duration} ms)",
            )
        closes.append(close_ms)
    _check_declared_basis(frame, rows, bar_time_basis, duration)
    return rows, tuple(closes)


def _check_declared_basis(
    frame: ResearchSwingFrame, rows: Sequence[Bar], bar_time_basis: str, duration: int
) -> None:
    """拒绝与帧坐标不自洽的口径声明（见 ``_validate_bars`` 注释）。

    只做**确定性**判定：首根 ``closed_at`` 落在帧起点上 = 必是开盘口径；落在帧
    起点 + 一格 = 必是收盘口径。其它起点（从帧中段开始）不参与反推，那时只能靠
    锚点价格同一性检查兜底。
    """
    if not rows or rows[0].index != 0:
        return
    first_offset = _to_ms(rows[0].closed_at) - frame.origin_open_ms
    implied = {0: "open", duration: "close"}.get(first_offset)
    if implied is not None and implied != bar_time_basis:
        raise StructureBridgeError(
            "bar_time_basis_mismatch",
            f"bars[0].closed_at sits {first_offset} ms after the frame origin, which means "
            f"bar_time_basis={implied!r}, but {bar_time_basis!r} was resolved; a one-bar "
            "offset would silently misplace every confirmed level",
        )


def _layer_for(frame: ResearchSwingFrame, degree: str) -> SwingLayer:
    for layer in frame.layers:
        if layer.degree == degree:
            return layer
    raise StructureBridgeError(
        "unknown_degree", f"{degree!r} not in {tuple(layer.degree for layer in frame.layers)}"
    )


def _closed_index(usable: Sequence[Bar], closes: Sequence[int]) -> dict[int, int]:
    """真实收盘时刻（epoch ms）→ 序列位置。只含已进入可用窗口的 K 线。"""
    if len(usable) != len(closes):
        raise ValueError("usable bars and close times must align")
    return {close_ms: position for position, close_ms in enumerate(closes)}


def _record(anchor: SwingAnchor, degree: str, bar_index: int, confirmed_at_index: int):
    level = StructureLevel(
        kind=LevelKind.SUPPORT if anchor.point.kind == "low" else LevelKind.RESISTANCE,
        price=anchor.point.price,
        bar_index=bar_index,
        confirmed_at_index=confirmed_at_index,
        label=f"{degree}:{anchor.relation}",
    )
    return ConfirmedAnchorRecord(
        anchor_id=anchor.anchor_id,
        degree=degree,
        kind=anchor.point.kind,
        relation=anchor.relation,
        price=anchor.point.price,
        bar_index=bar_index,
        confirmed_at_index=confirmed_at_index,
        open_ms=anchor.point.open_ms,
        confirmed_close_ms=anchor.confirmed_close_ms,
        reversal_threshold=anchor.reversal_threshold,
        level=level,
    )


def _dropped(anchor: SwingAnchor, degree: str, reason: DropReason) -> DroppedAnchor:
    return DroppedAnchor(
        anchor_id=anchor.anchor_id,
        degree=degree,
        kind=anchor.point.kind,
        price=anchor.point.price,
        open_ms=anchor.point.open_ms,
        confirmed_close_ms=anchor.confirmed_close_ms,
        reason=reason,
    )


def _collect_anchors(
    layer: SwingLayer,
    *,
    usable: Sequence[Bar],
    close_index: dict[int, int],
    as_of_ms: int,
    duration: int,
    degree: str,
) -> tuple[list[ConfirmedAnchorRecord], list[DroppedAnchor]]:
    """把一层已确认锚点映射成结构位；不满足条件的进 ``dropped``（有原因码）。

    判定顺序固定为"未来数据 → K 线存在性 → 价格同一性"，因为先排除未来确认
    才能保证后面的缺失/不匹配只反映"序列更短/来源不同"，而不是"还没发生"。
    """
    records: list[ConfirmedAnchorRecord] = []
    dropped: list[DroppedAnchor] = []
    for anchor in layer.anchors:
        if anchor.confirmed_close_ms > as_of_ms:
            dropped.append(_dropped(anchor, degree, DropReason.CONFIRMATION_AFTER_AS_OF))
            continue
        point_close_ms = anchor.point.open_ms + duration
        if point_close_ms > as_of_ms:
            dropped.append(_dropped(anchor, degree, DropReason.ANCHOR_BAR_AFTER_AS_OF))
            continue
        bar_index = close_index.get(point_close_ms)
        if bar_index is None:
            dropped.append(_dropped(anchor, degree, DropReason.ANCHOR_BAR_MISSING))
            continue
        confirmed_at_index = close_index.get(anchor.confirmed_close_ms)
        if confirmed_at_index is None:
            dropped.append(_dropped(anchor, degree, DropReason.CONFIRMATION_BAR_MISSING))
            continue
        if confirmed_at_index <= bar_index:
            dropped.append(_dropped(anchor, degree, DropReason.CONFIRMATION_BEFORE_ANCHOR))
            continue
        bar = usable[bar_index]
        expected = bar.high if anchor.point.kind == "high" else bar.low
        if anchor.point.price != expected:
            dropped.append(_dropped(anchor, degree, DropReason.ANCHOR_PRICE_MISMATCH))
            continue
        records.append(_record(anchor, degree, bar_index, confirmed_at_index))
    return records, dropped


# ---------------------------------------------------------------------------
# 趋势与区间
# ---------------------------------------------------------------------------


def _price_relation(kind: str, previous: Decimal, latest: Decimal) -> str:
    """按保留集合内价格重算关系码（与摆动链路同口径：HH/LH/EH 或 HL/LL/EL）。"""
    if latest > previous:
        return "HH" if kind == "high" else "HL"
    if latest < previous:
        return "LH" if kind == "high" else "LL"
    return "EH" if kind == "high" else "EL"


def classify_trend(records: Sequence[ConfirmedAnchorRecord]) -> TrendEvidence:
    """同层最近两个高点、低点的关系 → up/down/mixed/unknown（见模块三段）。

    纯函数、只读输入顺序（锚点按确认时钟升序）：调用方不需要先把序列排序，
    排序错了会得到不同的"最近两个"，而不是被静默纠正。

    关系码**在保留集合内按价格重算**，不直接照抄 ``SwingAnchor.relation``：
    一旦某个中间锚点因 K 线缺失/价格不符被排除，它记录的 ``relation`` 指向的
    "前一个同类锚点"就不在集合里了，照抄会把两个不相邻的极值当成一对。重算与
    照抄在集合连续时必然一致（摆动链路用同一比较式），因此这不是"另一套判定"，
    只是保证比较对象真的在集合内。
    """
    highs = [item for item in records if item.is_high]
    lows = [item for item in records if not item.is_high]

    # 角色配对硬前提：最近支撑必须位于最近阻力下方。先于"数据不足"判定，因为
    # 结构冲突是**已知**的错配（不是缺数据），不能因为锚点数不够就被记成 unknown。
    if highs and lows and lows[-1].price >= highs[-1].price:
        return TrendEvidence(
            trend=StructureTrend.MIXED,
            reason="role_conflict_support_not_below_resistance",
            confirmed_highs=len(highs),
            confirmed_lows=len(lows),
            high_relation=highs[-1].relation,
            low_relation=lows[-1].relation,
            last_high=highs[-1],
            last_low=lows[-1],
            detail=(
                f"last confirmed low {_decimal_text(lows[-1].price)} is not below last "
                f"confirmed high {_decimal_text(highs[-1].price)}; support/resistance roles "
                "cannot be paired without swapping them"
            ),
        )

    if len(highs) < 2 or len(lows) < 2:
        return TrendEvidence(
            trend=StructureTrend.UNKNOWN,
            reason="insufficient_confirmed_extremes",
            confirmed_highs=len(highs),
            confirmed_lows=len(lows),
            high_relation=highs[-1].relation if highs else None,
            low_relation=lows[-1].relation if lows else None,
            last_high=highs[-1] if highs else None,
            last_low=lows[-1] if lows else None,
            detail=(
                "at least two confirmed highs and two confirmed lows are required; "
                f"got {len(highs)} high(s) and {len(lows)} low(s)"
            ),
        )

    last_high, last_low = highs[-1], lows[-1]
    high_relation = _price_relation("high", highs[-2].price, last_high.price)
    low_relation = _price_relation("low", lows[-2].price, last_low.price)
    recomputed = high_relation == last_high.relation and low_relation == last_low.relation
    base = dict(
        confirmed_highs=len(highs),
        confirmed_lows=len(lows),
        high_relation=high_relation,
        low_relation=low_relation,
        last_high=last_high,
        last_low=last_low,
        relation_source="retained_anchor_prices" if recomputed else "recomputed_after_drop",
    )
    if high_relation == "HH" and low_relation == "HL":
        return TrendEvidence(
            trend=StructureTrend.UP,
            reason="higher_highs_and_higher_lows",
            detail="the last two same-degree highs and lows are both rising",
            **base,
        )
    if high_relation == "LH" and low_relation == "LL":
        return TrendEvidence(
            trend=StructureTrend.DOWN,
            reason="lower_highs_and_lower_lows",
            detail="the last two same-degree highs and lows are both falling",
            **base,
        )
    if high_relation == "EH" or low_relation == "EL":
        return TrendEvidence(
            trend=StructureTrend.MIXED,
            reason="equal_extreme_breaks_trend_identity",
            detail=(
                "an equal high/low means the required 'rising (falling) highs and lows' is "
                "not satisfied; this is a transition, not a range by itself"
            ),
            **base,
        )
    return TrendEvidence(
        trend=StructureTrend.MIXED,
        reason="mixed_high_low_relations",
        detail="highs and lows do not move in the same direction (transition, not a range)",
        **base,
    )


def _range_candidate(
    window: Sequence[ConfirmedAnchorRecord],
    parameters: BridgeParameters,
    *,
    degree: str,
) -> StructureRange | None:
    """末 ``2k`` 个已确认锚点能否形成水平区间（见模块四段）。"""
    highs = [item for item in window if item.is_high]
    lows = [item for item in window if not item.is_high]
    touches = len(highs)
    if touches < 2 or len(lows) != touches:
        return None
    upper_edge = _mean([item.price for item in highs])
    lower_edge = _mean([item.price for item in lows])
    if upper_edge <= lower_edge:
        return None
    width = upper_edge - lower_edge
    deviation = max(
        max((abs(item.price - upper_edge) for item in highs), default=Decimal(0)),
        max((abs(item.price - lower_edge) for item in lows), default=Decimal(0)),
        abs(highs[-1].price - highs[0].price),
        abs(lows[-1].price - lows[0].price),
    )
    deviation_ratio = _scale(deviation, width)
    if deviation_ratio > parameters.range_edge_tolerance_ratio:
        return None
    mid = _scale(upper_edge + lower_edge, Decimal(2))
    width_ratio = _scale(width, mid)
    if not parameters.range_min_width_ratio <= width_ratio <= parameters.range_max_width_ratio:
        return None
    return StructureRange(
        status=RangeStatus.CONFIRMED_ANCHOR_CANDIDATE,
        degree=degree,
        lower_edge=lower_edge,
        upper_edge=upper_edge,
        lower_touches=tuple(lows),
        upper_touches=tuple(highs),
        width=width,
        width_ratio=width_ratio,
        deviation_ratio=deviation_ratio,
        edge_tolerance_ratio=parameters.range_edge_tolerance_ratio,
        first_bar_index=min(item.bar_index for item in window),
        last_bar_index=max(item.bar_index for item in window),
        confirmed_at_index=max(item.confirmed_at_index for item in window),
    )


def detect_ranges(
    records: Sequence[ConfirmedAnchorRecord],
    parameters: BridgeParameters,
    *,
    degree: str,
) -> tuple[StructureRange, ...]:
    """最多返回一个区间候选：偏差最小者，同位取跨度更大者（见模块四段）。"""
    candidates: list[StructureRange] = []
    for touches in parameters.range_touch_candidates:
        size = touches * 2
        if len(records) < size:
            continue
        candidate = _range_candidate(records[-size:], parameters, degree=degree)
        if candidate is not None:
            candidates.append(candidate)
    if not candidates:
        return ()
    return (
        min(
            candidates,
            key=lambda item: (
                item.deviation_ratio,
                -item.span_bars,
                -item.touches_per_edge,
            ),
        ),
    )


# ---------------------------------------------------------------------------
# 公共入口
# ---------------------------------------------------------------------------


def build_structure_bridge(
    frame: ResearchSwingFrame,
    *,
    bars: Sequence[Bar],
    as_of: datetime,
    degree: str = "local",
    bar_time_basis: str = "auto",
    parameters: BridgeParameters | None = None,
) -> StructureBridgeResult:
    """因果摆动帧 + 同栅格 K 线序列 → ``StructureContext`` + 审计证据（纯函数）。

    ``bars`` 必须是调用方（``setups.SetupInputs``）实际使用的同一条已闭合序列；
    ``bar_time_basis`` 声明其 ``closed_at`` 的语义（``"close"`` 收盘时刻 / ``"open"``
    开盘时刻 / ``"auto"`` 按首根偏移自动判定，默认值）。生产路径
    （``service.build_bars``）两种都会产出，因此默认 ``"auto"``：写死一种就会在另一
    条路径上抛错或整体错位一根（见 ``BAR_TIME_BASES``）。序列可以带 ``as_of`` 之后
    的未来 K 线（计入 ``future_bars_ignored`` 而不参与），但不能有缺根——缺根只会让
    对应锚点进 ``dropped``，不会让结构位错位。

    ``as_of`` 允许早于 ``frame.as_of``（这正是 G-A03 要比较的场景）：摆动链路保证
    已确认锚点不可改写、确认时钟单调，因此在**较晚重建的帧**上按 ``as_of`` 裁剪，
    与"在 as_of 时刻截断历史重建"得到同一份已确认锚点集合。本模块的职责就是把这份
    集合按确认时钟切齐，而不是要求调用方每次历史回放都重建一遍帧。
    """
    if not isinstance(frame, ResearchSwingFrame):
        raise TypeError(
            f"frame must be ResearchSwingFrame, got {type(frame).__name__}; "
            "rebuild it through app.services.research_swing"
        )
    if not isinstance(degree, str):
        raise TypeError(f"degree must be str, got {type(degree).__name__}")
    if bar_time_basis not in BAR_TIME_BASES:
        raise StructureBridgeError(
            "unknown_bar_time_basis", f"{bar_time_basis!r} not in {BAR_TIME_BASES}"
        )
    rules = BRIDGE_PARAMETERS if parameters is None else parameters
    if not isinstance(rules, BridgeParameters):
        raise TypeError(f"parameters must be BridgeParameters, got {type(rules).__name__}")
    as_of = _require_utc("as_of", as_of)
    if degree not in DEGREES:
        raise StructureBridgeError("unknown_degree", f"{degree!r} not in {DEGREES}")

    as_of_ms = _to_ms(as_of)
    basis = _resolve_bar_time_basis(frame, bars, bar_time_basis, frame.series.duration_ms)
    rows, closes = _validate_bars(frame, bars, basis)
    duration = frame.series.duration_ms
    usable = tuple(bar for bar, close_ms in zip(rows, closes, strict=True) if close_ms <= as_of_ms)
    usable_closes = tuple(close_ms for close_ms in closes if close_ms <= as_of_ms)
    future_bars_ignored = len(rows) - len(usable)
    layer = _layer_for(frame, degree)
    records, dropped = _collect_anchors(
        layer,
        usable=usable,
        close_index=_closed_index(usable, usable_closes),
        as_of_ms=as_of_ms,
        duration=duration,
        degree=degree,
    )

    # 确认时钟严格单调，因此"晚于 as_of"只能落在尾部；否则帧不自洽（不产出半套结构）。
    future_positions = [
        position
        for position, item in enumerate(dropped)
        if item.reason is DropReason.CONFIRMATION_AFTER_AS_OF
    ]
    if future_positions and future_positions != list(range(future_positions[0], len(dropped))):
        raise StructureBridgeError(
            "anchor_confirmation_not_monotonic",
            "anchors confirming after as_of must be a tail of the published anchor order",
        )

    evidence = classify_trend(records)
    context = StructureContext(
        trend=evidence.trend,
        levels=tuple(item.level for item in records),
    )
    # 同根高低极值只有"确认根收盘"之后才可知；as_of 之前尚未揭示的不计入（因果计数）。
    ambiguous = sum(1 for item in frame.ambiguous_bars if item.local_confirmed_close_ms <= as_of_ms)
    return StructureBridgeResult(
        as_of=as_of,
        degree=degree,
        context=context,
        evidence=evidence,
        ranges=detect_ranges(records, rules, degree=degree),
        anchors=tuple(records),
        dropped=tuple(dropped),
        bars_used=len(usable),
        future_bars_ignored=future_bars_ignored,
        frame_id=frame.frame_id,
        frame_as_of=frame.as_of,
        frame_event_time_ms=frame.event_time_ms,
        ambiguous_bar_count=ambiguous,
        parameters=rules,
    )


def build_structure_context(
    frame: ResearchSwingFrame,
    *,
    bars: Sequence[Bar],
    as_of: datetime,
    degree: str = "local",
    bar_time_basis: str = "auto",
    parameters: BridgeParameters | None = None,
) -> StructureContext:
    """只取 ``StructureContext`` 的便捷入口（``setups.SetupInputs.structure`` 用）。"""
    return build_structure_bridge(
        frame,
        bars=bars,
        as_of=as_of,
        degree=degree,
        bar_time_basis=bar_time_basis,
        parameters=parameters,
    ).context
