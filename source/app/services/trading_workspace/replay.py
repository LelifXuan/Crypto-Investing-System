"""P09.1—P09.3 回放、消融与成本压力框架（2026-11-17）。

依据 docs/trading-workspace-implementation-roadmap-20261111.md §14（P09 四步）、
docs/trading-workspace-acceptance-matrix-20261111.md §8（G-V01—G-V04 与候选晋级
协议五条）以及 docs/trading-workspace-algorithm-spec-20261111.md §18（A15）。

本模块是**工程化回放框架**，不是研究结论生成器：它把「样本如何冻结、试验如何登记、
消融如何配对、成本如何加压、组合预算如何竞争、统计可以说什么」变成代码可校验的
事实。真实收益有效性结论需要真实历史样本逐步积累，本模块自身不产出任何优势声明。

一、P09.1 样本与里程碑（G-V01 / G-V02）
--------------------------------------
``FrozenSamplePlan`` 冻结 6 类输入：范围（品种/级别/规则/方向/市场）、来源清单、
规则与模拟与成本模型版本、每根 K 线时长、最长观察期（label horizon）、embargo 根数、
以及开发/验证/最终保留集三段边界。边界必须**早于**开发区起点登记
（``frozen_at <= development.start``），否则选参可能已经看过边界。

划分只按时间推进，**不随机打散**：`assign_episodes` 是纯函数，输入输出一一对应，
同一输入永远得到同一划分。purge 与 embargo 的判据：

1. 归属：``split.start <= decision_at < split.end``；不在任何窗口 → ``outside_all_splits``。
2. **标签重叠 purge**：``label_end_at > split.end`` ⇒ 该 episode 的观察期伸进了下一段，
   剔除（``purged_label_overlap``）。``label_end_at`` 必须按**最长观察期**填写，而不是
   实际提前退出的时刻——事后知道「它提前平仓了」不能当作事前没有重叠；计划里的
   ``label_horizon_bars`` 是上界硬门禁，超过直接报错。
3. **embargo**：``decision_at < split.start + embargo_bars * bar_duration`` ⇒ 剔除
   （``purged_embargo``）。分割点后最初几根 K 线与上一段尾部序列相关，不能算独立样本。

``ExperimentRegistry`` 登记**每一次**参数尝试：arm、版本、规范化参数、样本区间、
所用划分、目的（选参/最终评估/诊断）与结果（completed/failed/blocked/aborted/not_run）。
失败与未运行同样登记——只留获利试验会直接违反 G-V01。登记 id 包含结果口径，
所以「同参数先失败后成功」是两条记录，失败不会被后续成功覆盖。

业务结果哈希：``EpisodeOutcome.source_result`` 若给出决策所依据的 ``WorkspaceResult``，
哈希直接复用 ``service.content_fingerprint``（G-V01 要求同输入同版本一致），
``ReplayReport.business_hash`` 再对整个回放输出做内容寻址。

二、P09.2 逐模块消融（G-V03）
----------------------------
四个增强模块（AVWAP / 资金 / 链上 / 期权）各自产出**三组登记臂**：

| 角色 | arm |
|---|---|
| 结构基线 | ``price_structure_baseline`` |
| 基线 + 该模块 | ``baseline_plus_<module>`` |
| 完整模型去掉该模块 | ``full_model_minus_<module>`` |

三组都是登记里的独立条目（每个都要在 ``ExperimentRegistry`` 有记录），且统计必须
**同 episode 配对**：同 ``episode_id`` 在两个 arm 的 ``decision_at`` / ``label_end_at``
必须一致，否则拒绝（配对不上就是不可比输入，不能硬凑）。

「不堆确认数量」：``EvidenceIndependence`` 把指标映射到证据族
（``avwap``/``vwap`` → 同一族，``flow``/``funding``/``oi`` → 同一族，
``onchain``/``mvrv`` → 同一族，``options``/``skew`` → 同一族）。同族重复指标只算
**一个**独立证据；报告同时给出 ``stacked_count``（调用方声称的确认数）与
``independent_count``，两者不等即提示「确认数量被重复指标灌水」。

三、P09.3 成本压力与组合（G-V02—G-V04）
--------------------------------------
- **2 倍成本压力**：``EpisodeOutcome`` 存 ``gross_pnl`` 与 ``total_cost``（费用 + 滑点
  + 资金费），净额恒等式 ``net = gross - total_cost``。压力口径
  ``stressed_net = gross - multiplier * total_cost``，逐 episode 重算 R，再统计
  均值/尾部/区间。毛利率为正而费用翻倍后转负的 episode 会如实体现。
- **样本单位是独立 episode**：同一 ``(arm, episode_id)`` 重复出现直接报错——重试与
  分批退出必须折进同一 episode，不允许把重复触发当成多个样本。独立样本数另用
  时间区间贪心分组给出（重叠的 episode 只算一个独立簇）。
- **组合预算竞争**：``replay_portfolio`` 直接复用 ``budget.BudgetBook.allocate``
  （确定性 ``(-priority, plan_id)`` 排序、总额守恒），未被授予额度的计划不得进入
  收益汇总——把独立单策略收益相加冒充账户收益是明确禁止的。
- **重叠不伪造净值**：``descriptive_curve`` 一旦发现授予计划的时间区间重叠，就返回
  ``blocked_overlapping_episodes`` 且 ``cumulative_r=None``，不输出任何汇总净值。
  即使无重叠，也只输出 ``descriptive_only_not_account_return``：没有完整现金流账本
  时不计算年化与最大回撤（验收矩阵 §8 第 5 条）。

四、统计输出（G-V04）
--------------------
``RStatistics`` 恒带 ``sample_size`` / ``unknown_count`` / ``independent_episodes`` /
``overlap_pairs``。均值与尾部损失用**按 episode 分块的 bootstrap**（固定种子、
固定块长、默认 2000 次），MAE/MFE 用解析标准误（``stderr``）——两者都给样本量。
独立 episode 数低于 ``rule_grades.MIN_INDEPENDENT_EPISODES`` 时状态为
``insufficient_sample``：此时 ``win_rate=None``、``probability_evaluation="not_calibrated"``、
``edge_claim="none"``，只允许描述性统计。``PromotionEvidence`` 由本模块组装后交给
``rule_grades.evaluate_promotion_evidence`` / ``resolve_grade``，证据不足时等级停在
地板（``ENGINEERING_READY``，工程链路都没过则 ``RESEARCH_ONLY``）。晋级用的
``independent_episodes`` 取**最终保留集**的独立 episode 数，不是全样本池——优势声明
只能建立在未参与选参的那一段上。

版本：``REPLAY_VERSION``（划分/登记/统计口径）与 ``STATISTICS_POLICY_VERSION``
（bootstrap 参数口径）。改语义必须发新版本号，旧结果不覆盖。
"""

from __future__ import annotations

import hashlib
import heapq
import random
from bisect import bisect_right, insort
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from enum import Enum
from typing import Any

from app.schemas.trading_workspace import Direction, Market
from app.services.trading_workspace.budget import (
    TRADING_HORIZONS,
    BudgetBook,
    CapitalPools,
    CompetingPlan,
    CompetitionResult,
    RiskLimits,
)
from app.services.trading_workspace.rule_grades import (
    MIN_EVALUATION_WINDOWS,
    MIN_INDEPENDENT_EPISODES,
    EvidenceStatus,
    GradeDisclosure,
    PromotionEvidence,
    RuleGrade,
    evaluate_promotion_evidence,
    resolve_grade,
)
from app.services.trading_workspace.service import WorkspaceResult, content_fingerprint

# ---------------------------------------------------------------------------
# 版本与常量
# ---------------------------------------------------------------------------

#: 划分 / 登记 / 消融 / 组合回放口径；改语义必须发新版本号。
REPLAY_VERSION = "trading-workspace-replay-v1"
#: bootstrap 与样本充足性口径；调参必须发新版本号并重跑全部试验。
STATISTICS_POLICY_VERSION = "trading-workspace-replay-statistics-v1"

#: 验收矩阵 §8 第 4 条：2 倍成本压力。倍数本身进报告与哈希。
COST_STRESS_MULTIPLIER = Decimal("2")

DEFAULT_BOOTSTRAP_ITERATIONS = 2000
DEFAULT_BOOTSTRAP_SEED = 20261117
#: 块长在开发区确定（验收矩阵 §8 第 3 条），不能为了显著性临时更换。
DEFAULT_BLOCK_EPISODES = 5
DEFAULT_ALPHA = Decimal("0.05")
DEFAULT_TAIL_FRACTION = Decimal("0.05")

#: 统计状态的取值与 ``rule_grades.EvidenceStatus`` 的字符串保持一致，避免两套词表。
STATISTICS_SUFFICIENT = "sufficient_sample"
STATISTICS_INSUFFICIENT = "insufficient_sample"

#: 观测状态：只有这两种才进入统计。其余（open/ambiguous/coverage_gap/...）计入 unknown。
OBSERVED_STATUSES = ("completed", "no_trade")

#: 划分名称与顺序（开发 / 验证 / 最终保留集）。
SPLIT_DEVELOPMENT = "development"
SPLIT_VALIDATION = "validation"
SPLIT_HOLDOUT = "holdout"
SPLIT_NAMES = (SPLIT_DEVELOPMENT, SPLIT_VALIDATION, SPLIT_HOLDOUT)

#: episode 与划分的关系。
ASSIGNMENT_ELIGIBLE = "eligible"
ASSIGNMENT_PURGED_LABEL = "purged_label_overlap"
ASSIGNMENT_PURGED_EMBARGO = "purged_embargo"
ASSIGNMENT_OUTSIDE = "outside_all_splits"
ASSIGNMENT_OUTCOMES = (
    ASSIGNMENT_ELIGIBLE,
    ASSIGNMENT_PURGED_LABEL,
    ASSIGNMENT_PURGED_EMBARGO,
    ASSIGNMENT_OUTSIDE,
)

#: 试验登记结果（含「未运行」：不运行本身也是需要留证的尝试）。
ATTEMPT_COMPLETED = "completed"
ATTEMPT_FAILED = "failed"
ATTEMPT_BLOCKED = "blocked"
ATTEMPT_ABORTED = "aborted"
ATTEMPT_NOT_RUN = "not_run"
ATTEMPT_OUTCOMES = (
    ATTEMPT_COMPLETED,
    ATTEMPT_FAILED,
    ATTEMPT_BLOCKED,
    ATTEMPT_ABORTED,
    ATTEMPT_NOT_RUN,
)

#: 消融 arm 命名（三组固定角色）。
BASELINE_ARM = "price_structure_baseline"
FULL_MODEL_ARM = "full_model"
ARM_ROLE_BASELINE = "baseline"
ARM_ROLE_PLUS_MODULE = "plus_module"
ARM_ROLE_FULL_MINUS_MODULE = "full_minus_module"

MODULE_AVWAP = "avwap"
MODULE_FLOW = "flow"
MODULE_ONCHAIN = "onchain"
MODULE_OPTIONS = "options"
#: 增强模块顺序固定，报告顺序不依赖调用方输入顺序。
ABLATION_MODULES = (MODULE_AVWAP, MODULE_FLOW, MODULE_ONCHAIN, MODULE_OPTIONS)

#: 证据族映射：同族指标不增加独立证据（「不堆确认数量」）。
EVIDENCE_FAMILY_BY_KEY: dict[str, str] = {
    "avwap": "volume_weighted_cost",
    "vwap": "volume_weighted_cost",
    "flow": "derivatives_flow",
    "funding": "derivatives_flow",
    "oi": "derivatives_flow",
    "open_interest": "derivatives_flow",
    "onchain": "holder_cost_basis",
    "mvrv": "holder_cost_basis",
    "sopr": "holder_cost_basis",
    "options": "options_positioning",
    "skew": "options_positioning",
    "rr25": "options_positioning",
}

#: 组合结果口径：没有完整现金流账本时不输出账户级年化/回撤。
PORTFOLIO_CURVE_UNAVAILABLE = "unavailable_no_full_cashflow_ledger"

_WORKING_PRECISION = 50
_ZERO = Decimal(0)
_ONE = Decimal(1)


class ReplayContractError(ValueError):
    """回放/登记/划分/组合输入违反冻结口径。数据不足走状态字段而不是异常。"""


# ---------------------------------------------------------------------------
# 输入小工具：UTC / Decimal / 整数
# ---------------------------------------------------------------------------


def _utc(name: str, value: Any) -> datetime:
    """只接受 timezone-aware 时间并归一到 UTC；naive 一律拒绝。"""
    if not isinstance(value, datetime):
        raise TypeError(f"{name} must be datetime, got {type(value).__name__}")
    if value.tzinfo is None:
        raise ReplayContractError(f"{name} must be timezone-aware (UTC), got naive datetime")
    return value.astimezone(timezone.utc)


