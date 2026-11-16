"""交易工作区 episode 身份与生命周期状态机（W2-B3 / P03.2）。

依据 docs/trading-workspace-algorithm-spec-20261111.md §2（Opportunity/episode 合同）
与 §16（A13 时间管理、退出与机会寿命），以及
docs/trading-workspace-acceptance-matrix-20261111.md G-O02 / G-O03。

本模块只负责**身份与时间/状态管理**：不重算价格条件（那是 ``setups`` 的职责）、
不读库、不写库、不取数、不下单、不算数量与预算。输入是 ``setups.SetupEvaluation``
（只读复用）与调用方给出的已闭合 K 线时钟；输出是不可变 ``EpisodeSnapshot``。

一、episode 身份（G-O02「同 episode 重复新建 0 次」）
--------------------------------------------------
身份键 = ``instrument_id`` + ``primary_horizon`` + ``setup`` + ``direction`` +
锚点结构位身份（``kind`` / ``price`` / ``bar_index`` / ``confirmed_at_index``）。
**不含**扫描时刻、attempts、rules/profile 版本等非确定或可调元数据：

- 同一结构事件的连续扫描（as_of 每轮推进）→ 同一 ``episode_id``；
- 换了锚点结构位 → 新 episode（哪怕方向/规则相同）；
- 只调整 rules/profile 版本 → **仍是同一 episode**：否则改个版本号就能绕过
  「同 episode 累计尝试与累计风险」，与 §16 末段「不得通过换名称继续占用新额度」
  直接冲突。版本号作为 provenance 单独记录，不参与身份哈希；
- ``market`` 不进身份键：``instrument_id`` 已绑定 venue/product，重复计入只会让
  「同一身份两种写法」产生两个 episode。

``episode_id`` 由身份键内容寻址（sha256 前 32 位十六进制），因此进程重建后同一结构
事件仍得到同一 id（可回放）。「重复新建」因此是结构上不可能发生，而不是靠一段
if 判断兜住。锚点价格按数值规范化（``Decimal("42000.0")`` ≡ ``Decimal("42000")``），
避免同一结构位因书写精度产生两个 episode。

二、状态机（G-O02「每条合法/非法边覆盖 + 终态复活 0 次」）
------------------------------------------------------
``watching → armed → triggered``；``watching/armed`` 可 ``expired``；
``watching/armed/triggered`` 可 ``invalidated``；``triggered`` 可 ``closed``。
``TRANSITION_TABLE`` 是唯一权威边表：

| from | 合法 to |
|---|---|
| watching | watching(幂等), armed, expired, invalidated |
| armed | armed(幂等), triggered, expired, invalidated |
| triggered | triggered(幂等), closed, invalidated |
| expired / invalidated / closed | — （终态，无任何出边） |

- 同状态重复出现按幂等处理（不写 transition 记录）——这是「刷新不归零」的前提；
- 非法边一律「状态不变 + 记录 ``TransitionRejection``」；``strict=True`` 时改为抛
  ``StateTransitionError``（两种行为都有测试钉住）；
- ``triggered → expired`` **不开放**：触发之后「观察期耗尽」只记
  ``time_exit_condition``，不改状态。没有入场/出场事实就断言持有结束，等于用
  状态机推断真实持仓（G-O03「没有入场事实推断真实持有 0 次」）。
- 边表里**没有** ``watching → triggered``。一次扫描同时看到「已触碰」与「已确认」
  时，本模块用 ``touch_bar_index`` / ``trigger_bar_index`` 断言那道 ``armed`` 真的
  发生过，再**补录两步**（``_state_steps``）。缺证或 ``touch >= trigger`` 一律拒绝：
  宁可报错，也不把两个事件压成一个合成跳——否则状态历史无法回放，且会把「先触碰
  再确认」的路径证据抹平。

三、重复尝试与累计风险（§16 末段）
--------------------------------
``attempts`` 只增不减，重复扫描不归零；``accumulated_risk`` 只累加，任何刷新都不清零。
同一 ``attempt_key`` 重复提交只记一次（并发/重试去重）。终态 episode 不接受新尝试
（否则「复活一个已失效事件」又能继续占用额度）。尝试上限未配置时如实暴露
``max_attempts=None``，**不发明默认值**（与 budget 层 G-R04 同口径）。

四、A13 期限（research_only 候选参数）
-------------------------------------
周线 等待2根/复核4根/观察8根；日线 5/10/20；4h 6/6/18（``TIMELINE_BY_HORIZON``）。
计数单位是**机会创建之后的完整所属级别 K 线**，不是自然时间：一根 K 线计入的条件是
``opened_at >= created_at``——创建于 K 线中途时当根不计入。因此周末、休市、夏令时、
数据中断不会悄悄吃掉等待额度，因为它们本来就没有（或没有完整）K 线。

- ``entry_deadline``：等待窗口用尽仍未触发 ⇒ 等待态转 ``expired``
  （reason ``entry_deadline_reached``）。已触发的机会不受此期限约束。
- ``no_progress_deadline``：无进展复核点。达到后按 A13 判据（模拟入场后最大有利
  移动 ``< 0.5 × 初始风险距离``）标记时间退出**条件**，不宣称真实持仓已平仓；
  首版不默认分批止盈。
- ``observation``：观察上限。等待态 → ``expired``；已触发 → 只记
  ``time_exit_condition``。

三个期限同时给「根数」与「到期时刻」两种表达：根数是权威口径，到期时刻取真正
计入的那根 K 线的 ``closed_at``（不用固定时长推算）。期限**跨过就不回退**，即使
随后补进更老的 K 线。4h 的 ``wait_bars == review_bars == 6`` 是规格候选值的重合，
本模块在同一次扫描里**先登记复核证据、再执行过期**，保证证据不被终态覆盖。

五、中断 ≠ 价格条件失败（§2 blocked_reasons + §16）
--------------------------------------------------
- 声明中断（休市/数据故障/来源过期/日历未解析）时**不应用**评测结论，只记
  ``blocked_reasons``；时钟仍按真实到达的连续 K 线推进。
- 同一次观察里既给新 K 线又声明中断，属于输入自相矛盾：K 线不计数、不推进
  ``last_as_of``，只记 ``inconsistent_observation``，让调用方修正后重投。
- K 线索引出现空洞时冻结时钟并记 ``data_gap:<from>-<to>``，**不跳读最新价**：
  只有空洞补齐、逐根连续回放之后才应用评测，避免漏掉中间那根失效。
- 迟到的旧消息（窗口最后一根早于已回放位置）忽略并记录，不回滚状态。
- 终态 episode 不再接受任何价格证据；若扫描仍报活动态，记一次
  ``terminal_state_no_revival``（这是**被拒绝的复活请求计数**，不是复活成功）。

时间与数值口径：所有时间 UTC aware（naive 一律拒绝）；价格/风险距离用 Decimal，
float 一律拒绝。K 线开盘/收盘时间由调用方的交易日历给出，本模块**不假设**固定
时长——夏令时 23/25 小时交易日、提前休市都按一根 K 线计数。
"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from enum import Enum
from typing import Any

from app.schemas.trading_workspace import Direction, OpportunityState, SetupType
from app.services.trading_workspace.setups import SetupEvaluation, StructureLevel

# ---------------------------------------------------------------------------
# 版本与常量
# ---------------------------------------------------------------------------

#: 状态机 + 中断语义口径；改语义必须发新版本号。
LIFECYCLE_VERSION = "trading-workspace-lifecycle-v1"
#: 期限参数口径（A13 候选参数表）；调参必须发新版本号。
TIMELINE_VERSION = "trading-workspace-timeline-v1"
#: 身份键口径；改身份要素必须升版本并在 PR 说明里写迁移方式。
IDENTITY_VERSION = "episode-identity-v1"

EPISODE_ID_PREFIX = "tw-ep-"

#: Decimal 运算工作精度（与 features/setups 同口径）。
WORKING_PRECISION = 50

_IDENTITY_SEPARATOR = "\x1f"

TERMINAL_STATES: frozenset[OpportunityState] = frozenset(
    {
        OpportunityState.EXPIRED,
        OpportunityState.INVALIDATED,
        OpportunityState.CLOSED,
    }
)

#: 唯一权威状态边表（含幂等同态）。元组顺序稳定，便于逐边遍历与文档生成。
#:
#: 表中**不含** ``watching → triggered``：规格要求的链路是 watching → armed →
#: triggered，中间那道 armed 是真实发生过的路径（先触碰等待区、再另一根确认），
#: 不能因为「一次扫描里同时看到了两端」就从历史里抹掉。``setups`` 的
#: ``touch_bar_index`` / ``trigger_bar_index`` 正是这条路径的两个证据根，本模块据此
#: 在跳变时**补录**中间迁移（见 ``_state_steps``），而不是放宽边表。
TRANSITION_TABLE: dict[OpportunityState, tuple[OpportunityState, ...]] = {
    OpportunityState.WATCHING: (
        OpportunityState.WATCHING,
        OpportunityState.ARMED,
        OpportunityState.EXPIRED,
        OpportunityState.INVALIDATED,
    ),
    OpportunityState.ARMED: (
        OpportunityState.ARMED,
        OpportunityState.TRIGGERED,
        OpportunityState.EXPIRED,
        OpportunityState.INVALIDATED,
    ),
    OpportunityState.TRIGGERED: (
        OpportunityState.TRIGGERED,
        OpportunityState.CLOSED,
        OpportunityState.INVALIDATED,
    ),
    OpportunityState.EXPIRED: (),
    OpportunityState.INVALIDATED: (),
    OpportunityState.CLOSED: (),
}

#: 新建 episode 允许的初始状态（expired/closed 必须由时间或出场事实产生，
#: 不能凭空成为「出生即终态」的历史）。
_CREATABLE_STATES: frozenset[OpportunityState] = frozenset(
    {
        OpportunityState.WATCHING,
        OpportunityState.ARMED,
        OpportunityState.TRIGGERED,
        OpportunityState.INVALIDATED,
    }
)

#: 等待期限约束的状态（触发之后等待窗口已被满足，不再因此过期）。
_ENTRY_WINDOW_STATES: tuple[OpportunityState, ...] = (
    OpportunityState.WATCHING,
    OpportunityState.ARMED,
)

#: primary_horizon → 该级别原生 K 线周期（交易级别 ≠ 计算周期；此表只用于识别
#: 「范围变更」：provenance 声明的 bar_interval 必须与级别一致）。
HORIZON_BAR_INTERVAL: dict[str, str] = {
    "weekly": "1w",
    "daily": "1d",
    "h4": "4h",
}

# 复核结论与时间退出条件码（稳定字符串，前端/审计直接引用）。
REVIEW_PROGRESS = "progress_review"
REVIEW_NO_PROGRESS = "no_progress_review"
REVIEW_UNDETERMINED = "undetermined_no_entry_fact"
TIME_EXIT_NO_PROGRESS = "no_progress_review"
TIME_EXIT_OBSERVATION = "observation_window_exhausted"

# 拒绝原因码（非法输入/非法边/数据问题的可审计标识）。
REJECT_DUPLICATE_OR_STALE = "duplicate_or_stale_scan"
REJECT_LATE_MESSAGE = "late_message"
REJECT_DATA_GAP = "data_gap"
REJECT_INCONSISTENT = "inconsistent_observation"
REJECT_NO_CANDIDATE = "no_candidate_in_scan"
REJECT_ILLEGAL_TRANSITION = "illegal_transition"
REJECT_TERMINAL_NO_REVIVAL = "terminal_state_no_revival"
REJECT_ATTEMPT_AFTER_TERMINAL = "attempt_after_terminal"
REJECT_DUPLICATE_ATTEMPT = "duplicate_attempt"
REJECT_ATTEMPT_LIMIT = "attempt_limit_reached"
REJECT_CLOSE_WITHOUT_ENTRY = "close_without_entry_fact"
REJECT_ENTRY_DEADLINE_MISSED = "trigger_after_entry_deadline"


# ---------------------------------------------------------------------------
# 错误类型
# ---------------------------------------------------------------------------


class LifecycleError(ValueError):
    """生命周期模块的基类错误（输入类型/取值不合法）。"""


class EpisodeIdentityError(LifecycleError):
    """无法构造稳定 episode 身份（没有候选、缺锚点、身份字段不完整）。"""


class EpisodeNotFoundError(LifecycleError):
    """引用了未登记的 episode_id。"""


class TimelineContractError(LifecycleError):
    """期限参数或级别不合法（未知级别一律拒绝，不套用其他级别的数字）。"""


class StateTransitionError(LifecycleError):
    """strict 模式下遇到非法状态边（默认行为是记录并保持原状态）。"""


class AttemptLimitError(LifecycleError):
    """strict 模式下尝试次数已达上限/终态仍要求新增尝试。"""


class EntryFactRequiredError(LifecycleError):
    """没有入场/出场事实却要求把机会标记为 closed（禁止推断真实持仓）。"""


class LifecycleInputError(LifecycleError):
    """扫描输入自相矛盾（as_of 与会话不符、K 线未闭合、时间非 UTC 等）。"""


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------


def _require_utc(name: str, value: Any) -> datetime:
    if not isinstance(value, datetime):
        raise LifecycleInputError(f"{name} must be datetime, got {type(value).__name__}")
    if value.tzinfo is None:
        raise LifecycleInputError(f"{name} must be UTC-aware (naive time is rejected)")
    return value.astimezone(timezone.utc)


def _require_int(name: str, value: Any, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise LifecycleInputError(f"{name} must be int, got {type(value).__name__}")
    if value < minimum:
        raise LifecycleInputError(f"{name} must be >= {minimum}, got {value}")
    return value


def _require_decimal(name: str, value: Any) -> Decimal:
    """精确 Decimal 校验：float/bool 一律拒绝（金额/风险距离禁 float）。"""
    if isinstance(value, bool) or isinstance(value, float):
        raise LifecycleInputError(f"{name} must be an exact Decimal, float is forbidden")
    if not isinstance(value, Decimal):
        raise LifecycleInputError(f"{name} must be Decimal, got {type(value).__name__}")
    if not value.is_finite():
        raise LifecycleInputError(f"{name} must be finite, got {value!r}")
    return value


def _canonical_decimal(value: Decimal) -> str:
    """身份键里的价格规范化：``Decimal("42000.0")`` 与 ``Decimal("42000")`` 同键。

    直接 ``str()`` 会因书写精度差异产生两个 episode；``normalize()`` 后按定点格式
    输出，数值相等即字符串相等（Decimal 相等本身即数值相等）。
    """
    return format(value.normalize(), "f")


def _ratio(numerator: Decimal, denominator: Decimal) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = WORKING_PRECISION
        ctx.rounding = ROUND_HALF_EVEN
        return numerator / denominator


def is_terminal(state: OpportunityState) -> bool:
    """终态判定（expired/invalidated/closed 之后不得复活）。"""
    return state in TERMINAL_STATES


def legal_successors(state: OpportunityState) -> tuple[OpportunityState, ...]:
    """给定状态的合法后继（含幂等同态），供调用方/前端/测试共享同一张表。"""
    if not isinstance(state, OpportunityState):
        raise LifecycleError(f"state must be OpportunityState, got {state!r}")
    return TRANSITION_TABLE[state]


def _merge_history(existing: tuple[str, ...], new: Sequence[str]) -> tuple[str, ...]:
    merged = list(existing)
    for item in new:
        if item not in merged:
            merged.append(item)
    return tuple(merged)


# ---------------------------------------------------------------------------
# episode 身份
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AnchorIdentity:
    """锚点结构位身份：结构事件的可回放标识。

    取 A03 已确认结构位的四项冻结事实。**不含** ``label``（展示文案）与确认时间戳：
    ``bar_index`` 已唯一确定该点位置，时间戳只会引入时区/精度噪声。
    """

    kind: str
    price: Decimal
    bar_index: int
    confirmed_at_index: int

    def __post_init__(self) -> None:
        if self.kind not in ("support", "resistance"):
            raise EpisodeIdentityError(f"anchor.kind must be support/resistance, got {self.kind!r}")
        _require_decimal("anchor.price", self.price)
        if self.price <= 0:
            raise EpisodeIdentityError(f"anchor.price must be > 0, got {self.price}")
        _require_int("anchor.bar_index", self.bar_index)
        _require_int("anchor.confirmed_at_index", self.confirmed_at_index)
        if self.confirmed_at_index < self.bar_index:
            raise EpisodeIdentityError(
                f"anchor.confirmed_at_index {self.confirmed_at_index} earlier than "
                f"bar_index {self.bar_index}"
            )

    @classmethod
    def from_level(cls, level: StructureLevel) -> AnchorIdentity:
        """从 setups 的结构位构造身份（只读复用，不复制其判定逻辑）。"""
        if not isinstance(level, StructureLevel):
            raise EpisodeIdentityError(f"level must be StructureLevel, got {type(level).__name__}")
        return cls(
            kind=level.kind.value,
            price=level.price,
            bar_index=level.bar_index,
            confirmed_at_index=level.confirmed_at_index,
        )

    def material(self) -> tuple[str, ...]:
        return (
            "anchor",
            self.kind,
            _canonical_decimal(self.price),
            str(self.bar_index),
            str(self.confirmed_at_index),
        )

    def as_dict(self) -> dict[str, str | int]:
        return {
            "kind": self.kind,
            "price": str(self.price),
            "bar_index": self.bar_index,
            "confirmed_at_index": self.confirmed_at_index,
        }


@dataclass(frozen=True, slots=True)
class EpisodeIdentity:
    """episode 身份键：同一结构事件在任意扫描时刻都映射到同一 ``episode_id``。"""

    instrument_id: str
    primary_horizon: str
    setup: SetupType
    direction: Direction
    anchor: AnchorIdentity

    def __post_init__(self) -> None:
        if not isinstance(self.instrument_id, str) or not self.instrument_id.strip():
            raise EpisodeIdentityError("instrument_id must be a non-empty string")
        object.__setattr__(self, "instrument_id", self.instrument_id.strip())
        if not isinstance(self.primary_horizon, str) or not self.primary_horizon.strip():
            raise EpisodeIdentityError("primary_horizon must be a non-empty string")
        object.__setattr__(self, "primary_horizon", self.primary_horizon.strip())
        if not isinstance(self.setup, SetupType):
            raise EpisodeIdentityError(f"setup must be SetupType, got {self.setup!r}")
        if not isinstance(self.direction, Direction):
            raise EpisodeIdentityError(f"direction must be Direction, got {self.direction!r}")
        if not isinstance(self.anchor, AnchorIdentity):
            raise EpisodeIdentityError(
                f"anchor must be AnchorIdentity, got {type(self.anchor).__name__}"
            )

    def material(self) -> tuple[str, ...]:
        """身份哈希的**全部**输入（顺序固定；新增要素必须升 IDENTITY_VERSION）。"""
        return (
            self.instrument_id,
            self.primary_horizon,
            self.setup.value,
            self.direction.value,
            *self.anchor.material(),
        )

    @property
    def identity_version(self) -> str:
        return IDENTITY_VERSION

    @property
    def episode_id(self) -> str:
        digest = hashlib.sha256(
            _IDENTITY_SEPARATOR.join(self.material()).encode("utf-8")
        ).hexdigest()
        return f"{EPISODE_ID_PREFIX}{digest[:32]}"

    @property
    def opportunity_id(self) -> str:
        """同 episode 的稳定机会 id（重复扫描不产生新机会身份）。"""
        return f"opp-{self.episode_id[len(EPISODE_ID_PREFIX) :]}"

    def as_dict(self) -> dict[str, Any]:
        return {
            "instrument_id": self.instrument_id,
            "primary_horizon": self.primary_horizon,
            "setup": self.setup.value,
            "direction": self.direction.value,
            "anchor": self.anchor.as_dict(),
            "episode_id": self.episode_id,
            "opportunity_id": self.opportunity_id,
            "identity_version": self.identity_version,
        }


def identity_from_evaluation(evaluation: SetupEvaluation) -> EpisodeIdentity:
    """用 setups 的判定结果构造 episode 身份。

    接受 ``state is None``（本轮没有候选）：只要锚点结构位还在，这仍是**同一个**
    结构事件，应由追踪器记录「本轮无候选」而不是改写历史、更不是新建 episode。
    真正的拒绝条件只有两个：

    - ``anchor is None``：没有可核验结构位，谈不上「同一结构事件」；
    - provenance 缺 instrument_id / primary_horizon，或 ``bar_interval`` 与级别
      不一致（范围变更）——后者是身份串用，不是合法缩放。

    新建 episode 时若 ``state is None``，:meth:`EpisodeTracker.observe` 会明确拒绝
    （见 ``_CREATABLE_STATES``）：没有候选就没有 episode 出生。
    """
    if not isinstance(evaluation, SetupEvaluation):
        raise EpisodeIdentityError(
            f"evaluation must be SetupEvaluation, got {type(evaluation).__name__}"
        )
    anchor = evaluation.anchor
    if anchor is None:
        raise EpisodeIdentityError(
            "evaluation has no confirmed anchor; an episode needs a structure event identity"
        )
    provenance = evaluation.provenance
    horizon = provenance.primary_horizon
    expected_interval = HORIZON_BAR_INTERVAL.get(horizon)
    if expected_interval is None:
        raise TimelineContractError(
            f"primary_horizon {horizon!r} has no frozen timeline parameters; "
            f"supported horizons are {sorted(HORIZON_BAR_INTERVAL)}"
        )
    if provenance.bar_interval and provenance.bar_interval != expected_interval:
        raise EpisodeIdentityError(
            f"bar_interval {provenance.bar_interval!r} does not match primary_horizon "
            f"{horizon!r} (expected {expected_interval!r}); horizon and bar interval "
            "must not be mixed (range change)"
        )
    return EpisodeIdentity(
        instrument_id=provenance.instrument_id,
        primary_horizon=horizon,
        setup=evaluation.setup,
        direction=evaluation.direction,
        anchor=AnchorIdentity.from_level(anchor),
    )


# ---------------------------------------------------------------------------
# K 线时钟与中断声明
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HorizonBar:
    """一根已闭合的所属级别 K 线时钟条目（只保留身份与起止时刻）。

    ``opened_at`` / ``closed_at`` 由调用方交易日历给出：本模块**不假设**固定时长
    （夏令时 23/25 小时交易日、提前休市、周K跨节假日都按一根 K 线计数）。
    ``bar_index`` 必须是数据源侧的稳定位置（序列内严格递增），跨扫描沿用同一编号——
    「逐根回放、不跳读最新价」全靠它做连续性判定。
    """

    bar_index: int
    opened_at: datetime
    closed_at: datetime

    def __post_init__(self) -> None:
        _require_int("bar.bar_index", self.bar_index)
        opened = _require_utc("bar.opened_at", self.opened_at)
        closed = _require_utc("bar.closed_at", self.closed_at)
        if opened >= closed:
            raise LifecycleInputError(
                f"bar {self.bar_index}: opened_at {opened.isoformat()} must be earlier than "
                f"closed_at {closed.isoformat()}"
            )
        object.__setattr__(self, "opened_at", opened)
        object.__setattr__(self, "closed_at", closed)

    @property
    def duration(self) -> timedelta:
        """该根实际时长（夏令时/提前休市时不是固定值；只供审计，不参与计数）。"""
        return self.closed_at - self.opened_at


class InterruptionKind(str, Enum):
    """中断类别：只进 ``blocked_reasons``，绝不改名成 invalidation/expiration。

    休市与数据故障在语义上都只是「这段没有可信 K 线」，因此处理方式一致：时钟不动、
    状态不动、只登记限制。区分类别是为了让前端说清原因，而不是为了分支处理。
    """

    MARKET_CLOSED = "market_closed"
    DATA_OUTAGE = "data_outage"
    SOURCE_STALE = "source_stale"
    CALENDAR_UNRESOLVED = "calendar_unresolved"


@dataclass(frozen=True, slots=True)
class ScanObservation:
    """一次扫描的完整观察（评测结论 + 已闭合 K 线窗口 + 中断声明）。

    ``bars`` 是调用方给出的**已闭合** K 线窗口，按 ``bar_index`` 严格递增；窗口可以
    只含最近若干根（生命周期只用比已回放位置更新的部分），但中间若有空洞必须如实
    保留——补成连续编号会让「跳读最新价」变得不可检测。

    ``evaluation.provenance.as_of`` 必须与 ``as_of`` 相等：评测与时钟来自不同扫描
    时不是「轻微不一致」，而是把两个时点的输入混进同一个状态。
    """

    as_of: datetime
    bars: tuple[HorizonBar, ...]
    evaluation: SetupEvaluation
    interruptions: tuple[InterruptionKind, ...] = ()
    favorable_excursion: Decimal | None = None
    initial_risk: Decimal | None = None

    def __post_init__(self) -> None:
        as_of = _require_utc("as_of", self.as_of)
        if not isinstance(self.evaluation, SetupEvaluation):
            raise LifecycleInputError(
                f"evaluation must be SetupEvaluation, got {type(self.evaluation).__name__}"
            )
        evaluation_as_of = _require_utc(
            "evaluation.provenance.as_of", self.evaluation.provenance.as_of
        )
        if evaluation_as_of != as_of:
            raise LifecycleInputError(
                f"as_of {as_of.isoformat()} does not match evaluation as_of "
                f"{evaluation_as_of.isoformat()}; one observation must come from one scan"
            )
        bars = tuple(self.bars)
        previous_index: int | None = None
        for bar in bars:
            if not isinstance(bar, HorizonBar):
                raise LifecycleInputError(
                    f"bars items must be HorizonBar, got {type(bar).__name__}"
                )
            if bar.closed_at > as_of:
                raise LifecycleInputError(
                    f"bar {bar.bar_index} closed_at {bar.closed_at.isoformat()} is after "
                    f"as_of {as_of.isoformat()}; unclosed/future bars are refused"
                )
            if previous_index is not None and bar.bar_index <= previous_index:
                raise LifecycleInputError(
                    f"bars must be strictly increasing by bar_index, got {previous_index} "
                    f"then {bar.bar_index}"
                )
            previous_index = bar.bar_index
        interruptions = tuple(self.interruptions)
        for kind in interruptions:
            if not isinstance(kind, InterruptionKind):
                raise LifecycleInputError(
                    f"interruptions items must be InterruptionKind, got {type(kind).__name__}"
                )
        mfe = self.favorable_excursion
        risk = self.initial_risk
        if (mfe is None) != (risk is None):
            raise LifecycleInputError(
                "favorable_excursion and initial_risk must be provided together or not at all"
            )
        if mfe is not None and risk is not None:
            _require_decimal("favorable_excursion", mfe)
            _require_decimal("initial_risk", risk)
            if mfe < 0 or risk < 0:
                raise LifecycleInputError(
                    f"favorable_excursion/initial_risk must be >= 0 (got {mfe}, {risk})"
                )
        object.__setattr__(self, "as_of", as_of)
        object.__setattr__(self, "bars", bars)
        object.__setattr__(self, "interruptions", interruptions)


# ---------------------------------------------------------------------------
# A13 期限参数（research_only）
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TimelineParameters:
    """一个交易级别的期限参数（算法合同 §16 候选表的一行）。

    三个根数都是「机会创建之后的完整所属级别 K 线」计数，不是自然时间：

    - ``wait_bars``：等待窗口。用尽仍未触发 ⇒ 等待态 ``expired``。
    - ``review_bars``：无进展复核点。达到后标记时间退出**条件**。
    - ``observe_bars``：观察上限。等待态 ``expired``；已触发只记时间退出条件。

    恒等式 ``0 < wait_bars <= review_bars <= observe_bars`` 是硬约束：复核点早于等待
    窗口结束等于还没开始等就宣布无进展；观察上限早于等待窗口等于自相矛盾。
    4h 的 ``wait_bars == review_bars == 6`` 是候选值本身的重合：同一根 K 线上会
    先登记复核证据、再执行过期，证据不被终态覆盖。

    ``no_progress_mfe_ratio`` 是 A13「最大有利移动 < 初始风险距离的 0.5 倍」里的 0.5，
    与费用后 episode 收益 R 分开命名（§16 明确要求）。``research_only`` 恒为 True：
    这些数字是试验起点，pytest 通过不等于参数已校准。
    """

    primary_horizon: str
    wait_bars: int
    review_bars: int
    observe_bars: int
    no_progress_mfe_ratio: Decimal = Decimal("0.5")
    research_only: bool = True
    timeline_version: str = TIMELINE_VERSION

    def __post_init__(self) -> None:
        for name in ("wait_bars", "review_bars", "observe_bars"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise TimelineContractError(
                    f"{self.primary_horizon}: {name} must be int, got {type(value).__name__}"
                )
            if value < 1:
                raise TimelineContractError(
                    f"{self.primary_horizon}: {name} must be >= 1, got {value}"
                )
        if not self.wait_bars <= self.review_bars <= self.observe_bars:
            raise TimelineContractError(
                f"{self.primary_horizon}: require wait_bars <= review_bars <= observe_bars, "
                f"got {self.wait_bars}/{self.review_bars}/{self.observe_bars}"
            )
        ratio = _require_decimal("no_progress_mfe_ratio", self.no_progress_mfe_ratio)
        if ratio < 0:
            raise TimelineContractError(f"no_progress_mfe_ratio must be >= 0, got {ratio}")
        if not self.timeline_version:
            raise TimelineContractError("timeline_version must not be empty")

    def as_metadata(self) -> dict[str, str]:
        """稳定字符串化参数表（发布/回放登记用；Decimal 不落 float）。"""
        return {
            "timeline_version": self.timeline_version,
            "primary_horizon": self.primary_horizon,
            "research_only": "true" if self.research_only else "false",
            "wait_bars": str(self.wait_bars),
            "review_bars": str(self.review_bars),
            "observe_bars": str(self.observe_bars),
            "no_progress_mfe_ratio": str(self.no_progress_mfe_ratio),
        }


#: 算法合同 §16 候选时间参数（周线 2/4/8、日线 5/10/20、4h 6/6/18）。
TIMELINE_BY_HORIZON: dict[str, TimelineParameters] = {
    "weekly": TimelineParameters("weekly", wait_bars=2, review_bars=4, observe_bars=8),
    "daily": TimelineParameters("daily", wait_bars=5, review_bars=10, observe_bars=20),
    "h4": TimelineParameters("h4", wait_bars=6, review_bars=6, observe_bars=18),
}


def timeline_parameters_for(
    primary_horizon: str, *, timelines: Mapping[str, TimelineParameters] | None = None
) -> TimelineParameters:
    """按交易级别取期限参数；未知级别一律拒绝（不借用别的级别的数字）。"""
    table = TIMELINE_BY_HORIZON if timelines is None else timelines
    try:
        return table[primary_horizon]
    except KeyError:
        raise TimelineContractError(
            f"no timeline parameters registered for primary_horizon {primary_horizon!r}; "
            f"registered: {sorted(table)}"
        ) from None


# ---------------------------------------------------------------------------
# 迁移与拒绝证据
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StateTransition:
    """一条已生效的状态迁移（可审计：哪个时点/哪根 K 线/因为什么）。"""

    from_state: OpportunityState
    to_state: OpportunityState
    at: datetime
    bar_index: int | None
    reason: str
    #: 同根双触（保护边界与确认信号落在同一根）时路径不可知，如实透传。
    path_uncertain: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "from_state": self.from_state.value,
            "to_state": self.to_state.value,
            "at": self.at.isoformat(),
            "bar_index": self.bar_index,
            "reason": self.reason,
            "path_uncertain": self.path_uncertain,
        }


@dataclass(frozen=True, slots=True)
class TransitionRejection:
    """一条被拒绝的输入/边（状态未变更；原因保留供审计与回归）。"""

    code: str
    at: datetime
    attempted_from: OpportunityState | None = None
    attempted_to: OpportunityState | None = None
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "at": self.at.isoformat(),
            "attempted_from": None if self.attempted_from is None else self.attempted_from.value,
            "attempted_to": None if self.attempted_to is None else self.attempted_to.value,
            "detail": self.detail,
        }


# ---------------------------------------------------------------------------
# episode 快照
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EpisodeSnapshot:
    """一个 episode 在最近一次扫描后的完整不可变状态。

    ``clock`` 只含**计入等待时钟**的完整 K 线（``opened_at >= created_at``），
    因此 ``bars_elapsed == len(clock)``；休市、中断、创建当根都不在里面。
    ``last_replayed_bar_index`` 是逐根回放到的位置，与 ``clock`` 不同：被看过但
    不计入时钟的 K 线（创建当根、创建前的旧根）也算已回放，不会重复计数。
    """

    identity: EpisodeIdentity
    state: OpportunityState
    created_at: datetime
    creation_bar_index: int
    timeline: TimelineParameters
    last_replayed_bar_index: int
    last_as_of: datetime
    clock: tuple[HorizonBar, ...] = ()
    attempts: int = 0
    accumulated_risk: Decimal = Decimal("0")
    max_attempts: int | None = None
    transitions: tuple[StateTransition, ...] = ()
    rejections: tuple[TransitionRejection, ...] = ()
    blocked_reasons: tuple[str, ...] = ()
    blocked_history: tuple[str, ...] = ()
    attempt_keys: frozenset[str] = frozenset()
    entry_deadline_at: datetime | None = None
    no_progress_deadline_at: datetime | None = None
    observation_deadline_at: datetime | None = None
    entry_deadline_bar_index: int | None = None
    no_progress_bar_index: int | None = None
    observation_bar_index: int | None = None
    entry_deadline_reached: bool = False
    review_reached: bool = False
    review_outcome: str | None = None
    observation_window_exhausted: bool = False
    time_exit_condition: str | None = None
    last_attempt_at: datetime | None = None
    lifecycle_version: str = LIFECYCLE_VERSION

    # -- 便捷视图 ---------------------------------------------------------

    @property
    def episode_id(self) -> str:
        return self.identity.episode_id

    @property
    def opportunity_id(self) -> str:
        return self.identity.opportunity_id

    @property
    def bars_elapsed(self) -> int:
        """机会创建之后已计入的完整所属级别 K 线根数（期限的唯一权威口径）。"""
        return len(self.clock)

    @property
    def is_terminal(self) -> bool:
        return is_terminal(self.state)

    @property
    def research_only(self) -> bool:
        return self.timeline.research_only

    @property
    def timeline_version(self) -> str:
        return self.timeline.timeline_version

    @property
    def entry_deadline_bar(self) -> int:
        return self.timeline.wait_bars

    @property
    def no_progress_deadline_bar(self) -> int:
        return self.timeline.review_bars

    @property
    def observation_deadline_bar(self) -> int:
        return self.timeline.observe_bars

    @property
    def wait_bars_remaining(self) -> int:
        return max(self.timeline.wait_bars - self.bars_elapsed, 0)

    @property
    def revival_attempts(self) -> int:
        """终态之后收到的「想回到活动态」的输入次数（复活成功必须恒为 0）。"""
        return sum(1 for item in self.rejections if item.code == REJECT_TERMINAL_NO_REVIVAL)

    @property
    def path_uncertain_transitions(self) -> tuple[StateTransition, ...]:
        return tuple(item for item in self.transitions if item.path_uncertain)

    @property
    def attempt_limit_reached(self) -> bool:
        return self.max_attempts is not None and self.attempts >= self.max_attempts

    def rejection_codes(self) -> tuple[str, ...]:
        return tuple(item.code for item in self.rejections)

    def as_dict(self) -> dict[str, Any]:
        def _iso(value: datetime | None) -> str | None:
            return None if value is None else value.isoformat()

        return {
            "episode_id": self.episode_id,
            "opportunity_id": self.opportunity_id,
            "identity": self.identity.as_dict(),
            "state": self.state.value,
            "is_terminal": self.is_terminal,
            "created_at": self.created_at.isoformat(),
            "creation_bar_index": self.creation_bar_index,
            "last_replayed_bar_index": self.last_replayed_bar_index,
            "last_as_of": self.last_as_of.isoformat(),
            "bars_elapsed": self.bars_elapsed,
            "attempts": self.attempts,
            "accumulated_risk": str(self.accumulated_risk),
            "max_attempts": self.max_attempts,
            "timeline": self.timeline.as_metadata(),
            "entry_deadline_bar": self.entry_deadline_bar,
            "no_progress_deadline_bar": self.no_progress_deadline_bar,
            "observation_deadline_bar": self.observation_deadline_bar,
            "entry_deadline_at": _iso(self.entry_deadline_at),
            "no_progress_deadline_at": _iso(self.no_progress_deadline_at),
            "observation_deadline_at": _iso(self.observation_deadline_at),
            "entry_deadline_bar_index": self.entry_deadline_bar_index,
            "no_progress_bar_index": self.no_progress_bar_index,
            "observation_bar_index": self.observation_bar_index,
            "entry_deadline_reached": self.entry_deadline_reached,
            "review_reached": self.review_reached,
            "review_outcome": self.review_outcome,
            "observation_window_exhausted": self.observation_window_exhausted,
            "time_exit_condition": self.time_exit_condition,
            "last_attempt_at": _iso(self.last_attempt_at),
            "blocked_reasons": list(self.blocked_reasons),
            "blocked_history": list(self.blocked_history),
            "transitions": [item.as_dict() for item in self.transitions],
            "rejections": [item.as_dict() for item in self.rejections],
            "lifecycle_version": self.lifecycle_version,
        }


@dataclass(frozen=True, slots=True)
class ObservationOutcome:
    """一次 ``observe`` 的结果：快照 + 是否新建 + 本次回放根数 + 拒绝码。"""

    episode: EpisodeSnapshot
    created: bool
    applied_bars: int = 0
    rejection: str | None = None

    @property
    def accepted(self) -> bool:
        return self.rejection is None


# ---------------------------------------------------------------------------
# 内部工具
# ---------------------------------------------------------------------------


def _review_outcome(observation: ScanObservation, timeline: TimelineParameters) -> str:
    """A13 无进展判据：最大有利移动 < 0.5 × 初始风险距离。

    没有「模拟入场」的 MFE 与初始风险距离就无法判定（入场区 ≠ 成交价），此时
    如实返回 ``undetermined_no_entry_fact``——绝不假设一个入场价把「无进展」凑出来，
    也不把「未知」写成「无进展」。
    """
    excursion = observation.favorable_excursion
    risk = observation.initial_risk
    if excursion is None or risk is None or risk <= 0:
        return REVIEW_UNDETERMINED
    if _ratio(excursion, risk) < timeline.no_progress_mfe_ratio:
        return REVIEW_NO_PROGRESS
    return REVIEW_PROGRESS


# ---------------------------------------------------------------------------
# Episode 追踪器
# ---------------------------------------------------------------------------


class EpisodeTracker:
    """内存 episode 注册表 + 状态机 + 期限时钟（单进程、线程安全、无持久化）。

    持久化与跨进程去重属发布/仓储层；本类只保证「同一 tracker 实例内」的幂等与
    单调性。写入用 ``RLock`` 串行化：并发提交同一观察时，先到的建 episode，后到的
    按「as_of 不前进且无新 K 线」判为重复，不会重复计数或重复新建。

    ``strict=True`` 把「非法边 / 尝试越界」从「记录 + 保持原状」升级为抛异常，
    用于开发期或回放校验时立刻暴露上游 bug；生产默认 ``False``——拒绝不等于崩溃，
    更不等于把历史改写。
    """

    def __init__(
        self,
        *,
        timelines: Mapping[str, TimelineParameters] | None = None,
        max_attempts: int | None = None,
        strict: bool = False,
    ) -> None:
        table = dict(TIMELINE_BY_HORIZON if timelines is None else timelines)
        for horizon, params in table.items():
            if not isinstance(params, TimelineParameters):
                raise TimelineContractError(
                    f"timeline for {horizon!r} must be TimelineParameters, "
                    f"got {type(params).__name__}"
                )
            if params.primary_horizon != horizon:
                raise TimelineContractError(
                    f"timeline key {horizon!r} does not match "
                    f"primary_horizon {params.primary_horizon!r}"
                )
        if max_attempts is not None:
            _require_int("max_attempts", max_attempts, minimum=1)
        self._timelines = table
        self._max_attempts = max_attempts
        self._strict = strict
        self._episodes: dict[str, EpisodeSnapshot] = {}
        self._lock = threading.RLock()

    # -- 只读访问 ---------------------------------------------------------

    def timeline_for(self, primary_horizon: str) -> TimelineParameters:
        return timeline_parameters_for(primary_horizon, timelines=self._timelines)

    def get(self, episode_id: str) -> EpisodeSnapshot:
        with self._lock:
            try:
                return self._episodes[episode_id]
            except KeyError:
                raise EpisodeNotFoundError(f"unknown episode_id {episode_id!r}") from None

    def episodes(self) -> tuple[EpisodeSnapshot, ...]:
        with self._lock:
            return tuple(self._episodes.values())

    def active_episodes(self) -> tuple[EpisodeSnapshot, ...]:
        """非终态 episode（终态不进「当前可用列表」，但仍在注册表里防复活）。"""
        with self._lock:
            return tuple(item for item in self._episodes.values() if not item.is_terminal)

    def find(
        self,
        *,
        instrument_id: str,
        primary_horizon: str,
        setup: SetupType,
        direction: Direction,
        anchor: AnchorIdentity,
    ) -> EpisodeSnapshot | None:
        """按身份要素查找（不暴露 tracker 内部键布局，也不因查询新建记录）。"""
        identity = EpisodeIdentity(
            instrument_id=instrument_id,
            primary_horizon=primary_horizon,
            setup=setup,
            direction=direction,
            anchor=anchor,
        )
        with self._lock:
            return self._episodes.get(identity.episode_id)

    # -- 主入口 -----------------------------------------------------------

    def observe(self, observation: ScanObservation) -> ObservationOutcome:
        """应用一次扫描观察；同一结构事件永远落到同一 episode。"""
        if not isinstance(observation, ScanObservation):
            raise LifecycleInputError(
                f"observation must be ScanObservation, got {type(observation).__name__}"
            )
        identity = identity_from_evaluation(observation.evaluation)
        with self._lock:
            existing = self._episodes.get(identity.episode_id)
            if existing is None:
                record = self._create(identity, observation)
                self._episodes[record.episode_id] = record
                return ObservationOutcome(episode=record, created=True)
            if existing.identity != identity:
                # 内容寻址碰撞：同 id 不同身份必须报错，不能静默合并两条历史。
                raise EpisodeIdentityError(
                    f"episode_id {identity.episode_id} already holds a different identity"
                )
            record, applied, rejection = self._advance(existing, observation)
            self._episodes[record.episode_id] = record
            return ObservationOutcome(
                episode=record, created=False, applied_bars=applied, rejection=rejection
            )

    def register_attempt(
        self,
        episode_id: str,
        *,
        at: datetime,
        risk_amount: Decimal | None = None,
        attempt_key: str | None = None,
    ) -> EpisodeSnapshot:
        """登记一次尝试；attempts 与累计风险只增不减，刷新不归零。

        - 终态 episode 不接受新尝试（否则「复活一个已失效事件」又能占额度）；
        - 同一 ``attempt_key`` 重复提交只记一次（并发/重试去重）；
        - 配置了 ``max_attempts`` 时到上限即拒绝；未配置则如实暴露 None，
          不发明默认上限。
        """
        at_utc = _require_utc("at", at)
        if risk_amount is not None:
            risk = _require_decimal("risk_amount", risk_amount)
            if risk < 0:
                raise LifecycleInputError(f"risk_amount must be >= 0, got {risk}")
        else:
            risk = Decimal("0")
        if attempt_key is not None and (not isinstance(attempt_key, str) or not attempt_key):
            raise LifecycleInputError("attempt_key must be a non-empty string when provided")
        with self._lock:
            record = self._require(episode_id)
            if record.is_terminal:
                return self._reject_and_store(
                    record,
                    REJECT_ATTEMPT_AFTER_TERMINAL,
                    at_utc,
                    detail=f"episode is {record.state.value}; attempts must not be revived",
                    strict_error=AttemptLimitError,
                )
            if attempt_key is not None and attempt_key in record.attempt_keys:
                return self._reject_and_store(
                    record,
                    REJECT_DUPLICATE_ATTEMPT,
                    at_utc,
                    detail=f"attempt_key {attempt_key!r} already counted",
                )
            if record.max_attempts is not None and record.attempts >= record.max_attempts:
                return self._reject_and_store(
                    record,
                    REJECT_ATTEMPT_LIMIT,
                    at_utc,
                    detail=f"attempts={record.attempts} >= max_attempts={record.max_attempts}",
                    strict_error=AttemptLimitError,
                )
            keys = record.attempt_keys
            if attempt_key is not None:
                keys = keys | {attempt_key}
            updated = replace(
                record,
                attempts=record.attempts + 1,
                accumulated_risk=record.accumulated_risk + risk,
                attempt_keys=keys,
                last_attempt_at=at_utc,
            )
            self._episodes[updated.episode_id] = updated
            return updated

    def close_episode(
        self,
        episode_id: str,
        *,
        at: datetime,
        fact: str,
        reason: str = "closed_by_exit_fact",
    ) -> EpisodeSnapshot:
        """由**显式出场事实**把 triggered episode 标为 closed。

        没有 ``fact``（成交/退出记录引用）一律拒绝：首版不推断真实持仓，也不把
        「观察期耗尽」写成「已平仓」（G-O03「没有入场事实推断真实持有 0 次」）。
        """
        at_utc = _require_utc("at", at)
        if not isinstance(fact, str) or not fact.strip():
            raise EntryFactRequiredError(
                f"{REJECT_CLOSE_WITHOUT_ENTRY}: closing an episode requires an explicit "
                "entry/exit fact reference; holding must not be inferred from opportunity state"
            )
        with self._lock:
            record = self._require(episode_id)
            if record.is_terminal:
                return self._reject_and_store(
                    record,
                    REJECT_TERMINAL_NO_REVIVAL,
                    at_utc,
                    attempted_to=OpportunityState.CLOSED,
                    detail=f"episode is already {record.state.value}; terminal states are final",
                )
            if OpportunityState.CLOSED not in TRANSITION_TABLE[record.state]:
                return self._reject_and_store(
                    record,
                    REJECT_ILLEGAL_TRANSITION,
                    at_utc,
                    attempted_to=OpportunityState.CLOSED,
                    detail=(
                        f"{record.state.value} -> closed is not a legal edge; only a triggered "
                        "opportunity can be closed by an exit fact"
                    ),
                )
            updated = self._transition(
                record,
                OpportunityState.CLOSED,
                at=at_utc,
                bar_index=self._current_bar_index(record),
                reason=f"{reason}:{fact.strip()}",
            )
            # 收盘时刻不推进 ``last_as_of``：那条水位线只由扫描推进，否则一次
            # 「提前登记的未来出场」会让下一次真实扫描被误判成迟到消息。
            self._episodes[updated.episode_id] = updated
            return updated

    # -- 创建 -------------------------------------------------------------

    def _create(self, identity: EpisodeIdentity, observation: ScanObservation) -> EpisodeSnapshot:
        state = observation.evaluation.state
        if state is None:
            raise EpisodeIdentityError(
                "evaluation produced no candidate; no episode can be created "
                f"(reason: {observation.evaluation.reason})"
            )
        if state not in _CREATABLE_STATES:
            raise EpisodeIdentityError(
                f"a new episode cannot start in {state!r}; expired/closed require a timeline "
                "or an explicit exit fact"
            )
        if not observation.bars:
            raise LifecycleInputError(
                "the creating observation must contain at least one closed bar; "
                "an episode cannot be anchored to an empty window"
            )
        timeline = self.timeline_for(identity.primary_horizon)
        creation_bar_index = observation.bars[-1].bar_index
        blocked = tuple(kind.value for kind in observation.interruptions)
        return EpisodeSnapshot(
            identity=identity,
            state=state,
            created_at=observation.as_of,
            creation_bar_index=creation_bar_index,
            timeline=timeline,
            last_replayed_bar_index=creation_bar_index,
            last_as_of=observation.as_of,
            max_attempts=self._max_attempts,
            blocked_reasons=blocked,
            blocked_history=_merge_history((), blocked),
        )

    # -- 推进 -------------------------------------------------------------

    def _advance(
        self, record: EpisodeSnapshot, observation: ScanObservation
    ) -> tuple[EpisodeSnapshot, int, str | None]:
        """推进一个 episode；重复投递按三路落地（2026-11-17 文档化）。

        重复/重放有**三条**不同路径，容易被误读成一条，故在此固定语义
        （由 ``test_trading_workspace_pit_consistency.py`` 断言三路都出现）：

        1. ``as_of`` 早于 ``last_as_of`` → ``REJECT_DUPLICATE_OR_STALE``
           （记录一次 rejection；时间不可倒流）。
        2. 活态 episode 的**完全相同**重投（同一 as_of、无新 bar）→
           ``duplicate_or_stale``，同样记 rejection。
        3. **终态** episode 重投**它自己当前的状态** → **静默 no-op**：
           ``outcome.rejection is None``、状态不变、attempts 不变。这不是
           漏检——终态重投是刷新时的正常现象，记成 rejection 会让
           ``revival_attempts`` 被例行刷新污染。

        注意：终态 episode 冻结了 ``last_replayed_bar_index``，因此带「更新 bar」
        的重投技术上会绕过上面第 2 条；若它携带**不同**的状态则走
        ``terminal_state_no_revival``（终态无出边），而携带**相同**状态仍是第 3 条
        的 no-op。顺序即实现顺序，改动时须同时更新该测试。
        """
        if observation.as_of < record.last_as_of:
            return (
                self._record_rejection(
                    record,
                    REJECT_DUPLICATE_OR_STALE,
                    observation.as_of,
                    detail=(
                        f"as_of {observation.as_of.isoformat()} is earlier than "
                        f"last_as_of {record.last_as_of.isoformat()}"
                    ),
                ),
                0,
                REJECT_DUPLICATE_OR_STALE,
            )

        new_bars = tuple(
            bar for bar in observation.bars if bar.bar_index > record.last_replayed_bar_index
        )
        if observation.as_of == record.last_as_of and not new_bars:
            # 同一时刻同一批数据的重投（并发重复/刷新）：幂等，不重复计数。
            return (
                self._record_rejection(
                    record,
                    REJECT_DUPLICATE_OR_STALE,
                    observation.as_of,
                    detail=(
                        f"as_of {observation.as_of.isoformat()} already processed and the window "
                        "carries no newer bar (concurrent duplicate / refresh)"
                    ),
                ),
                0,
                REJECT_DUPLICATE_OR_STALE,
            )

        base = replace(record, last_as_of=max(record.last_as_of, observation.as_of))

        # 终态：不再接受价格证据；只有「想回活动态」会被登记为复活请求。
        if record.is_terminal:
            target = observation.evaluation.state
            code: str | None = None
            if target is not None and target is not record.state:
                code = REJECT_TERMINAL_NO_REVIVAL
                base = self._record_rejection(
                    base,
                    code,
                    observation.as_of,
                    attempted_from=record.state,
                    attempted_to=target,
                    detail=(
                        f"{record.state.value} is terminal; a later scan reporting "
                        f"{target.value} cannot revive this episode (price recovery is not "
                        "new evidence about this structure event)"
                    ),
                )
            return base, 0, code

        # 迟到消息：整窗都早于已回放位置。忽略，不回滚。
        if observation.bars and observation.bars[-1].bar_index < record.last_replayed_bar_index:
            return (
                self._record_rejection(
                    base,
                    REJECT_LATE_MESSAGE,
                    observation.as_of,
                    detail=(
                        f"window ends at bar {observation.bars[-1].bar_index} but replay is "
                        f"already at {record.last_replayed_bar_index}"
                    ),
                ),
                0,
                REJECT_LATE_MESSAGE,
            )

        if observation.interruptions and new_bars:
            # 自相矛盾：既声明中断又给出新 K 线。不猜哪一侧权威，也不推进 as_of，
            # 让调用方修正后重投（否则「中断」会被静默降级成「没有中断」）。
            blocked = tuple(kind.value for kind in observation.interruptions)
            updated = self._record_rejection(
                record,
                REJECT_INCONSISTENT,
                observation.as_of,
                detail=(
                    "interruption declared together with newer closed bars; refusing to guess "
                    "whether the bars or the interruption is authoritative"
                ),
            )
            return (
                replace(
                    updated,
                    blocked_reasons=blocked,
                    blocked_history=_merge_history(updated.blocked_history, blocked),
                ),
                0,
                REJECT_INCONSISTENT,
            )

        replayed, applied, gap = self._replay(base, observation)
        blocked: list[str] = [kind.value for kind in observation.interruptions]

        if gap is not None:
            blocked.append(f"{REJECT_DATA_GAP}:{gap[0]}-{gap[1]}")
            # 空洞未补齐：冻结状态，不跳读最新价，等补齐后逐根回放。
            updated = replace(
                replayed,
                blocked_reasons=tuple(blocked),
                blocked_history=_merge_history(replayed.blocked_history, blocked),
            )
            return updated, applied, REJECT_DATA_GAP

        if observation.interruptions:
            # 中断 ≠ 价格条件失败：不应用评测结论，只登记限制，时钟已按真实与否推进。
            updated = replace(
                replayed,
                blocked_reasons=tuple(blocked),
                blocked_history=_merge_history(replayed.blocked_history, blocked),
            )
            return updated, applied, None

        with_state = self._apply_state(replayed, observation)
        with_time = self._apply_timeline(with_state, observation)
        updated = replace(with_time, blocked_reasons=())
        return updated, applied, None

    def _replay(
        self, record: EpisodeSnapshot, observation: ScanObservation
    ) -> tuple[EpisodeSnapshot, int, tuple[int, int] | None]:
        """逐根回放新 K 线：顺序推进 ``last_replayed_bar_index``，缺口即冻结。

        返回 ``(更新后的快照, 本次真正回放的根数, 缺口区间或 None)``。缺口存在时只
        推进到空洞前一根——空洞之后的 K 线即使已在窗口里也不计入、不触发状态判定，
        等补齐后按原顺序重新回放（这正是「不能只看最新价跳过中间失效」）。
        """
        pending = tuple(
            bar for bar in observation.bars if bar.bar_index > record.last_replayed_bar_index
        )
        if not pending:
            return record, 0, None
        expected = record.last_replayed_bar_index + 1
        applied: list[HorizonBar] = []
        gap: tuple[int, int] | None = None
        for bar in pending:
            if bar.bar_index != expected:
                gap = (expected, bar.bar_index - 1)
                break
            applied.append(bar)
            expected += 1
        if not applied:
            return record, 0, gap
        counted = tuple(bar for bar in applied if bar.opened_at >= record.created_at)
        updated = replace(
            record,
            last_replayed_bar_index=applied[-1].bar_index,
            clock=record.clock + counted,
        )
        return updated, len(applied), gap

    def _apply_state(
        self, record: EpisodeSnapshot, observation: ScanObservation
    ) -> EpisodeSnapshot:
        """把评测结论落到状态机上（含路径展开与期限前置检查）。"""
        target = observation.evaluation.state
        if target is None:
            # 评测在本轮没有产生候选（结构前提不再成立等）：不改写既有历史，
            # 只如实登记「本轮没有候选」，避免把缺条件写成失效。
            return self._record_rejection(
                record,
                REJECT_NO_CANDIDATE,
                observation.as_of,
                detail=(
                    f"evaluation reported no candidate this scan (reason: "
                    f"{observation.evaluation.reason}); the episode state is left unchanged"
                ),
            )
        if target is record.state:
            return record

        steps = self._state_steps(record, target, observation)
        if steps is None:
            code = (
                REJECT_TERMINAL_NO_REVIVAL
                if record.state in TERMINAL_STATES
                else REJECT_ILLEGAL_TRANSITION
            )
            allowed = TRANSITION_TABLE[record.state]
            detail = (
                f"{record.state.value} -> {target.value} is not a legal edge "
                f"(legal successors: {[item.value for item in allowed]}); "
                f"evaluation reason: {observation.evaluation.reason}"
            )
            if target is OpportunityState.TRIGGERED and record.state is OpportunityState.WATCHING:
                detail = (
                    "watching -> triggered needs the intermediate armed step to be proven by "
                    "touch_bar_index < trigger_bar_index; a compressed path without that "
                    "evidence is refused instead of being flattened into one synthetic jump"
                )
            if self._strict:
                raise StateTransitionError(detail)
            return self._record_rejection(
                record,
                code,
                observation.as_of,
                attempted_from=record.state,
                attempted_to=target,
                detail=detail,
            )

        # 期限前置：确认根落在等待窗口之外 ⇒ 本 episode 早已过期，迟到确认属于新事件。
        if target is OpportunityState.TRIGGERED:
            missed = self._entry_deadline_missed_by(record, observation)
            if missed is not None:
                expired = self._transition(
                    replace(
                        record,
                        entry_deadline_reached=True,
                        entry_deadline_at=missed.closed_at,
                        entry_deadline_bar_index=missed.bar_index,
                    ),
                    OpportunityState.EXPIRED,
                    at=missed.closed_at,
                    bar_index=missed.bar_index,
                    reason="entry_deadline_reached",
                )
                return self._record_rejection(
                    expired,
                    REJECT_ENTRY_DEADLINE_MISSED,
                    observation.as_of,
                    attempted_from=record.state,
                    attempted_to=OpportunityState.TRIGGERED,
                    detail=(
                        f"trigger bar {observation.evaluation.trigger_bar_index} is later than "
                        f"the entry-deadline bar {missed.bar_index} "
                        f"(wait_bars={record.timeline.wait_bars}); the confirmation belongs to "
                        "a new structure event, not a late entry on this episode"
                    ),
                )

        updated = record
        for step_state, step_bar, step_reason, step_uncertain in steps:
            updated = self._transition(
                updated,
                step_state,
                at=observation.as_of,
                bar_index=step_bar,
                reason=step_reason,
                path_uncertain=step_uncertain,
            )
        return updated

    def _state_steps(
        self,
        record: EpisodeSnapshot,
        target: OpportunityState,
        observation: ScanObservation,
    ) -> list[tuple[OpportunityState, int, str, bool]] | None:
        """返回要依次写入的迁移序列；不可达返回 None。

        直接边就是一步。``watching → triggered`` 在边表里**不存在**，但一次扫描就能
        同时看到「已触碰」与「已确认」两件事；此时用评测给出的
        ``touch_bar_index`` / ``trigger_bar_index`` 断言中间那道 armed 真的发生过，
        再补录两步。证据不全 (缺 touch、touch >= trigger) 时返回 None —— 宁可拒绝，
        也不把两个事件压成一个合成跳（那会让状态历史无法回放）。
        """
        # 路径未知标记随评测结论一起搬到迁移记录：同根双触的迁移本身就是「不可知」，
        # 不能因为落到了 invalidated 就把它当确定结论。
        current = record.state
        uncertain = observation.evaluation.path_uncertain
        if target in TRANSITION_TABLE[current]:
            bar_index = self._step_bar_index(record, observation)
            return [(target, bar_index, observation.evaluation.reason, uncertain)]
        if current is OpportunityState.WATCHING and target is OpportunityState.TRIGGERED:
            touch = observation.evaluation.touch_bar_index
            trigger = observation.evaluation.trigger_bar_index
            if touch is None or trigger is None or touch >= trigger:
                return None
            return [
                (
                    OpportunityState.ARMED,
                    touch,
                    "armed_awaiting_confirmation (replayed from touch_bar_index)",
                    False,
                ),
                (
                    OpportunityState.TRIGGERED,
                    trigger,
                    observation.evaluation.reason,
                    uncertain,
                ),
            ]
        return None

    def _step_bar_index(self, record: EpisodeSnapshot, observation: ScanObservation) -> int:
        """迁移落点根位：优先用评测证据根，退化为已回放到的位置（恒有值）。"""
        evaluation = observation.evaluation
        if record.state is OpportunityState.WATCHING and evaluation.touch_bar_index is not None:
            return evaluation.touch_bar_index
        if evaluation.trigger_bar_index is not None:
            return evaluation.trigger_bar_index
        if observation.bars:
            return observation.bars[-1].bar_index
        return self._current_bar_index(record)

    def _entry_deadline_missed_by(
        self, record: EpisodeSnapshot, observation: ScanObservation
    ) -> HorizonBar | None:
        """确认根是否落在等待窗口之外；是则返回等待窗口最后一根（期限根）。

        只有「即将触发/已触发」需要这道检查。位置口径：``setups`` 的
        ``trigger_bar_index`` 与 ``HorizonBar.bar_index`` 使用同一套序列编号（与结构位
        ``bar_index`` 一致）。无法定位确认根时**不臆测**，交给期限状态机处置。
        """
        trigger_index = observation.evaluation.trigger_bar_index
        if trigger_index is None:
            return None
        timeline = record.timeline
        if record.bars_elapsed < timeline.wait_bars:
            return None
        deadline_bar = record.clock[timeline.wait_bars - 1]
        if trigger_index <= deadline_bar.bar_index:
            return None
        return deadline_bar

    def _apply_timeline(
        self, record: EpisodeSnapshot, observation: ScanObservation
    ) -> EpisodeSnapshot:
        """按完整 K 线根数推进三个期限；先登记复核证据，再判定过期。"""
        if record.is_terminal:
            return record
        timeline = record.timeline
        elapsed = record.bars_elapsed
        updates: dict[str, Any] = {}

        if elapsed >= timeline.review_bars and not record.review_reached:
            review_bar = record.clock[timeline.review_bars - 1]
            updates["review_reached"] = True
            updates["no_progress_deadline_at"] = review_bar.closed_at
            updates["no_progress_bar_index"] = review_bar.bar_index
            outcome = _review_outcome(observation, timeline)
            updates["review_outcome"] = outcome
            if outcome == REVIEW_NO_PROGRESS:
                updates["time_exit_condition"] = TIME_EXIT_NO_PROGRESS

        if elapsed >= timeline.observe_bars and not record.observation_window_exhausted:
            observation_bar = record.clock[timeline.observe_bars - 1]
            updates["observation_window_exhausted"] = True
            updates["observation_deadline_at"] = observation_bar.closed_at
            updates["observation_bar_index"] = observation_bar.bar_index

        updated = replace(record, **updates)

        if updated.state in _ENTRY_WINDOW_STATES and elapsed >= timeline.wait_bars:
            deadline_bar = record.clock[timeline.wait_bars - 1]
            updated = replace(
                updated,
                entry_deadline_reached=True,
                entry_deadline_at=deadline_bar.closed_at,
                entry_deadline_bar_index=deadline_bar.bar_index,
            )
            # 期限在「等待窗口最后一根收盘」时就已经到了：迁移时刻/根位记那根，
            # 而不是本次扫描时刻——否则迟一天扫到就把过期日期也推迟一天。
            return self._transition(
                updated,
                OpportunityState.EXPIRED,
                at=deadline_bar.closed_at,
                bar_index=deadline_bar.bar_index,
                reason="entry_deadline_reached",
            )

        if updated.observation_window_exhausted and updated.state is OpportunityState.TRIGGERED:
            # 已触发但没有入场/出场事实：只登记时间退出条件，绝不改写成 closed。
            # 已有的「复核无进展」证据优先保留，不被观察上限覆盖。
            if updated.time_exit_condition is None:
                updated = replace(updated, time_exit_condition=TIME_EXIT_OBSERVATION)
        return updated

    # -- 迁移原语 ---------------------------------------------------------

    def _transition(
        self,
        record: EpisodeSnapshot,
        target: OpportunityState,
        *,
        at: datetime,
        bar_index: int | None,
        reason: str,
        path_uncertain: bool = False,
    ) -> EpisodeSnapshot:
        if target is record.state:
            return record
        if target not in TRANSITION_TABLE[record.state]:
            raise StateTransitionError(
                f"internal transition {record.state.value} -> {target.value} is not in "
                "TRANSITION_TABLE"
            )
        transition = StateTransition(
            from_state=record.state,
            to_state=target,
            at=at,
            bar_index=bar_index,
            reason=reason,
            path_uncertain=path_uncertain,
        )
        return replace(record, state=target, transitions=record.transitions + (transition,))

    def _current_bar_index(self, record: EpisodeSnapshot) -> int:
        if record.clock:
            return record.clock[-1].bar_index
        return record.creation_bar_index

    def _require(self, episode_id: str) -> EpisodeSnapshot:
        try:
            return self._episodes[episode_id]
        except KeyError:
            raise EpisodeNotFoundError(f"unknown episode_id {episode_id!r}") from None

    def _record_rejection(
        self,
        record: EpisodeSnapshot,
        code: str,
        at: datetime,
        *,
        attempted_from: OpportunityState | None = None,
        attempted_to: OpportunityState | None = None,
        detail: str = "",
    ) -> EpisodeSnapshot:
        rejection = TransitionRejection(
            code=code,
            at=at,
            attempted_from=attempted_from,
            attempted_to=attempted_to,
            detail=detail,
        )
        return replace(record, rejections=record.rejections + (rejection,))

    def _reject_and_store(
        self,
        record: EpisodeSnapshot,
        code: str,
        at: datetime,
        *,
        detail: str,
        attempted_from: OpportunityState | None = None,
        attempted_to: OpportunityState | None = None,
        strict_error: type[LifecycleError] | None = None,
    ) -> EpisodeSnapshot:
        """记录拒绝并落回注册表（拒绝也是状态，必须可审计、不能丢）。"""
        if self._strict and strict_error is not None:
            raise strict_error(detail)
        updated = self._record_rejection(
            record,
            code,
            at,
            attempted_from=attempted_from,
            attempted_to=attempted_to,
            detail=detail,
        )
        self._episodes[updated.episode_id] = updated
        return updated


def make_observation(
    *,
    evaluation: SetupEvaluation,
    bars: Sequence[HorizonBar],
    as_of: datetime | None = None,
    interruptions: Sequence[InterruptionKind] = (),
    favorable_excursion: Decimal | None = None,
    initial_risk: Decimal | None = None,
) -> ScanObservation:
    """构造扫描观察的便捷入口（as_of 默认取评测自身 as_of，避免两处手填不一致）。"""
    return ScanObservation(
        as_of=as_of if as_of is not None else evaluation.provenance.as_of,
        bars=tuple(bars),
        evaluation=evaluation,
        interruptions=tuple(interruptions),
        favorable_excursion=favorable_excursion,
        initial_risk=initial_risk,
    )


def observe_scan(
    tracker: EpisodeTracker,
    *,
    evaluations: Sequence[SetupEvaluation],
    bars: Sequence[HorizonBar],
    as_of: datetime,
    interruptions: Sequence[InterruptionKind] = (),
    excursion_by_key: Mapping[tuple[SetupType, Direction], tuple[Decimal, Decimal]] | None = None,
) -> tuple[ObservationOutcome, ...]:
    """把一次扫描产出的多条评测批量喂给 tracker（服务层编排入口）。

    ``setups.evaluate_setups`` 会同时给出「产生了机会」与「本轮没有候选」的组合；
    后者没有锚点、没有 episode 可归属，属于**正常结果**而不是错误。本函数把它跳过，
    其余逐条 ``observe``，返回实际落库的结果（顺序与传入一致）。

    ``excursion_by_key`` 按 ``(setup, direction)`` 提供 ``(最大有利移动, 初始风险距离)``，
    供到达复核点时判定「无进展」；缺项时结论是 ``undetermined_no_entry_fact``，
    不会凭空当作有进展或无进展。
    """
    excursion_by_key = excursion_by_key or {}
    outcomes: list[ObservationOutcome] = []
    for evaluation in evaluations:
        if evaluation.state is None or evaluation.anchor is None:
            continue
        key = (evaluation.setup, evaluation.direction)
        excursion, risk = excursion_by_key.get(key, (None, None))
        outcomes.append(
            tracker.observe(
                make_observation(
                    evaluation=evaluation,
                    bars=bars,
                    as_of=as_of,
                    interruptions=interruptions,
                    favorable_excursion=excursion,
                    initial_risk=risk,
                )
            )
        )
    return tuple(outcomes)


__all__ = [
    "EPISODE_ID_PREFIX",
    "HORIZON_BAR_INTERVAL",
    "IDENTITY_VERSION",
    "LIFECYCLE_VERSION",
    "REJECT_ATTEMPT_AFTER_TERMINAL",
    "REJECT_ATTEMPT_LIMIT",
    "REJECT_CLOSE_WITHOUT_ENTRY",
    "REJECT_DATA_GAP",
    "REJECT_DUPLICATE_ATTEMPT",
    "REJECT_DUPLICATE_OR_STALE",
    "REJECT_ENTRY_DEADLINE_MISSED",
    "REJECT_ILLEGAL_TRANSITION",
    "REJECT_INCONSISTENT",
    "REJECT_LATE_MESSAGE",
    "REJECT_NO_CANDIDATE",
    "REJECT_TERMINAL_NO_REVIVAL",
    "REVIEW_NO_PROGRESS",
    "REVIEW_PROGRESS",
    "REVIEW_UNDETERMINED",
    "TERMINAL_STATES",
    "TIMELINE_BY_HORIZON",
    "TIMELINE_VERSION",
    "TIME_EXIT_NO_PROGRESS",
    "TIME_EXIT_OBSERVATION",
    "TRANSITION_TABLE",
    "AnchorIdentity",
    "AttemptLimitError",
    "EntryFactRequiredError",
    "EpisodeIdentity",
    "EpisodeIdentityError",
    "EpisodeNotFoundError",
    "EpisodeSnapshot",
    "EpisodeTracker",
    "HorizonBar",
    "InterruptionKind",
    "LifecycleError",
    "LifecycleInputError",
    "ObservationOutcome",
    "ScanObservation",
    "StateTransition",
    "StateTransitionError",
    "TimelineContractError",
    "TimelineParameters",
    "TransitionRejection",
    "identity_from_evaluation",
    "is_terminal",
    "legal_successors",
    "make_observation",
    "observe_scan",
    "timeline_parameters_for",
]