def _decimal(name: str, value: Any) -> Decimal:
    """金额/数量/价格只接受 Decimal（int/str 可安全转换）；float/bool 一律拒绝。"""
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError(f"{name} must be Decimal (float is forbidden), got {type(value).__name__}")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, str):
        try:
            result = Decimal(value)
        except InvalidOperation:
            raise ReplayContractError(f"{name} is not a valid decimal string: {value!r}") from None
    else:
        raise TypeError(f"{name} must be Decimal, got {type(value).__name__}")
    if not result.is_finite():
        raise ReplayContractError(f"{name} must be finite, got {result}")
    return result


def _non_negative_decimal(name: str, value: Any) -> Decimal:
    result = _decimal(name, value)
    if result < 0:
        raise ReplayContractError(f"{name} must be >= 0, got {result}")
    return result


def _positive_decimal(name: str, value: Any) -> Decimal:
    result = _decimal(name, value)
    if result <= 0:
        raise ReplayContractError(f"{name} must be > 0, got {result}")
    return result


def _integer(name: str, value: Any, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be int, got {type(value).__name__}")
    if value < minimum:
        raise ReplayContractError(f"{name} must be >= {minimum}, got {value}")
    return value


def _text(name: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ReplayContractError(f"{name} must be a non-empty string")
    return value


def _digest(parts: Sequence[str]) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


def _decimal_text(value: Decimal) -> str:
    """Decimal 的规范化文本：去掉无意义的指数写法，保证哈希稳定。"""
    normalized = value.normalize()
    if normalized == normalized.to_integral_value():
        return str(normalized.quantize(Decimal(1)))
    return format(normalized, "f")


# ---------------------------------------------------------------------------
# P09.1 冻结样本计划与时间划分
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ExperimentScope:
    """一次回放的单一范围：品种 × 级别 × 规则 × 方向 × 市场。

    验收矩阵 §8 要求「规则、市场、级别分别报告」——跨范围聚合必须由调用方分别
    运行后并列展示，本模块不提供把不同范围混在一起的入口。
    """

    instrument_id: str
    primary_horizon: str
    setup: str
    direction: Direction
    market: Market

    def __post_init__(self) -> None:
        for name in ("instrument_id", "primary_horizon", "setup"):
            _text(name, getattr(self, name))
        try:
            direction = Direction(self.direction)
            market = Market(self.market)
        except ValueError as error:
            raise ReplayContractError(f"invalid scope enum: {error}") from None
        object.__setattr__(self, "direction", direction)
        object.__setattr__(self, "market", market)

    def as_dict(self) -> dict[str, str]:
        return {
            "instrument_id": self.instrument_id,
            "primary_horizon": self.primary_horizon,
            "setup": self.setup,
            "direction": self.direction.value,
            "market": self.market.value,
        }

    def material(self) -> tuple[str, ...]:
        return (
            self.instrument_id,
            self.primary_horizon,
            self.setup,
            self.direction.value,
            self.market.value,
        )


@dataclass(frozen=True, slots=True)
class SplitWindow:
    """一段按时间推进的评估区间（半开区间 ``[start, end)``）。"""

    name: str
    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        if self.name not in SPLIT_NAMES:
            raise ReplayContractError(f"unknown split {self.name!r}; expected {list(SPLIT_NAMES)}")
        start = _utc("split.start", self.start)
        end = _utc("split.end", self.end)
        if start >= end:
            raise ReplayContractError(
                f"split {self.name}: start {start.isoformat()} must be earlier than "
                f"end {end.isoformat()}"
            )
        object.__setattr__(self, "start", start)
        object.__setattr__(self, "end", end)


@dataclass(frozen=True, slots=True)
class FrozenSamplePlan:
    """事前冻结的样本/来源/成本/时间划分（G-V01 / G-V02 的可复现输入）。

    字段全部进入 ``fingerprint``：改样本、改来源、改成本模型、改划分边界或改统计口径
    都会得到新的计划哈希，旧结果不会被静默复用。
    """

    scope: ExperimentScope
    split_version: str
    rule_version: str
    simulation_version: str
    cost_model_version: str
    source_refs: tuple[str, ...]
    bar_duration: timedelta
    label_horizon_bars: int
    embargo_bars: int
    windows: tuple[SplitWindow, ...]
    frozen_at: datetime
    #: 事前声明本次必须登记的 arm（含未运行）；报告会核对登记覆盖。
    required_arms: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.scope, ExperimentScope):
            raise TypeError("scope must be ExperimentScope")
        for name in (
            "split_version",
            "rule_version",
            "simulation_version",
            "cost_model_version",
        ):
            _text(name, getattr(self, name))
        sources = tuple(self.source_refs)
        if not sources:
            raise ReplayContractError("source_refs must not be empty: sources are frozen input")
        for source in sources:
            _text("source_refs item", source)
        if not isinstance(self.bar_duration, timedelta):
            raise TypeError("bar_duration must be timedelta")
        if self.bar_duration <= timedelta(0):
            raise ReplayContractError(f"bar_duration must be > 0, got {self.bar_duration}")
        _integer("label_horizon_bars", self.label_horizon_bars, minimum=1)
        _integer("embargo_bars", self.embargo_bars, minimum=0)
        windows = tuple(self.windows)
        if len(windows) != 3:
            raise ReplayContractError(
                f"exactly {len(SPLIT_NAMES)} split windows are required "
                f"(development/validation/holdout), got {len(windows)}"
            )
        for window, expected in zip(windows, SPLIT_NAMES, strict=True):
            if not isinstance(window, SplitWindow):
                raise TypeError("windows items must be SplitWindow")
            if window.name != expected:
                raise ReplayContractError(
                    f"split windows must be ordered {list(SPLIT_NAMES)}, got {window.name!r}"
                )
        development, validation, holdout = windows
        # 边界必须按时间推进、互不重叠；允许段间留空档（不要求紧邻）。
        if not (development.end <= validation.start and validation.end <= holdout.start):
            raise ReplayContractError(
                "split windows must advance in time: development.end <= validation.start and "
                "validation.end <= holdout.start"
            )
        frozen_at = _utc("frozen_at", self.frozen_at)
        if frozen_at > development.start:
            raise ReplayContractError(
                f"split boundaries must be registered before development starts "
                f"(frozen_at {frozen_at.isoformat()} > development.start "
                f"{development.start.isoformat()})"
            )
        required = tuple(self.required_arms)
        for arm in required:
            _text("required_arms item", arm)
        if len(set(required)) != len(required):
            raise ReplayContractError("required_arms must not contain duplicates")
        object.__setattr__(self, "windows", windows)
        object.__setattr__(self, "source_refs", sources)
        object.__setattr__(self, "frozen_at", frozen_at)
        object.__setattr__(self, "required_arms", required)

    # -- 便捷视图 ---------------------------------------------------------

    def window(self, name: str) -> SplitWindow:
        for item in self.windows:
            if item.name == name:
                return item
        raise ReplayContractError(f"unknown split {name!r}")

    @property
    def development(self) -> SplitWindow:
        return self.windows[0]

    @property
    def validation(self) -> SplitWindow:
        return self.windows[1]

    @property
    def holdout(self) -> SplitWindow:
        return self.windows[2]

    @property
    def label_horizon(self) -> timedelta:
        """最长观察期（purge 的权威口径，不是实际持仓时长）。"""
        return self.bar_duration * self.label_horizon_bars

    @property
    def embargo_delta(self) -> timedelta:
        return self.bar_duration * self.embargo_bars

    def material(self) -> tuple[str, ...]:
        """稳定字符串序列（进入哈希；不含执行时刻等非确定元数据）。"""
        microseconds = self.bar_duration // timedelta(microseconds=1)
        parts = [
            REPLAY_VERSION,
            *self.scope.material(),
            self.split_version,
            self.rule_version,
            self.simulation_version,
            self.cost_model_version,
            *self.source_refs,
            str(microseconds),
            str(self.label_horizon_bars),
            str(self.embargo_bars),
            self.frozen_at.isoformat(),
            *self.required_arms,
        ]
        for window in self.windows:
            parts.extend((window.name, window.start.isoformat(), window.end.isoformat()))
        return tuple(parts)

    @property
    def fingerprint(self) -> str:
        return _digest(self.material())

    def as_dict(self) -> dict[str, Any]:
        return {
            "scope": self.scope.as_dict(),
            "split_version": self.split_version,
            "rule_version": self.rule_version,
            "simulation_version": self.simulation_version,
            "cost_model_version": self.cost_model_version,
            "source_refs": list(self.source_refs),
            "bar_duration_seconds": str(self.bar_duration // timedelta(seconds=1)),
            "label_horizon_bars": self.label_horizon_bars,
            "embargo_bars": self.embargo_bars,
            "frozen_at": self.frozen_at.isoformat(),
            "windows": [
                {"name": item.name, "start": item.start.isoformat(), "end": item.end.isoformat()}
                for item in self.windows
            ],
            "required_arms": list(self.required_arms),
            "fingerprint": self.fingerprint,
        }


@dataclass(frozen=True, slots=True)
class SplitAssignment:
    """一个 episode 相对某一段划分的归属结论（含剔除原因）。"""

    episode_id: str
    split: str | None
    outcome: str
    frozen_label_end_at: datetime

    def as_dict(self) -> dict[str, Any]:
        return {
            "episode_id": self.episode_id,
            "split": self.split,
            "outcome": self.outcome,
            "frozen_label_end_at": self.frozen_label_end_at.isoformat(),
        }


def _episode_clocks(outcomes: Sequence[Any]) -> dict[str, tuple[datetime, datetime]]:
    """按 episode_id 归并时钟；同 episode 不同 arm 必须共享同一决策/观察窗口。"""
    clocks: dict[str, tuple[datetime, datetime]] = {}
    for outcome in outcomes:
        clock = (outcome.decision_at, outcome.label_end_at)
        existing = clocks.get(outcome.episode_id)
        if existing is None:
            clocks[outcome.episode_id] = clock
        elif existing != clock:
            raise ReplayContractError(
                f"paired_episode_clock_mismatch for {outcome.episode_id}: "
                f"{existing[0].isoformat()}/{existing[1].isoformat()} vs "
                f"{clock[0].isoformat()}/{clock[1].isoformat()}"
            )
    return clocks


def assign_episodes(plan: FrozenSamplePlan, outcomes: Sequence[Any]) -> tuple[SplitAssignment, ...]:
    """把 episode 分配到开发/验证/最终保留集，并按最长观察期 purge + embargo。

    判据顺序固定（先归属、再标签重叠、最后 embargo）：顺序不同会改变剔除原因标签，
    而原因标签是审计证据的一部分。
    """
    if not isinstance(plan, FrozenSamplePlan):
        raise TypeError("plan must be FrozenSamplePlan")
    clocks = _episode_clocks(tuple(outcomes))
    horizon = plan.label_horizon
    assignments: list[SplitAssignment] = []
    for episode_id, (decision_at, label_end_at) in clocks.items():
        frozen_label_end = decision_at + horizon
        if label_end_at > frozen_label_end:
            raise ReplayContractError(
                f"episode {episode_id}: label_end_at {label_end_at.isoformat()} exceeds the "
                f"frozen maximum observation window {frozen_label_end.isoformat()}"
            )
        target: SplitWindow | None = None
        for window in plan.windows:
            if window.start <= decision_at < window.end:
                target = window
                break
        if target is None:
            assignments.append(
                SplitAssignment(episode_id, None, ASSIGNMENT_OUTSIDE, frozen_label_end)
            )
            continue
        # 标签重叠：观察期伸进下一段 ⇒ 这一段看到的收益部分属于下一段数据。
        if label_end_at > target.end:
            assignments.append(
                SplitAssignment(episode_id, target.name, ASSIGNMENT_PURGED_LABEL, frozen_label_end)
            )
            continue
        # embargo：分割点后的最初若干根 K 线与上一段尾部序列相关。
        embargo_end = target.start + plan.embargo_delta
        if decision_at < embargo_end:
            assignments.append(
                SplitAssignment(
                    episode_id, target.name, ASSIGNMENT_PURGED_EMBARGO, frozen_label_end
                )
            )
            continue
        assignments.append(
            SplitAssignment(episode_id, target.name, ASSIGNMENT_ELIGIBLE, frozen_label_end)
        )
    assignments.sort(key=lambda item: (item.frozen_label_end_at, item.episode_id))
    return tuple(assignments)


def assignment_counts(assignments: Sequence[SplitAssignment]) -> dict[str, int]:
    counts = dict.fromkeys(ASSIGNMENT_OUTCOMES, 0)
    for item in assignments:
        counts[item.outcome] = counts.get(item.outcome, 0) + 1
    return counts


# ---------------------------------------------------------------------------
# P09.1 试验登记（含失败）
# ---------------------------------------------------------------------------


class AttemptPurpose(str, Enum):
    """尝试目的：只有选参尝试触碰保留集才算污染。"""

    PARAMETER_SELECTION = "parameter_selection"
    FINAL_EVALUATION = "final_evaluation"
    DIAGNOSTIC = "diagnostic"


def _parameter_text(value: Any) -> str:
    if isinstance(value, Decimal):
        return _decimal_text(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        raise TypeError("registry parameters must not use float")
    if isinstance(value, (int, str)):
        return str(value)
    raise TypeError(f"registry parameter values must be Decimal/int/str/bool, got {type(value)}")


def canonical_parameters(parameters: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    """参数规范化：键排序、值字符串化，保证同参数同哈希。"""
    if not isinstance(parameters, Mapping):
        raise TypeError("parameters must be a mapping")
    return tuple(sorted((str(key), _parameter_text(value)) for key, value in parameters.items()))


@dataclass(frozen=True, slots=True)
class ParameterAttempt:
    """一条已登记的参数尝试（成功、失败、未运行都在这里）。"""

    attempt_id: str
    arm: str
    version: str
    parameters: tuple[tuple[str, str], ...]
    sample_start: datetime
    sample_end: datetime
    split: str
    purpose: AttemptPurpose
    outcome: str
    detail: str = ""

    def __post_init__(self) -> None:
        for name in ("attempt_id", "arm", "version"):
            _text(name, getattr(self, name))
        if self.split not in SPLIT_NAMES:
            raise ReplayContractError(f"unknown split {self.split!r}")
        if not isinstance(self.purpose, AttemptPurpose):
            raise TypeError("purpose must be AttemptPurpose")
        if self.outcome not in ATTEMPT_OUTCOMES:
            raise ReplayContractError(
                f"unknown attempt outcome {self.outcome!r}; expected {list(ATTEMPT_OUTCOMES)}"
            )
        start = _utc("sample_start", self.sample_start)
        end = _utc("sample_end", self.sample_end)
        if start >= end:
            raise ReplayContractError("sample_start must be earlier than sample_end")
        object.__setattr__(self, "sample_start", start)
        object.__setattr__(self, "sample_end", end)

    def material(self) -> tuple[str, ...]:
        return (
            self.attempt_id,
            self.arm,
            self.version,
            self.split,
            self.purpose.value,
            self.outcome,
            self.sample_start.isoformat(),
            self.sample_end.isoformat(),
            *(f"{key}={value}" for key, value in self.parameters),
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "attempt_id": self.attempt_id,
            "arm": self.arm,
            "version": self.version,
            "parameters": dict(self.parameters),
            "sample_start": self.sample_start.isoformat(),
            "sample_end": self.sample_end.isoformat(),
            "split": self.split,
            "purpose": self.purpose.value,
            "outcome": self.outcome,
            "detail": self.detail,
        }


@dataclass(frozen=True, slots=True)
class AttemptCoverage:
    """登记覆盖度（G-V01「试验登记覆盖所有参数尝试 100%」）。"""

    required: int
    covered: int
    missing: tuple[str, ...]

    @property
    def complete(self) -> bool:
        return self.required > 0 and not self.missing

    def as_dict(self) -> dict[str, Any]:
        return {
            "required": self.required,
            "covered": self.covered,
            "missing": list(self.missing),
            "complete": self.complete,
        }


class ExperimentRegistry:
    """尝试登记簿：参数/版本/样本区间/划分/目的一次不落。

    设计要点：
    - ``attempt_id`` 由内容寻址（arm/版本/参数/区间/划分/目的/**结果**）。结果进 id，
      所以「同参数失败」与「重试成功」是两条记录，失败不会被静默覆盖；完全相同的登记
      是幂等的（刷新/重放不新增记录）。
    - 不做「只保留成功」过滤：``summary`` 按结果分类计数，失败/未运行同样可见。
    - ``holdout_violations`` 只记录不抛错——污染实验要能被如实报告（并因此卡住晋级），
      而不是让调用方为了出报告而删记录。
    """

    def __init__(self) -> None:
        self._attempts: dict[str, ParameterAttempt] = {}
        self._duplicates = 0

    def register(
        self,
        *,
        arm: str,
        version: str,
        parameters: Mapping[str, Any],
        sample_start: datetime,
        sample_end: datetime,
        split: str,
        purpose: AttemptPurpose,
        outcome: str,
        detail: str = "",
    ) -> ParameterAttempt:
        start = _utc("sample_start", sample_start)
        end = _utc("sample_end", sample_end)
        canonical = canonical_parameters(parameters)
        attempt_id = _digest(
            (
                REPLAY_VERSION,
                _text("arm", arm),
                _text("version", version),
                split,
                purpose.value,
                outcome,
                start.isoformat(),
                end.isoformat(),
                *(f"{key}={value}" for key, value in canonical),
            )
        )
        attempt = ParameterAttempt(
            attempt_id=attempt_id,
            arm=arm,
            version=version,
            parameters=canonical,
            sample_start=start,
            sample_end=end,
            split=split,
            purpose=purpose,
            outcome=outcome,
            detail=detail,
        )
        existing = self._attempts.get(attempt_id)
        if existing is not None:
            # 只有 detail（自由文本备注）允许不同；其余字段由 id 内容寻址保证一致。
            if replace(existing, detail=attempt.detail) != attempt:
                raise ReplayContractError(
                    f"attempt id collision for {attempt_id}: same identity, different content"
                )
            self._duplicates += 1
            return existing
        self._attempts[attempt_id] = attempt
        return attempt

    # -- 查询 -------------------------------------------------------------

    @property
    def attempts(self) -> tuple[ParameterAttempt, ...]:
        return tuple(self._attempts[key] for key in sorted(self._attempts))

    @property
    def duplicate_registrations(self) -> int:
        return self._duplicates

    def ids_for(self, arm: str) -> tuple[str, ...]:
        return tuple(item.attempt_id for item in self.attempts if item.arm == arm)

    def covers(self, required_arms: Iterable[str]) -> AttemptCoverage:
        """按 arm 核对登记覆盖：每个声明要跑的 arm 至少有 1 条登记。

        去重后按字典序：覆盖度报告与哈希不能随调用方传入顺序变化。
        """
        required = tuple(sorted(set(required_arms)))
        registered_arms = {item.arm for item in self._attempts.values()}
        missing = tuple(arm for arm in required if arm not in registered_arms)
        return AttemptCoverage(
            required=len(required),
            covered=len(required) - len(missing),
            missing=missing,
        )

    def selection_attempts(self) -> tuple[ParameterAttempt, ...]:
        return tuple(
            item for item in self.attempts if item.purpose is AttemptPurpose.PARAMETER_SELECTION
        )

    def holdout_violations(self, plan: FrozenSamplePlan) -> tuple[ParameterAttempt, ...]:
        """选参尝试触碰保留集（或写入保留集分区）即污染，逐条留证。"""
        if not isinstance(plan, FrozenSamplePlan):
            raise TypeError("plan must be FrozenSamplePlan")
        holdout_start = plan.holdout.start
        return tuple(
            item
            for item in self.selection_attempts()
            if item.split == SPLIT_HOLDOUT or item.sample_end > holdout_start
        )

    def holdout_untouched(self, plan: FrozenSamplePlan) -> bool:
        return not self.holdout_violations(plan)

    def summary(self) -> dict[str, Any]:
        by_outcome = dict.fromkeys(ATTEMPT_OUTCOMES, 0)
        by_split = dict.fromkeys(SPLIT_NAMES, 0)
        by_arm: dict[str, int] = {}
        for item in self._attempts.values():
            by_outcome[item.outcome] = by_outcome.get(item.outcome, 0) + 1
            by_split[item.split] = by_split.get(item.split, 0) + 1
            by_arm[item.arm] = by_arm.get(item.arm, 0) + 1
        return {
            "total": len(self._attempts),
            "by_outcome": by_outcome,
            "by_split": by_split,
            "by_arm": dict(sorted(by_arm.items())),
            "duplicate_registrations": self._duplicates,
            "failed_or_not_run": sum(
                by_outcome[key]
                for key in (ATTEMPT_FAILED, ATTEMPT_BLOCKED, ATTEMPT_ABORTED, ATTEMPT_NOT_RUN)
            ),
            "fingerprint": self.fingerprint,
        }

    @property
    def fingerprint(self) -> str:
        parts = [REPLAY_VERSION, f"attempts={len(self._attempts)}"]
        for item in self.attempts:
            parts.extend(item.material())
        return _digest(parts)

    def as_dict(self) -> dict[str, Any]:
        return {
            "summary": self.summary(),
            "attempts": [item.as_dict() for item in self.attempts],
        }


# ---------------------------------------------------------------------------
# episode 结果（样本单位 = 独立 episode）
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EpisodeOutcome:
    """一个 arm 在一个 episode 上的模拟结果（不写任何成交/账户事实）。

    ``label_end_at`` 必须按**最长观察期**填写（不是实际提前退出的时刻）：purge 与组合
    重叠判断都依赖这个保守窗口。实际退出时刻放在 ``exit_at``（仅审计用）。

    金额恒等式：``net_pnl = gross_pnl - total_cost``。``gross_pnl`` 是模型成交价下的
    毛收益，``total_cost`` 是费用 + 滑点 + 资金费（按报告币种折算）。R 的分母是
    **事前后冻结的总风险预算**，零预算的 episode 不可计算 R（计入 zero budget 计数）。
    """

    episode_id: str
    arm: str
    decision_at: datetime
    label_end_at: datetime
    gross_pnl: Decimal
    total_cost: Decimal
    risk_budget: Decimal
    status: str = ATTEMPT_COMPLETED
    mae_r: Decimal | None = None
    mfe_r: Decimal | None = None
    exit_at: datetime | None = None
    #: 决策所依据的 ``service.WorkspaceResult``（可选）：业务哈希复用 content_fingerprint。
    source_result: WorkspaceResult | None = None

    def __post_init__(self) -> None:
        _text("episode_id", self.episode_id)
        _text("arm", self.arm)
        if not isinstance(self.status, str) or not self.status.strip():
            raise ReplayContractError("status must be a non-empty string")
        decision_at = _utc("decision_at", self.decision_at)
        label_end_at = _utc("label_end_at", self.label_end_at)
        if decision_at >= label_end_at:
            raise ReplayContractError(
                f"episode {self.episode_id}: decision_at must be earlier than label_end_at"
            )
        gross = _decimal("gross_pnl", self.gross_pnl)
        cost = _non_negative_decimal("total_cost", self.total_cost)
        risk = _decimal("risk_budget", self.risk_budget)
        if risk < 0:
            raise ReplayContractError(f"risk_budget must be >= 0, got {risk}")
        mae = None if self.mae_r is None else _non_negative_decimal("mae_r", self.mae_r)
        mfe = None if self.mfe_r is None else _non_negative_decimal("mfe_r", self.mfe_r)
        exit_at = None
        if self.exit_at is not None:
            exit_at = _utc("exit_at", self.exit_at)
            if not decision_at <= exit_at <= label_end_at:
                raise ReplayContractError(
                    f"episode {self.episode_id}: exit_at {exit_at.isoformat()} must lie inside "
                    f"[decision_at, label_end_at]"
                )
        if self.source_result is not None and not isinstance(self.source_result, WorkspaceResult):
            raise TypeError("source_result must be WorkspaceResult")
        object.__setattr__(self, "decision_at", decision_at)
        object.__setattr__(self, "label_end_at", label_end_at)
        object.__setattr__(self, "gross_pnl", gross)
        object.__setattr__(self, "total_cost", cost)
        object.__setattr__(self, "risk_budget", risk)
        object.__setattr__(self, "mae_r", mae)
        object.__setattr__(self, "mfe_r", mfe)
        object.__setattr__(self, "exit_at", exit_at)

    # -- 视图 -------------------------------------------------------------

    @property
    def observed(self) -> bool:
        return self.status in OBSERVED_STATUSES

    @property
    def net_pnl(self) -> Decimal:
        return self.gross_pnl - self.total_cost

    @property
    def win(self) -> bool | None:
        """净 R > 0 才算盈利；未知结果不参与。"""
        r = self.net_r
        return None if r is None else r > 0

    @property
    def net_r(self) -> Decimal | None:
        return self.r_at_cost_multiplier(_ONE)

    def r_at_cost_multiplier(self, multiplier: Decimal) -> Decimal | None:
        """任意成本倍数下的净 R；零/负风险预算时不可计算。"""
        factor = _decimal("cost_multiplier", multiplier)
        if self.risk_budget <= 0:
            return None
        with localcontext() as context:
            context.prec = _WORKING_PRECISION
            return (self.gross_pnl - factor * self.total_cost) / self.risk_budget

    @property
    def decision_fingerprint(self) -> str | None:
        """决策快照的业务哈希；无 ``source_result`` 时为 None（不伪造）。"""
        if self.source_result is None:
            return None
        return content_fingerprint(self.source_result)

    def material(self) -> tuple[str, ...]:
        fingerprint = self.decision_fingerprint
        return (
            self.episode_id,
            self.arm,
            self.decision_at.isoformat(),
            self.label_end_at.isoformat(),
            _decimal_text(self.gross_pnl),
            _decimal_text(self.total_cost),
            _decimal_text(self.risk_budget),
            self.status,
            "" if self.mae_r is None else _decimal_text(self.mae_r),
            "" if self.mfe_r is None else _decimal_text(self.mfe_r),
            "" if fingerprint is None else fingerprint,
        )

    def as_dict(self) -> dict[str, Any]:
        r = self.net_r
        return {
            "episode_id": self.episode_id,
            "arm": self.arm,
            "decision_at": self.decision_at.isoformat(),
            "label_end_at": self.label_end_at.isoformat(),
            "gross_pnl": _decimal_text(self.gross_pnl),
            "total_cost": _decimal_text(self.total_cost),
            "net_pnl": _decimal_text(self.net_pnl),
            "risk_budget": _decimal_text(self.risk_budget),
            "net_r": None if r is None else _decimal_text(r),
            "status": self.status,
            "observed": self.observed,
            "mae_r": None if self.mae_r is None else _decimal_text(self.mae_r),
            "mfe_r": None if self.mfe_r is None else _decimal_text(self.mfe_r),
            "decision_fingerprint": self.decision_fingerprint,
        }


def _validate_outcomes(outcomes: Sequence[EpisodeOutcome]) -> dict[str, tuple[datetime, datetime]]:
    """拒绝重复样本与跨 arm 时钟不一致（G-V03 配对前提）。"""
    seen: set[tuple[str, str]] = set()
    for outcome in outcomes:
        if not isinstance(outcome, EpisodeOutcome):
            raise TypeError(f"outcomes items must be EpisodeOutcome, got {type(outcome).__name__}")
        key = (outcome.arm, outcome.episode_id)
        if key in seen:
            raise ReplayContractError(
                f"duplicate outcome for arm {outcome.arm!r} episode {outcome.episode_id!r}: "
                "retries and partial exits must fold into one independent episode"
            )
        seen.add(key)
    return _episode_clocks(outcomes)


def _rows_by_arm(
    outcomes: Sequence[EpisodeOutcome], assignments: Sequence[SplitAssignment]
) -> dict[str, dict[str, EpisodeOutcome]]:
    eligible = {item.episode_id for item in assignments if item.outcome == ASSIGNMENT_ELIGIBLE}
    table: dict[str, dict[str, EpisodeOutcome]] = {}
    for outcome in outcomes:
        if outcome.episode_id not in eligible:
            continue
        table.setdefault(outcome.arm, {})[outcome.episode_id] = outcome
    return table


# ---------------------------------------------------------------------------
# P09.3 / G-V04 统计（样本量 + 不确定性）
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StatisticsPolicy:
    """统计口径：样本阈值、bootstrap 参数、尾部定义。

    阈值直接取 ``rule_grades`` 的常量，避免本模块另立一套「多少样本算够」。
    """

    minimum_independent_episodes: int = MIN_INDEPENDENT_EPISODES
    minimum_evaluation_windows: int = MIN_EVALUATION_WINDOWS
    bootstrap_iterations: int = DEFAULT_BOOTSTRAP_ITERATIONS
    bootstrap_seed: int = DEFAULT_BOOTSTRAP_SEED
    block_episodes: int = DEFAULT_BLOCK_EPISODES
    alpha: Decimal = DEFAULT_ALPHA
    tail_fraction: Decimal = DEFAULT_TAIL_FRACTION
    version: str = STATISTICS_POLICY_VERSION

    def __post_init__(self) -> None:
        _integer("minimum_independent_episodes", self.minimum_independent_episodes, minimum=1)
        _integer("minimum_evaluation_windows", self.minimum_evaluation_windows, minimum=1)
        _integer("bootstrap_iterations", self.bootstrap_iterations, minimum=1)
        _integer("bootstrap_seed", self.bootstrap_seed, minimum=0)
        _integer("block_episodes", self.block_episodes, minimum=1)
        alpha = _decimal("alpha", self.alpha)
        if not _ZERO < alpha < _ONE:
            raise ReplayContractError(f"alpha must be in (0, 1), got {alpha}")
        tail = _decimal("tail_fraction", self.tail_fraction)
        if not _ZERO < tail <= _ONE:
            raise ReplayContractError(f"tail_fraction must be in (0, 1], got {tail}")
        _text("version", self.version)

    def material(self) -> tuple[str, ...]:
        return (
            self.version,
            str(self.minimum_independent_episodes),
            str(self.minimum_evaluation_windows),
            str(self.bootstrap_iterations),
            str(self.bootstrap_seed),
            str(self.block_episodes),
            _decimal_text(self.alpha),
            _decimal_text(self.tail_fraction),
        )

    @property
    def fingerprint(self) -> str:
        return _digest(self.material())


DEFAULT_STATISTICS_POLICY = StatisticsPolicy()


@dataclass(frozen=True, slots=True)
class BootstrapInterval:
    """按 episode 分块 bootstrap 的区间（固定种子 ⇒ 同输入同区间）。"""

    point: Decimal
    lower: Decimal
    upper: Decimal
    iterations: int
    seed: int
    block_episodes: int
    alpha: Decimal

    def as_dict(self) -> dict[str, Any]:
        return {
            "point": _decimal_text(self.point),
            "lower": _decimal_text(self.lower),
            "upper": _decimal_text(self.upper),
            "iterations": self.iterations,
            "seed": self.seed,
            "block_episodes": self.block_episodes,
            "alpha": _decimal_text(self.alpha),
        }


@dataclass(frozen=True, slots=True)
class RStatistics:
    """一组 episode 的 R 统计（永远带样本量与不确定性）。

    ``status == insufficient_sample`` 时：``win_rate``/``win_rate_interval`` 为 None，
    ``probability_evaluation`` 固定 ``not_calibrated``，``edge_claim`` 固定 ``none``。
    这是 G-V04「统计依据不足时获利概率/已验证优势声明为 0」的代码化。
    """

    status: str
    sample_size: int
    unknown_count: int
    zero_risk_budget_count: int
    independent_episodes: int
    overlap_pairs: int
    mean_r: Decimal | None
    mean_interval: BootstrapInterval | None
    mean_stderr: Decimal | None
    tail_mean_r: Decimal | None
    tail_interval: BootstrapInterval | None
    worst_r: Decimal | None
    win_rate: Decimal | None
    win_rate_interval: BootstrapInterval | None
    mae_sample_size: int
    mean_mae_r: Decimal | None
    mae_stderr: Decimal | None
    mfe_sample_size: int
    mean_mfe_r: Decimal | None
    mfe_stderr: Decimal | None
    policy_version: str = STATISTICS_POLICY_VERSION
    probability_evaluation: str = "not_calibrated"
    edge_claim: str = "none"

    @property
    def sufficient(self) -> bool:
        return self.status == STATISTICS_SUFFICIENT

    def material(self) -> tuple[str, ...]:
        """稳定标量序列（进入组合报告哈希；不含浮点与执行时刻）。"""

        def _text_or_empty(value: Decimal | None) -> str:
            return "" if value is None else _decimal_text(value)

        interval_parts: list[str] = []
        for interval in (self.mean_interval, self.tail_interval, self.win_rate_interval):
            if interval is None:
                interval_parts.append("")
            else:
                interval_parts.extend(
                    (
                        _decimal_text(interval.lower),
                        _decimal_text(interval.upper),
                        str(interval.iterations),
                        str(interval.seed),
                    )
                )
        return (
            self.policy_version,
            self.status,
            str(self.sample_size),
            str(self.unknown_count),
            str(self.zero_risk_budget_count),
            str(self.independent_episodes),
            str(self.overlap_pairs),
            _text_or_empty(self.mean_r),
            _text_or_empty(self.tail_mean_r),
            _text_or_empty(self.worst_r),
            _text_or_empty(self.win_rate),
            str(self.mae_sample_size),
            _text_or_empty(self.mean_mae_r),
            str(self.mfe_sample_size),
            _text_or_empty(self.mean_mfe_r),
            *interval_parts,
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "sample_size": self.sample_size,
            "unknown_count": self.unknown_count,
            "zero_risk_budget_count": self.zero_risk_budget_count,
            "independent_episodes": self.independent_episodes,
            "overlap_pairs": self.overlap_pairs,
            "mean_r": None if self.mean_r is None else _decimal_text(self.mean_r),
            "mean_interval": None if self.mean_interval is None else self.mean_interval.as_dict(),
            "mean_stderr": None if self.mean_stderr is None else _decimal_text(self.mean_stderr),
            "tail_mean_r": None if self.tail_mean_r is None else _decimal_text(self.tail_mean_r),
            "tail_interval": None if self.tail_interval is None else self.tail_interval.as_dict(),
            "worst_r": None if self.worst_r is None else _decimal_text(self.worst_r),
            "win_rate": None if self.win_rate is None else _decimal_text(self.win_rate),
            "win_rate_interval": (
                None if self.win_rate_interval is None else self.win_rate_interval.as_dict()
            ),
            "mae_sample_size": self.mae_sample_size,
            "mean_mae_r": None if self.mean_mae_r is None else _decimal_text(self.mean_mae_r),
            "mae_stderr": None if self.mae_stderr is None else _decimal_text(self.mae_stderr),
            "mfe_sample_size": self.mfe_sample_size,
            "mean_mfe_r": None if self.mean_mfe_r is None else _decimal_text(self.mean_mfe_r),
            "mfe_stderr": None if self.mfe_stderr is None else _decimal_text(self.mfe_stderr),
            "probability_evaluation": self.probability_evaluation,
            "edge_claim": self.edge_claim,
            "policy_version": self.policy_version,
        }


@dataclass(frozen=True, slots=True)
class CostStressReport:
    """2 倍（或任意倍数）成本压力下的 R 变化。

    ``stressed_net = gross - multiplier * total_cost``：逐 episode 重算再统计，不是
    把总费用乘个系数贴到均值上（后者会掩盖「毛利正、费用翻倍后转负」的个体）。
    """

    multiplier: Decimal
    status: str
    sample_size: int
    unknown_count: int
    base_mean_r: Decimal | None
    base_tail_mean_r: Decimal | None
    stressed_mean_r: Decimal | None
    stressed_interval: BootstrapInterval | None
    stressed_tail_mean_r: Decimal | None
    delta_mean_r: Decimal | None
    delta_interval: BootstrapInterval | None
    positive_point_estimate: bool | None
    policy_version: str = STATISTICS_POLICY_VERSION

    def as_dict(self) -> dict[str, Any]:
        return {
            "multiplier": _decimal_text(self.multiplier),
            "status": self.status,
            "sample_size": self.sample_size,
            "unknown_count": self.unknown_count,
            "base_mean_r": None if self.base_mean_r is None else _decimal_text(self.base_mean_r),
            "base_tail_mean_r": (
                None if self.base_tail_mean_r is None else _decimal_text(self.base_tail_mean_r)
            ),
            "stressed_mean_r": (
                None if self.stressed_mean_r is None else _decimal_text(self.stressed_mean_r)
            ),
            "stressed_interval": (
                None if self.stressed_interval is None else self.stressed_interval.as_dict()
            ),
            "stressed_tail_mean_r": (
                None
                if self.stressed_tail_mean_r is None
                else _decimal_text(self.stressed_tail_mean_r)
            ),
            "delta_mean_r": None if self.delta_mean_r is None else _decimal_text(self.delta_mean_r),
            "delta_interval": (
                None if self.delta_interval is None else self.delta_interval.as_dict()
            ),
            "positive_point_estimate": self.positive_point_estimate,
            "policy_version": self.policy_version,
        }


def _mean(values: Sequence[Decimal]) -> Decimal:
    with localcontext() as context:
        context.prec = _WORKING_PRECISION
        return sum(values, _ZERO) / len(values)


def _stderr(values: Sequence[Decimal]) -> Decimal | None:
    """样本均值标准误（解析口径，用于 MAE/MFE 这类不需要块重采样的量）。"""
    count = len(values)
    if count < 2:
        return None
    with localcontext() as context:
        context.prec = _WORKING_PRECISION
        mean = sum(values, _ZERO) / count
        variance = sum(((value - mean) ** 2 for value in values), _ZERO) / (count - 1)
        return variance.sqrt() / Decimal(count).sqrt()


def _percentile(ordered: Sequence[Decimal], q: Decimal) -> Decimal:
    """最近秩分位数（确定性；不插值，避免负尾部被插值抹平）。"""
    if not ordered:
        raise ReplayContractError("percentile of empty sequence")
    if len(ordered) == 1:
        return ordered[0]
    index = (Decimal(len(ordered) - 1) * q).to_integral_value(rounding=ROUND_HALF_UP)
    return ordered[int(index)]


def _block_resample(values: Sequence[Decimal], policy: StatisticsPolicy) -> list[list[Decimal]]:
    """按 episode 分块的循环 bootstrap 重采样（固定种子，块长冻结）。"""
    count = len(values)
    block = min(policy.block_episodes, count)
    blocks = -(-count // block)  # ceil(count / block)，纯整数运算
    rng = random.Random(policy.bootstrap_seed)
    samples: list[list[Decimal]] = []
    for _ in range(policy.bootstrap_iterations):
        drawn: list[Decimal] = []
        for _block in range(blocks):
            start = rng.randrange(count)
            drawn.extend(values[(start + offset) % count] for offset in range(block))
        samples.append(drawn[:count])
    return samples


def _bootstrap_value_intervals(
    values: Sequence[Decimal], wins: Sequence[Decimal], policy: StatisticsPolicy
) -> tuple[BootstrapInterval, BootstrapInterval, BootstrapInterval]:
    """一次重采样同时给出均值、下尾均值与胜率区间（省掉三遍遍历）。

    ``wins`` 是与 ``values`` 逐位对齐的 0/1 标记；重采样必须按**同一批索引**取两者，
    否则胜率区间会与均值区间来自不同的重排样本。
    """
    count = len(values)
    if len(wins) != count:
        raise ReplayContractError("wins must align with values one-to-one")
    pair_samples = _block_resample_pair(values, wins, policy)
    tail_size = max(
        1,
        int((Decimal(count) * policy.tail_fraction).to_integral_value(rounding=ROUND_FLOOR)),
    )
    lower_q = policy.alpha / Decimal(2)
    upper_q = _ONE - lower_q
    means: list[Decimal] = []
    tails: list[Decimal] = []
    rates: list[Decimal] = []
    with localcontext() as context:
        context.prec = _WORKING_PRECISION
        for sample_values, sample_wins in pair_samples:
            means.append(sum(sample_values, _ZERO) / count)
            tails.append(sum(heapq.nsmallest(tail_size, sample_values), _ZERO) / tail_size)
            rates.append(sum(sample_wins, _ZERO) / count)
    means.sort()
    tails.sort()
    rates.sort()
    common = {
        "iterations": policy.bootstrap_iterations,
        "seed": policy.bootstrap_seed,
        "block_episodes": min(policy.block_episodes, count),
        "alpha": policy.alpha,
    }
    with localcontext() as context:
        context.prec = _WORKING_PRECISION
        point = sum(values, _ZERO) / count
        tail_point = sum(heapq.nsmallest(tail_size, values), _ZERO) / tail_size
        rate_point = sum(wins, _ZERO) / count
    return (
        BootstrapInterval(
            point=point,
            lower=_percentile(means, lower_q),
            upper=_percentile(means, upper_q),
            **common,
        ),
        BootstrapInterval(
            point=tail_point,
            lower=_percentile(tails, lower_q),
            upper=_percentile(tails, upper_q),
            **common,
        ),
        BootstrapInterval(
            point=rate_point,
            lower=_percentile(rates, lower_q),
            upper=_percentile(rates, upper_q),
            **common,
        ),
    )


def _block_resample_pair(
    values: Sequence[Decimal], wins: Sequence[Decimal], policy: StatisticsPolicy
) -> list[tuple[list[Decimal], list[Decimal]]]:
    """成对块重采样：值样本与胜率标记用同一批索引，保证两者同源。"""
    count = len(values)
    block = min(policy.block_episodes, count)
    blocks = -(-count // block)
    rng = random.Random(policy.bootstrap_seed)
    samples: list[tuple[list[Decimal], list[Decimal]]] = []
    for _ in range(policy.bootstrap_iterations):
        indices: list[int] = []
        for _block in range(blocks):
            start = rng.randrange(count)
            indices.extend((start + offset) % count for offset in range(block))
        indices = indices[:count]
        samples.append(([values[index] for index in indices], [wins[index] for index in indices]))
    return samples


def _independent_groups(rows: Sequence[EpisodeOutcome]) -> int:
    """按时间贪心分组：重叠的 episode 只算一个独立簇。"""
    ordered = sorted(rows, key=lambda item: (item.decision_at, item.episode_id))
    groups = 0
    last_end: datetime | None = None
    for row in ordered:
        if last_end is None or row.decision_at >= last_end:
            groups += 1
            last_end = row.label_end_at
        else:
            last_end = max(last_end, row.label_end_at)
    return groups


def _overlap_pairs(rows: Sequence[EpisodeOutcome]) -> int:
    """半开区间重叠对数：``decision_at < 对方 label_end_at`` 且对方 ``decision_at`` 更早。"""
    ordered = sorted(rows, key=lambda item: (item.decision_at, item.episode_id))
    ends: list[datetime] = []
    pairs = 0
    for row in ordered:
        # ends 里 <= decision_at 的已结束；剩下的都与本区间重叠（半开区间允许相接）。
        pairs += len(ends) - bisect_right(ends, row.decision_at)
        insort(ends, row.label_end_at)
    return pairs


def _statistics(
    rows: Sequence[EpisodeOutcome],
    policy: StatisticsPolicy,
    *,
    cost_multiplier: Decimal,
    unknown_count: int,
) -> RStatistics:
    """对一组已入库的 episode 结果计算 R 统计（含样本量与不确定性）。

    ``unknown_count`` 是「该 arm 在样本池里完全没有结果」的 episode 数（由调用方按
    划分样本池算好）；本函数自己再补上「有记录但不是 completed/no_trade」的那些，
    两者相加才是完整的未知数——未知样本既不能算进分母，也不能被静默丢掉。
    """
    if not isinstance(policy, StatisticsPolicy):
        raise TypeError("policy must be StatisticsPolicy")
    observations: list[tuple[EpisodeOutcome, Decimal]] = []
    zero_budget = 0
    unobserved = 0
    for row in rows:
        if not row.observed:
            unobserved += 1
            continue
        r = row.r_at_cost_multiplier(cost_multiplier)
        if r is None:
            zero_budget += 1
            continue
        observations.append((row, r))
    unknown_total = unknown_count + unobserved
    if not observations:
        return RStatistics(
            status=STATISTICS_INSUFFICIENT,
            sample_size=0,
            unknown_count=unknown_total,
            zero_risk_budget_count=zero_budget,
            independent_episodes=0,
            overlap_pairs=0,
            mean_r=None,
            mean_interval=None,
            mean_stderr=None,
            tail_mean_r=None,
            tail_interval=None,
            worst_r=None,
            win_rate=None,
            win_rate_interval=None,
            mae_sample_size=0,
            mean_mae_r=None,
            mae_stderr=None,
            mfe_sample_size=0,
            mean_mfe_r=None,
            mfe_stderr=None,
            policy_version=policy.version,
        )
    ordered = sorted(observations, key=lambda item: (item[0].decision_at, item[0].episode_id))
    values = [item[1] for item in ordered]
    rows_ordered = [item[0] for item in ordered]
    independent = _independent_groups(rows_ordered)
    sufficient = independent >= policy.minimum_independent_episodes
    wins = [_ONE if value > 0 else _ZERO for value in values]
    mean_interval, tail_interval, rate_interval = _bootstrap_value_intervals(values, wins, policy)
    mae_values = [row.mae_r for row in rows_ordered if row.mae_r is not None]
    mfe_values = [row.mfe_r for row in rows_ordered if row.mfe_r is not None]
    return RStatistics(
        status=STATISTICS_SUFFICIENT if sufficient else STATISTICS_INSUFFICIENT,
        sample_size=len(values),
        unknown_count=unknown_total,
        zero_risk_budget_count=zero_budget,
        independent_episodes=independent,
        overlap_pairs=_overlap_pairs(rows_ordered),
        mean_r=mean_interval.point,
        mean_interval=mean_interval,
        mean_stderr=_stderr(values),
        tail_mean_r=tail_interval.point,
        tail_interval=tail_interval,
        worst_r=min(values),
        # 概率类指标只在样本足够时给出；不足时保持 None（G-V04）。
        win_rate=rate_interval.point if sufficient else None,
        win_rate_interval=rate_interval if sufficient else None,
        mae_sample_size=len(mae_values),
        mean_mae_r=_mean(mae_values) if mae_values else None,
        mae_stderr=_stderr(mae_values),
        mfe_sample_size=len(mfe_values),
        mean_mfe_r=_mean(mfe_values) if mfe_values else None,
        mfe_stderr=_stderr(mfe_values),
        policy_version=policy.version,
    )


def _cost_stress(
    rows: Sequence[EpisodeOutcome],
    policy: StatisticsPolicy,
    *,
    multiplier: Decimal,
    unknown_count: int,
) -> CostStressReport:
    """2 倍成本压力：逐 episode 重算净额，再统计均值/尾部/区间。"""
    factor = _decimal("cost_stress_multiplier", multiplier)
    if factor < 1:
        raise ReplayContractError(f"cost stress multiplier must be >= 1, got {factor}")
    base = _statistics(rows, policy, cost_multiplier=_ONE, unknown_count=unknown_count)
    stressed = _statistics(rows, policy, cost_multiplier=factor, unknown_count=unknown_count)
    deltas = [
        value_stressed - value_base
        for value_base, value_stressed in zip(
            _ordered_values(rows, _ONE), _ordered_values(rows, factor), strict=True
        )
    ]
    delta_interval = None
    if deltas:
        interval, _tail, _rate = _bootstrap_value_intervals(
            deltas, [_ONE if value > 0 else _ZERO for value in deltas], policy
        )
        delta_interval = interval
    return CostStressReport(
        multiplier=factor,
        status=base.status,
        sample_size=base.sample_size,
        unknown_count=base.unknown_count,
        base_mean_r=base.mean_r,
        base_tail_mean_r=base.tail_mean_r,
        stressed_mean_r=stressed.mean_r,
        stressed_interval=stressed.mean_interval,
        stressed_tail_mean_r=stressed.tail_mean_r,
        delta_mean_r=delta_interval.point if delta_interval is not None else None,
        delta_interval=delta_interval,
        positive_point_estimate=(None if stressed.mean_r is None else stressed.mean_r > 0),
        policy_version=policy.version,
    )


def _ordered_values(rows: Sequence[EpisodeOutcome], multiplier: Decimal) -> list[Decimal]:
    """按 (decision_at, episode_id) 排序的 R 序列；只含有正风险预算的观测样本。

    ``_cost_stress`` 的 base/stressed/delta 三个序列必须同序，否则逐位相减会错配。
    """
    ordered = sorted(
        (row for row in rows if row.observed and row.risk_budget > 0),
        key=lambda item: (item.decision_at, item.episode_id),
    )
    resolved = (row.r_at_cost_multiplier(multiplier) for row in ordered)
    return [value for value in resolved if value is not None]


# ---------------------------------------------------------------------------
# P09.2 逐模块消融与证据独立性
# ---------------------------------------------------------------------------


def plus_arm(module: str) -> str:
    return f"baseline_plus_{module}"


def minus_arm(module: str) -> str:
    return f"full_model_minus_{module}"


@dataclass(frozen=True, slots=True)
class EvidenceIndependence:
    """证据族独立性：同族重复指标不增加独立证据（不堆确认数量）。"""

    claimed_keys: tuple[str, ...]
    families: tuple[str, ...]
    duplicate_keys: tuple[str, ...]

    @property
    def stacked_count(self) -> int:
        return len(self.claimed_keys)

    @property
    def independent_count(self) -> int:
        return len(self.families)

    @property
    def inflated(self) -> bool:
        """声称的确认数量大于独立证据数量 ⇒ 被重复指标灌水。"""
        return self.stacked_count > self.independent_count

    def as_dict(self) -> dict[str, Any]:
        return {
            "claimed_keys": list(self.claimed_keys),
            "families": list(self.families),
            "duplicate_keys": list(self.duplicate_keys),
            "stacked_count": self.stacked_count,
            "independent_count": self.independent_count,
            "inflated": self.inflated,
        }


def evidence_independence(keys: Iterable[str]) -> EvidenceIndependence:
    """把指标键折叠成证据族；未登记的键各自成为独立族（不猜测同族）。"""
    claimed: list[str] = []
    families: list[str] = []
    duplicates: list[str] = []
    for raw in keys:
        key = _text("evidence key", raw).strip().lower()
        claimed.append(key)
        family = EVIDENCE_FAMILY_BY_KEY.get(key, key)
        if family in families:
            duplicates.append(key)
            continue
        families.append(family)
    return EvidenceIndependence(
        claimed_keys=tuple(claimed),
        families=tuple(families),
        duplicate_keys=tuple(duplicates),
    )


@dataclass(frozen=True, slots=True)
class PairedComparison:
    """同 episode 配对差值（``value - reference``），带独立样本数与区间。"""

    label: str
    reference_arm: str
    candidate_arm: str
    n_pairs: int
    independent_pairs: int
    mean_delta_r: Decimal | None
    interval: BootstrapInterval | None
    status: str

    @property
    def sufficient(self) -> bool:
        return self.status == STATISTICS_SUFFICIENT

    def as_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "reference_arm": self.reference_arm,
            "candidate_arm": self.candidate_arm,
            "n_pairs": self.n_pairs,
            "independent_pairs": self.independent_pairs,
            "mean_delta_r": None if self.mean_delta_r is None else _decimal_text(self.mean_delta_r),
            "interval": None if self.interval is None else self.interval.as_dict(),
            "status": self.status,
            "edge_claim": "none",
        }


@dataclass(frozen=True, slots=True)
class ArmComparison:
    """消融三组中的一组：arm 名称 + 登记 + 统计。"""

    role: str
    arm: str
    attempt_ids: tuple[str, ...]
    statistics: RStatistics

    def as_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "arm": self.arm,
            "attempt_ids": list(self.attempt_ids),
            "statistics": self.statistics.as_dict(),
        }


@dataclass(frozen=True, slots=True)
class ModuleAblation:
    """一个增强模块的三组登记比较与两个配对效应。"""

    module: str
    comparisons: tuple[ArmComparison, ...]
    add_effect: PairedComparison
    removal_effect: PairedComparison
    registered: bool
    note: str = "three_registered_arms_same_episode_paired"

    def as_dict(self) -> dict[str, Any]:
        return {
            "module": self.module,
            "comparisons": [item.as_dict() for item in self.comparisons],
            "add_effect": self.add_effect.as_dict(),
            "removal_effect": self.removal_effect.as_dict(),
            "registered": self.registered,
            "note": self.note,
        }


def _paired_delta(
    rows_by_arm: Mapping[str, Mapping[str, EpisodeOutcome]],
    *,
    reference_arm: str,
    candidate_arm: str,
    label: str,
    policy: StatisticsPolicy,
) -> PairedComparison:
    reference = rows_by_arm.get(reference_arm, {})
    candidate = rows_by_arm.get(candidate_arm, {})
    pairs: list[tuple[EpisodeOutcome, Decimal]] = []
    missing = 0
    for episode_id in sorted(set(reference) | set(candidate)):
        left = reference.get(episode_id)
        right = candidate.get(episode_id)
        if left is None or right is None or not left.observed or not right.observed:
            missing += 1
            continue
        left_r = left.net_r
        right_r = right.net_r
        if left_r is None or right_r is None:
            missing += 1
            continue
        pairs.append((right, right_r - left_r))
    if not pairs:
        return PairedComparison(
            label=label,
            reference_arm=reference_arm,
            candidate_arm=candidate_arm,
            n_pairs=0,
            independent_pairs=0,
            mean_delta_r=None,
            interval=None,
            status=STATISTICS_INSUFFICIENT,
        )
    ordered = sorted(pairs, key=lambda item: (item[0].decision_at, item[0].episode_id))
    deltas = [item[1] for item in ordered]
    interval, _tail, _rate = _bootstrap_value_intervals(
        deltas, [_ONE if value > 0 else _ZERO for value in deltas], policy
    )
    independent = _independent_groups([item[0] for item in ordered])
    return PairedComparison(
        label=label,
        reference_arm=reference_arm,
        candidate_arm=candidate_arm,
        n_pairs=len(deltas),
        independent_pairs=independent,
        mean_delta_r=interval.point,
        interval=interval,
        status=(
            STATISTICS_SUFFICIENT
            if independent >= policy.minimum_independent_episodes
            else STATISTICS_INSUFFICIENT
        ),
    )


# ---------------------------------------------------------------------------
# 组合回放：预算竞争与「不伪造净值」
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PlanRequest:
    """一个待竞争额度的计划（风险额 = 该 episode 事前冻结的风险预算）。"""

    plan_id: str
    episode_id: str
    horizon: str
    market: Market
    risk_amount: Decimal
    decision_at: datetime
    label_end_at: datetime
    margin_amount: Decimal = _ZERO
    priority: int = 0

    def __post_init__(self) -> None:
        for name in ("plan_id", "episode_id"):
            _text(name, getattr(self, name))
        if self.horizon not in TRADING_HORIZONS:
            raise ReplayContractError(
                f"unknown horizon {self.horizon!r}; expected {list(TRADING_HORIZONS)}"
            )
        try:
            market = Market(self.market)
        except ValueError as error:
            raise ReplayContractError(f"invalid market: {error}") from None
        risk = _positive_decimal("risk_amount", self.risk_amount)
        margin = _non_negative_decimal("margin_amount", self.margin_amount)
        _integer("priority", self.priority)
        decision_at = _utc("decision_at", self.decision_at)
        label_end_at = _utc("label_end_at", self.label_end_at)
        if decision_at >= label_end_at:
            raise ReplayContractError("plan decision_at must be earlier than label_end_at")
        object.__setattr__(self, "market", market)
        object.__setattr__(self, "risk_amount", risk)
        object.__setattr__(self, "margin_amount", margin)
        object.__setattr__(self, "decision_at", decision_at)
        object.__setattr__(self, "label_end_at", label_end_at)


@dataclass(frozen=True, slots=True)
class DescriptiveCurve:
    """顺序 episode 的描述性累计 R——**不是账户净值曲线**。

    没有完整现金流/价格路径账本时，年化与最大回撤不可计算（验收矩阵 §8 第 5 条）。
    重叠 episode 一律拒绝汇总：``cumulative_r=None`` 且状态为
    ``blocked_overlapping_episodes``。
    """

    status: str
    cumulative_r: Decimal | None
    points: tuple[tuple[str, Decimal], ...]
    overlapping_pairs: int
    reason: str
    is_account_equity_curve: bool = False
    may_report_annualized: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "cumulative_r": (
                None if self.cumulative_r is None else _decimal_text(self.cumulative_r)
            ),
            "points": [[episode_id, _decimal_text(value)] for episode_id, value in self.points],
            "overlapping_pairs": self.overlapping_pairs,
            "reason": self.reason,
            "is_account_equity_curve": self.is_account_equity_curve,
            "may_report_annualized": self.may_report_annualized,
        }


def descriptive_curve(
    outcomes: Sequence[EpisodeOutcome], *, cost_multiplier: Decimal = _ONE
) -> DescriptiveCurve:
    """按时间顺序累计 R；有任何重叠或未知结果都不出净值。"""
    seen: set[str] = set()
    for outcome in outcomes:
        if outcome.episode_id in seen:
            raise ReplayContractError(
                f"duplicate episode {outcome.episode_id!r} in curve: independent episodes only"
            )
        seen.add(outcome.episode_id)
    if any(not item.observed for item in outcomes):
        return DescriptiveCurve(
            status="blocked_incomplete_outcomes",
            cumulative_r=None,
            points=(),
            overlapping_pairs=0,
            reason="unknown_or_open_episode_cannot_be_valued",
        )
    ordered = sorted(outcomes, key=lambda item: (item.decision_at, item.episode_id))
    pairs = _overlap_pairs(ordered)
    if pairs:
        return DescriptiveCurve(
            status="blocked_overlapping_episodes",
            cumulative_r=None,
            points=(),
            overlapping_pairs=pairs,
            reason="overlapping_opportunities_must_not_be_summed_into_net_value",
        )
    running = _ZERO
    points: list[tuple[str, Decimal]] = []
    with localcontext() as context:
        context.prec = _WORKING_PRECISION
        for item in ordered:
            value = item.r_at_cost_multiplier(cost_multiplier)
            if value is None:
                return DescriptiveCurve(
                    status="blocked_zero_risk_budget",
                    cumulative_r=None,
                    points=(),
                    overlapping_pairs=0,
                    reason="zero_risk_budget_cannot_produce_r",
                )
            running += value
            points.append((item.episode_id, running))
    return DescriptiveCurve(
        status="descriptive_only_not_account_return",
        cumulative_r=running,
        points=tuple(points),
        overlapping_pairs=0,
        reason="no_full_cashflow_ledger_so_annualized_and_drawdown_are_not_reported",
    )


@dataclass(frozen=True, slots=True)
class PortfolioReplayReport:
    """多计划共享预算的组合回放（预算竞争 + 不伪造账户收益）。

    统计与描述性累计一律用**基准成本**；2 倍成本压力单列在 ``cost_stress`` 里，
    避免「合计用一种成本、区间用另一种成本」的口径错配。
    """

    status: str
    arm: str
    granted_plan_ids: tuple[str, ...]
    rejected_plan_ids: tuple[str, ...]
    rejected_reason_counts: tuple[tuple[str, int], ...]
    unresolved_plan_ids: tuple[str, ...]
    granted_risk: Decimal
    global_risk_remaining: Decimal | None
    conservation_ok: bool
    budget_competition_applied: bool
    funded_sum_r: Decimal | None
    funded_sum_reason: str
    overlapping_granted_pairs: int
    curve: DescriptiveCurve
    statistics: RStatistics
    cost_stress: CostStressReport
    selection_effect: str
    composite_equity_curve: str
    annualized_return: None = None
    max_drawdown: None = None
    authority: str = "none"
    business_hash: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "business_hash", _digest(self.material()))

    def material(self) -> tuple[str, ...]:
        return (
            REPLAY_VERSION,
            self.status,
            self.arm,
            *self.granted_plan_ids,
            *self.rejected_plan_ids,
            *self.unresolved_plan_ids,
            _decimal_text(self.granted_risk),
            "" if self.global_risk_remaining is None else _decimal_text(self.global_risk_remaining),
            "true" if self.conservation_ok else "false",
            "" if self.funded_sum_r is None else _decimal_text(self.funded_sum_r),
            self.funded_sum_reason,
            str(self.overlapping_granted_pairs),
            self.curve.status,
            *self.statistics.material(),
            _decimal_text(self.cost_stress.multiplier),
            self.cost_stress.status,
            ""
            if self.cost_stress.stressed_mean_r is None
            else _decimal_text(self.cost_stress.stressed_mean_r),
            "true" if self.cost_stress.positive_point_estimate else "false",
            self.selection_effect,
            self.composite_equity_curve,
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "arm": self.arm,
            "granted_plan_ids": list(self.granted_plan_ids),
            "rejected_plan_ids": list(self.rejected_plan_ids),
            "rejected_reason_counts": dict(self.rejected_reason_counts),
            "unresolved_plan_ids": list(self.unresolved_plan_ids),
            "granted_risk": _decimal_text(self.granted_risk),
            "global_risk_remaining": (
                None
                if self.global_risk_remaining is None
                else _decimal_text(self.global_risk_remaining)
            ),
            "conservation_ok": self.conservation_ok,
            "budget_competition_applied": self.budget_competition_applied,
            "funded_sum_r": None if self.funded_sum_r is None else _decimal_text(self.funded_sum_r),
            "funded_sum_reason": self.funded_sum_reason,
            "overlapping_granted_pairs": self.overlapping_granted_pairs,
            "curve": self.curve.as_dict(),
            "statistics": self.statistics.as_dict(),
            "cost_stress": self.cost_stress.as_dict(),
            "selection_effect": self.selection_effect,
            "composite_equity_curve": self.composite_equity_curve,
            "annualized_return": None,
            "max_drawdown": None,
            "authority": self.authority,
            "business_hash": self.business_hash,
        }


def replay_portfolio(
    plans: Sequence[PlanRequest],
    *,
    pools: CapitalPools,
    limits: RiskLimits,
    outcomes: Sequence[EpisodeOutcome],
    arm: str = FULL_MODEL_ARM,
    policy: StatisticsPolicy = DEFAULT_STATISTICS_POLICY,
    cost_stress_multiplier: Decimal = COST_STRESS_MULTIPLIER,
) -> PortfolioReplayReport:
    """按共享预算执行确定性竞争，只汇总**被授予额度**的计划。

    关键约束：
    - 未被授予额度的计划不进入任何收益汇总（否则等于把独立单策略收益相加）；
    - ``plan.risk_amount`` 必须等于该 episode 冻结的风险预算，否则 R 的分母口径不一致，
      直接报错而不是「差不多」；
    - 授予计划之间存在时间重叠时 ``funded_sum_r=None``：重叠机会不能伪造净值。
    """
    if not isinstance(pools, CapitalPools):
        raise TypeError("pools must be CapitalPools")
    if not isinstance(limits, RiskLimits):
        raise TypeError("limits must be RiskLimits")
    plan_list = tuple(plans)
    seen_plan_ids: set[str] = set()
    for plan in plan_list:
        if not isinstance(plan, PlanRequest):
            raise TypeError("plans items must be PlanRequest")
        if plan.plan_id in seen_plan_ids:
            raise ReplayContractError(f"duplicate plan_id {plan.plan_id!r}")
        seen_plan_ids.add(plan.plan_id)
    outcome_table: dict[str, EpisodeOutcome] = {}
    for outcome in outcomes:
        if not isinstance(outcome, EpisodeOutcome):
            raise TypeError("outcomes items must be EpisodeOutcome")
        if outcome.arm != arm:
            continue
        if outcome.episode_id in outcome_table:
            raise ReplayContractError(
                f"duplicate outcome for arm {arm!r} episode {outcome.episode_id!r}"
            )
        outcome_table[outcome.episode_id] = outcome

    book = BudgetBook(pools, limits)
    competition: CompetitionResult = book.allocate(
        tuple(
            CompetingPlan(
                plan_id=plan.plan_id,
                episode_id=plan.episode_id,
                horizon=plan.horizon,
                market=plan.market,
                risk_amount=plan.risk_amount,
                margin_amount=plan.margin_amount,
                priority=plan.priority,
            )
            for plan in plan_list
        )
    )
    grants = {grant.plan_id: grant for grant in competition.grants}
    granted_ids: list[str] = []
    rejected_ids: list[str] = []
    reason_counts: dict[str, int] = {}
    realized: list[EpisodeOutcome] = []
    unresolved: list[str] = []
    for plan in plan_list:
        grant = grants[plan.plan_id]
        if not grant.granted:
            rejected_ids.append(plan.plan_id)
            for reason in grant.blocked_reasons:
                reason_counts[reason] = reason_counts.get(reason, 0) + 1
            continue
        granted_ids.append(plan.plan_id)
        outcome = outcome_table.get(plan.episode_id)
        if outcome is None or not outcome.observed:
            unresolved.append(plan.plan_id)
            continue
        if outcome.risk_budget != plan.risk_amount:
            raise ReplayContractError(
                f"plan {plan.plan_id}: risk_budget {outcome.risk_budget} does not match the "
                f"frozen risk amount {plan.risk_amount}; R denominators must be identical"
            )
        if outcome.decision_at != plan.decision_at or outcome.label_end_at != plan.label_end_at:
            raise ReplayContractError(
                f"plan {plan.plan_id}: outcome clock does not match the plan clock"
            )
        realized.append(outcome)

    pairs = _overlap_pairs(realized) if realized else 0
    funded_sum: Decimal | None = None
    # 三种「不能出合计」的原因分开标注：没有授予 / 已授予但结果未知 / 已授予但重叠。
    if unresolved:
        funded_reason = "granted_plans_without_known_outcome"
    elif not realized:
        funded_reason = "no_granted_outcomes"
    elif pairs:
        funded_reason = "overlapping_granted_episodes_must_not_be_summed"
    else:
        funded_reason = "sequential_granted_episodes_descriptive_only"
        with localcontext() as context:
            context.prec = _WORKING_PRECISION
            funded_sum = sum((item.net_r or _ZERO for item in realized), _ZERO)
    curve = descriptive_curve(realized)
    statistics = _statistics(
        realized,
        policy,
        cost_multiplier=_ONE,
        unknown_count=len(unresolved),
    )
    stress = _cost_stress(
        realized,
        policy,
        multiplier=cost_stress_multiplier,
        unknown_count=len(unresolved),
    )
    return PortfolioReplayReport(
        status="budget_competition_only_no_account_curve",
        arm=arm,
        granted_plan_ids=tuple(sorted(granted_ids)),
        rejected_plan_ids=tuple(sorted(rejected_ids)),
        rejected_reason_counts=tuple(sorted(reason_counts.items())),
        unresolved_plan_ids=tuple(sorted(unresolved)),
        granted_risk=competition.granted_risk,
        global_risk_remaining=competition.global_risk_remaining,
        conservation_ok=competition.conservation_ok,
        budget_competition_applied=True,
        funded_sum_r=funded_sum,
        funded_sum_reason=funded_reason,
        overlapping_granted_pairs=pairs,
        curve=curve,
        statistics=statistics,
        cost_stress=stress,
        selection_effect="funded_subset_conditioned_on_budget_competition",
        composite_equity_curve=PORTFOLIO_CURVE_UNAVAILABLE,
    )


# ---------------------------------------------------------------------------
# 报告组装（P09.1—P09.3 汇总）
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SplitSampleReport:
    """单段划分的样本与候选统计。"""

    name: str
    start: datetime
    end: datetime
    assigned: int
    eligible: int
    purged_label_overlap: int
    purged_embargo: int
    arm_episodes: tuple[tuple[str, int], ...]
    unknown_count: int
    statistics: RStatistics
    cost_stress: CostStressReport

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "assigned": self.assigned,
            "eligible": self.eligible,
            "purged_label_overlap": self.purged_label_overlap,
            "purged_embargo": self.purged_embargo,
            "arm_episodes": {arm: count for arm, count in self.arm_episodes},
            "unknown_count": self.unknown_count,
            "statistics": self.statistics.as_dict(),
            "cost_stress": self.cost_stress.as_dict(),
        }


@dataclass(frozen=True, slots=True)
class ReplayReport:
    """一次完整回放的可复现产物（不产出任何优势声明）。"""

    scope: ExperimentScope
    candidate_arm: str
    plan_fingerprint: str
    registry_fingerprint: str
    assignment_fingerprint: str
    policy_fingerprint: str
    cost_stress_multiplier: Decimal
    splits: tuple[SplitSampleReport, ...]
    candidate_statistics: RStatistics
    holdout_statistics: RStatistics
    cost_stress: CostStressReport
    holdout_cost_stress: CostStressReport
    ablation: tuple[ModuleAblation, ...]
    independent_evidence: EvidenceIndependence
    coverage: AttemptCoverage
    holdout_violation_attempt_ids: tuple[str, ...]
    promotion_evidence: PromotionEvidence
    evidence_status: EvidenceStatus
    grade: RuleGrade
    disclosure: GradeDisclosure
    decision_fingerprints: tuple[tuple[str, str, str], ...]
    business_hash: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "business_hash", _digest(self.material()))

    def material(self) -> tuple[str, ...]:
        """业务结果哈希的材料：输入指纹 + 关键结果标量（不含执行时刻）。"""
        parts = [
            REPLAY_VERSION,
            *self.scope.material(),
            self.candidate_arm,
            self.plan_fingerprint,
            self.registry_fingerprint,
            self.assignment_fingerprint,
            self.policy_fingerprint,
            _decimal_text(self.cost_stress_multiplier),
            self.evidence_status.value,
            self.grade.value,
            str(self.promotion_evidence.independent_episodes),
            str(self.promotion_evidence.evaluation_windows),
            "true" if self.promotion_evidence.holdout_untouched else "false",
            "true" if self.promotion_evidence.all_parameter_attempts_registered else "false",
            "true" if self.coverage.complete else "false",
            *self.coverage.missing,
            *self.holdout_violation_attempt_ids,
        ]
        for split in self.splits:
            mean_r = (
                "" if split.statistics.mean_r is None else _decimal_text(split.statistics.mean_r)
            )
            parts.extend(
                (
                    split.name,
                    str(split.assigned),
                    str(split.eligible),
                    str(split.purged_label_overlap),
                    str(split.purged_embargo),
                    split.statistics.status,
                    str(split.statistics.sample_size),
                    mean_r,
                )
            )
        for item in (self.candidate_statistics, self.holdout_statistics):
            parts.extend(
                (
                    item.status,
                    str(item.sample_size),
                    str(item.independent_episodes),
                    str(item.overlap_pairs),
                    "" if item.mean_r is None else _decimal_text(item.mean_r),
                    "" if item.tail_mean_r is None else _decimal_text(item.tail_mean_r),
                    "" if item.win_rate is None else _decimal_text(item.win_rate),
                )
            )
        for stress in (self.cost_stress, self.holdout_cost_stress):
            parts.extend(
                (
                    _decimal_text(stress.multiplier),
                    stress.status,
                    "" if stress.stressed_mean_r is None else _decimal_text(stress.stressed_mean_r),
                    "true" if stress.positive_point_estimate else "false",
                )
            )
        for module in self.ablation:
            parts.extend((module.module, "true" if module.registered else "false"))
            for comparison in module.comparisons:
                parts.extend(
                    (comparison.role, comparison.arm, str(comparison.statistics.sample_size))
                )
            for effect in (module.add_effect, module.removal_effect):
                parts.extend(
                    (
                        effect.label,
                        str(effect.n_pairs),
                        str(effect.independent_pairs),
                        "" if effect.mean_delta_r is None else _decimal_text(effect.mean_delta_r),
                        effect.status,
                    )
                )
        parts.extend(self.independent_evidence.families)
        for episode_id, arm, fingerprint in self.decision_fingerprints:
            parts.extend((episode_id, arm, fingerprint))
        return tuple(parts)

    @property
    def may_claim_win_probability(self) -> bool:
        return self.disclosure.may_claim_win_probability

    @property
    def may_show_composite_equity_curve(self) -> bool:
        return False

    @property
    def probability_evaluation(self) -> str:
        return "not_calibrated"

    @property
    def edge_claim(self) -> str:
        return "none"

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": REPLAY_VERSION,
            "scope": self.scope.as_dict(),
            "candidate_arm": self.candidate_arm,
            "plan_fingerprint": self.plan_fingerprint,
            "registry_fingerprint": self.registry_fingerprint,
            "assignment_fingerprint": self.assignment_fingerprint,
            "policy_fingerprint": self.policy_fingerprint,
            "cost_stress_multiplier": _decimal_text(self.cost_stress_multiplier),
            "splits": [item.as_dict() for item in self.splits],
            "candidate_statistics": self.candidate_statistics.as_dict(),
            "holdout_statistics": self.holdout_statistics.as_dict(),
            "cost_stress": self.cost_stress.as_dict(),
            "holdout_cost_stress": self.holdout_cost_stress.as_dict(),
            "ablation": [item.as_dict() for item in self.ablation],
            "independent_evidence": self.independent_evidence.as_dict(),
            "coverage": self.coverage.as_dict(),
            "holdout_violation_attempt_ids": list(self.holdout_violation_attempt_ids),
            "promotion_evidence": {
                "independent_episodes": self.promotion_evidence.independent_episodes,
                "evaluation_windows": self.promotion_evidence.evaluation_windows,
                "holdout_untouched": self.promotion_evidence.holdout_untouched,
                "all_parameter_attempts_registered": (
                    self.promotion_evidence.all_parameter_attempts_registered
                ),
                "risk_budget_positive": self.promotion_evidence.risk_budget_positive,
                "holdout_mean_r_ci_low": (
                    None
                    if self.promotion_evidence.holdout_mean_r_ci_low is None
                    else _decimal_text(self.promotion_evidence.holdout_mean_r_ci_low)
                ),
                "cost_stress_2x_point_estimate": (
                    None
                    if self.promotion_evidence.cost_stress_2x_point_estimate is None
                    else _decimal_text(self.promotion_evidence.cost_stress_2x_point_estimate)
                ),
            },
            "evidence_status": self.evidence_status.value,
            "grade": self.grade.value,
            "disclosure": self.disclosure.as_dict(),
            "may_claim_win_probability": self.may_claim_win_probability,
            "may_show_composite_equity_curve": self.may_show_composite_equity_curve,
            "probability_evaluation": self.probability_evaluation,
            "edge_claim": self.edge_claim,
            "business_hash": self.business_hash,
        }


def _arm_report(
    arm: str,
    rows_by_arm: Mapping[str, Mapping[str, EpisodeOutcome]],
    registry: ExperimentRegistry,
    policy: StatisticsPolicy,
    *,
    epoch: Sequence[str],
) -> ArmComparison:
    """单 arm 统计：unknown 按**该 arm 自己**在 epoch 里缺失的 episode 数计。

    借用候选 arm 的 unknown 数会把「这条臂没跑」错报成「候选没有结果」，
    两个 arm 的样本覆盖率会看起来一样，消融比较随之失真。
    """
    arm_rows = rows_by_arm.get(arm, {})
    rows = [arm_rows[episode_id] for episode_id in epoch if episode_id in arm_rows]
    statistics = _statistics(
        rows,
        policy,
        cost_multiplier=_ONE,
        unknown_count=len(epoch) - len(rows),
    )
    return ArmComparison(
        role="",
        arm=arm,
        attempt_ids=registry.ids_for(arm),
        statistics=statistics,
    )


def _build_ablations(
    *,
    rows_by_arm: Mapping[str, Mapping[str, EpisodeOutcome]],
    registry: ExperimentRegistry,
    policy: StatisticsPolicy,
    epoch: Sequence[str],
) -> tuple[ModuleAblation, ...]:
    modules: list[ModuleAblation] = []
    for module in ABLATION_MODULES:
        plus = plus_arm(module)
        minus = minus_arm(module)
        arms = (
            (ARM_ROLE_BASELINE, BASELINE_ARM),
            (ARM_ROLE_PLUS_MODULE, plus),
            (ARM_ROLE_FULL_MINUS_MODULE, minus),
        )
        comparisons = tuple(
            replace(
                _arm_report(arm, rows_by_arm, registry, policy, epoch=epoch),
                role=role,
            )
            for role, arm in arms
        )
        modules.append(
            ModuleAblation(
                module=module,
                comparisons=comparisons,
                add_effect=_paired_delta(
                    rows_by_arm,
                    reference_arm=BASELINE_ARM,
                    candidate_arm=plus,
                    label=f"{module}_added_to_baseline",
                    policy=policy,
                ),
                removal_effect=_paired_delta(
                    rows_by_arm,
                    reference_arm=minus,
                    candidate_arm=FULL_MODEL_ARM,
                    label=f"{module}_removed_from_full_model",
                    policy=policy,
                ),
                registered=all(comparison.attempt_ids for comparison in comparisons),
            )
        )
    return tuple(modules)


def replay_ablation(
    *,
    plan: FrozenSamplePlan,
    outcomes: Sequence[EpisodeOutcome],
    registry: ExperimentRegistry,
    candidate_arm: str = FULL_MODEL_ARM,
    policy: StatisticsPolicy = DEFAULT_STATISTICS_POLICY,
    cost_stress_multiplier: Decimal = COST_STRESS_MULTIPLIER,
    engineering_ready: bool = False,
    claimed_evidence_keys: Sequence[str] = ABLATION_MODULES,
) -> ReplayReport:
    """执行一次消融回放并组装晋级证据（P09.1—P09.3 的单一入口）。

    ``engineering_ready`` 表示工程外壳与数据链路是否通过；默认 False ⇒ 等级恒为
    ``RESEARCH_ONLY``。证据不足时等级上限是 ``ENGINEERING_READY``，永远不会因为
    「跑通了回放」就晋级为 ``EVIDENCE_SUPPORTED``。

    ``claimed_evidence_keys`` 是调用方**声称**用于确认的指标键；报告会把它折叠成证据
    族并给出 ``independent_evidence``（同族重复指标不增独立证据）。想在确认叙述里
    写「AVWAP + VWAP + 成交额」时，独立证据数仍然是 1。
    """
    if not isinstance(plan, FrozenSamplePlan):
        raise TypeError("plan must be FrozenSamplePlan")
    if not isinstance(registry, ExperimentRegistry):
        raise TypeError("registry must be ExperimentRegistry")
    if not isinstance(policy, StatisticsPolicy):
        raise TypeError("policy must be StatisticsPolicy")
    factor = _decimal("cost_stress_multiplier", cost_stress_multiplier)
    if factor < 1:
        raise ReplayContractError(f"cost stress multiplier must be >= 1, got {factor}")
    outcome_list = tuple(outcomes)
    _validate_outcomes(outcome_list)
    assignments = assign_episodes(plan, outcome_list)
    assignment_by_episode = {item.episode_id: item for item in assignments}
    rows_by_arm = _rows_by_arm(outcome_list, assignments)
    eligible_ids = tuple(
        sorted(
            (item.episode_id for item in assignments if item.outcome == ASSIGNMENT_ELIGIBLE),
            key=lambda episode_id: (
                assignment_by_episode[episode_id].frozen_label_end_at,
                episode_id,
            ),
        )
    )
    candidate_table = rows_by_arm.get(candidate_arm, {})
    candidate_rows = [candidate_table[eid] for eid in eligible_ids if eid in candidate_table]
    unknown_total = len(eligible_ids) - len(candidate_rows)

    split_reports: list[SplitSampleReport] = []
    for window in plan.windows:
        split_ids = [
            item.episode_id
            for item in assignments
            if item.split == window.name and item.outcome == ASSIGNMENT_ELIGIBLE
        ]
        split_candidate_rows = [
            rows_by_arm.get(candidate_arm, {})[eid]
            for eid in split_ids
            if eid in rows_by_arm.get(candidate_arm, {})
        ]
        arm_counts = tuple(
            sorted(
                (arm, sum(1 for eid in split_ids if eid in arm_rows))
                for arm, arm_rows in rows_by_arm.items()
            )
        )
        split_unknown = len(split_ids) - len(split_candidate_rows)
        split_reports.append(
            SplitSampleReport(
                name=window.name,
                start=window.start,
                end=window.end,
                assigned=sum(1 for item in assignments if item.split == window.name),
                eligible=len(split_ids),
                purged_label_overlap=sum(
                    1
                    for item in assignments
                    if item.split == window.name and item.outcome == ASSIGNMENT_PURGED_LABEL
                ),
                purged_embargo=sum(
                    1
                    for item in assignments
                    if item.split == window.name and item.outcome == ASSIGNMENT_PURGED_EMBARGO
                ),
                arm_episodes=arm_counts,
                unknown_count=split_unknown,
                statistics=_statistics(
                    split_candidate_rows,
                    policy,
                    cost_multiplier=_ONE,
                    unknown_count=split_unknown,
                ),
                cost_stress=_cost_stress(
                    split_candidate_rows,
                    policy,
                    multiplier=factor,
                    unknown_count=split_unknown,
                ),
            )
        )
    holdout_report = split_reports[SPLIT_NAMES.index(SPLIT_HOLDOUT)]
    candidate_statistics = _statistics(
        candidate_rows, policy, cost_multiplier=_ONE, unknown_count=unknown_total
    )
    ablation = _build_ablations(
        rows_by_arm=rows_by_arm,
        registry=registry,
        policy=policy,
        epoch=eligible_ids,
    )
    evidence_keys = tuple(claimed_evidence_keys)
    # required_arms 按字典序归并：登记覆盖度与报告哈希不能依赖调用方的 arm 输入顺序。
    required_arms = tuple(sorted({*plan.required_arms, *rows_by_arm.keys()}))
    coverage = registry.covers(required_arms)
    violations = registry.holdout_violations(plan)
    windows_with_samples = sum(1 for split in split_reports if split.statistics.sample_size > 0)
    # 有观测 episode 的风险预算为 0 ⇒ R 不可计算，必须报 ZERO_RISK_BUDGET；
    # 完全没有 episode 时预算口径尚未被违反，交给 INSUFFICIENT_SAMPLE 处理。
    risk_budget_positive = candidate_statistics.zero_risk_budget_count == 0
    # 晋级证据的样本量取**最终保留集**的独立 episode 数，而不是全样本池：
    # 优势声明必须建立在未参与选参的那一段上（验收矩阵 §8 第 2、4 条）。
    promotion = PromotionEvidence(
        independent_episodes=holdout_report.statistics.independent_episodes,
        evaluation_windows=windows_with_samples,
        holdout_untouched=not violations,
        all_parameter_attempts_registered=coverage.complete,
        cost_stress_2x_point_estimate=holdout_report.cost_stress.stressed_mean_r,
        holdout_mean_r_ci_low=(
            None
            if holdout_report.statistics.mean_interval is None
            else holdout_report.statistics.mean_interval.lower
        ),
        risk_budget_positive=risk_budget_positive,
    )
    status = evaluate_promotion_evidence(promotion)
    grade, _resolved_status = resolve_grade(engineering_ready=engineering_ready, evidence=promotion)
    decision_fingerprints = tuple(
        sorted(
            (outcome.episode_id, outcome.arm, fingerprint)
            for outcome in outcome_list
            if (fingerprint := outcome.decision_fingerprint) is not None
        )
    )
    return ReplayReport(
        scope=plan.scope,
        candidate_arm=candidate_arm,
        plan_fingerprint=plan.fingerprint,
        registry_fingerprint=registry.fingerprint,
        assignment_fingerprint=_digest(
            [f"{item.episode_id}:{item.split}:{item.outcome}" for item in assignments]
        ),
        policy_fingerprint=policy.fingerprint,
        cost_stress_multiplier=factor,
        splits=tuple(split_reports),
        candidate_statistics=candidate_statistics,
        holdout_statistics=holdout_report.statistics,
        cost_stress=_cost_stress(
            candidate_rows, policy, multiplier=factor, unknown_count=unknown_total
        ),
        holdout_cost_stress=holdout_report.cost_stress,
        ablation=ablation,
        independent_evidence=evidence_independence(evidence_keys),
        coverage=coverage,
        holdout_violation_attempt_ids=tuple(item.attempt_id for item in violations),
        promotion_evidence=promotion,
        evidence_status=status,
        grade=grade,
        disclosure=disclosure_for_evidence(engineering_ready, promotion),
        decision_fingerprints=decision_fingerprints,
    )


def disclosure_for_evidence(
    engineering_ready: bool, evidence: PromotionEvidence
) -> GradeDisclosure:
    """按证据生成对外等级声明（G-V04：不足时优势声明为 0）。"""
    if not isinstance(evidence, PromotionEvidence):
        raise TypeError("evidence must be PromotionEvidence")
    grade, status = resolve_grade(engineering_ready=engineering_ready, evidence=evidence)
    return GradeDisclosure(grade=grade, evidence_status=status)


__all__ = [
    "ABLATION_MODULES",
    "ARM_ROLE_BASELINE",
    "ARM_ROLE_FULL_MINUS_MODULE",
    "ARM_ROLE_PLUS_MODULE",
    "ASSIGNMENT_ELIGIBLE",
    "ASSIGNMENT_OUTCOMES",
    "ASSIGNMENT_OUTSIDE",
    "ASSIGNMENT_PURGED_EMBARGO",
    "ASSIGNMENT_PURGED_LABEL",
    "ATTEMPT_OUTCOMES",
    "BASELINE_ARM",
    "COST_STRESS_MULTIPLIER",
    "DEFAULT_BLOCK_EPISODES",
    "DEFAULT_BOOTSTRAP_ITERATIONS",
    "DEFAULT_BOOTSTRAP_SEED",
    "DEFAULT_STATISTICS_POLICY",
    "EVIDENCE_FAMILY_BY_KEY",
    "FULL_MODEL_ARM",
    "OBSERVED_STATUSES",
    "PORTFOLIO_CURVE_UNAVAILABLE",
    "REPLAY_VERSION",
    "SPLIT_DEVELOPMENT",
    "SPLIT_HOLDOUT",
    "SPLIT_NAMES",
    "SPLIT_VALIDATION",
    "STATISTICS_INSUFFICIENT",
    "STATISTICS_POLICY_VERSION",
    "STATISTICS_SUFFICIENT",
    "ArmComparison",
    "AttemptCoverage",
    "AttemptPurpose",
    "BootstrapInterval",
    "CostStressReport",
    "DescriptiveCurve",
    "EpisodeOutcome",
    "EvidenceIndependence",
    "ExperimentRegistry",
    "ExperimentScope",
    "FrozenSamplePlan",
    "ModuleAblation",
    "PairedComparison",
    "ParameterAttempt",
    "PlanRequest",
    "PortfolioReplayReport",
    "RStatistics",
    "ReplayContractError",
    "ReplayReport",
    "SplitAssignment",
    "SplitSampleReport",
    "SplitWindow",
    "StatisticsPolicy",
    "assign_episodes",
    "assignment_counts",
    "canonical_parameters",
    "descriptive_curve",
    "disclosure_for_evidence",
    "evidence_independence",
    "minus_arm",
    "plus_arm",
    "replay_ablation",
    "replay_portfolio",
]
