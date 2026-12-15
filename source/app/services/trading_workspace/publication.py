"""交易工作区发布与写事务边界（P01.4 / G-S01—G-S04，2026-11-17）。

本模块是工作区**任何模块开始写库之前**必须先就位的基础设施（P11 预检阻断项 #3）。
它只做四件事，且四件事彼此可独立验证：

1. **去重刷新任务（G-S01）** —— 同一 ``RefreshScope``（instrument+horizon+product+
   输入身份）的并发刷新请求只产生 **1 个活动任务**；任务终态不可被迟到回执复活；
   任务成功后消费方按回执里的 ``input_version`` / ``snapshot_id`` 重读发布头，
   必须读到**预期的新输入版本**（读到旧版本即视为失败，不得静默接受）。

2. **发布头（G-S04）** —— 一次发布是原子的。做法：新版本先作为 ``tw_publication``
   行写入（尚未被任何头引用），同一事务内把 ``tw_publish_head`` 指针切到新行并推进
   ``seq``，最后 commit。``tw_publish_head`` 指向 ``tw_publication`` 的外键是
   ``DEFERRABLE INITIALLY DEFERRED``，因此"头必须指向同 scope 的完整版本"这一
   不变量由 SQLite 在 **commit 时**校验：写头那一刻不校验，提交那一刻校验。任何
   注入失败（写入 / flush / 切头 / commit）都让整个事务回滚，头只会停留在
   **完整旧版**；commit 成功之后才可能变成**完整新版**。中间态 0。

3. **LKG 投影（G-S03）** —— 读取已发布头时做**可核验**校验：``identity_json`` 里的
   投影输入重新走一遍 ``projection.build_published_view``，内容寻址 id 必须与
   ``snapshot_id``、``body_json`` 内的 ``published_view.snapshot_id`` 三者一致。
   任何一类失败（缓存冷/旧/坏、超时、429、部分依赖失败、全依赖失败、晚响应）都
   保留这份 LKG 原文，只把**系统态**标成 stale/unavailable；**市场态**（机会、
   方向、价位）原封不动。错误回执永远不会被成功化。

4. **写事务边界（G-S02）** —— 所有写入统一走 ``DatabaseManager.writer_session``
   （AGENTS §九.4）：进程内 writer lock 覆盖"写入 + flush + commit/rollback"完整
   边界；``OperationalError`` 后当前 session 已由 writer_session rollback 并 close，
   本模块**只**用**新的** writer session 重试，且在重试前断言写门已彻底释放
   （``_writer_depth == 0`` / 无 ambient session），杜绝 poisoned session 复用。

与投影层对齐（G-S04 判据的一部分）：发布头里的 ``snapshot_id`` **不是**本模块自己
算的，而是调用 ``projection.build_published_view`` 得到；读取时用同一函数从
``identity_json`` 重算并比对——同输入同 id，不存在第二套哈希口径。

明确的**非持久化**边界（不得声称已落库）：

- 正在执行的刷新任务本身（``asyncio.Task``）、其取消状态与算力占用只在进程内；
  任务**回执**、发布版本与发布头是持久化的，所以进程重启后可以靠回执表把
  queued/running 判成 ``interrupted``，并保留旧头继续服务 LKG。
- 去重/写入的计数器（``stats``）只在内存里。
- 本模块**不**实现多进程协调：SQLite 单写边界结论只适用于**单进程**。多进程部署
  前必须迁移 PostgreSQL（AGENTS §九.4 末段）。去重表的 partial unique index 是跨
  进程的兜底声明，但进程内 ``asyncio.Lock`` 不是。

5. **研究计划闭环（U2）** —— ``tw_plan`` 持久化冻结条件（入场区/保护止损/目标/
  费用口径）与幂等键；``tw_plan_budget_account`` 保存显式声明的研究预算总额；
   ``tw_plan_ledger`` 是**追加式**（append-only）预留/释放事实流。预留 = 写一条
   ``reserve`` 事实 + 推进状态；释放 = 写一条 ``release`` 事实 + 推进状态。预算
   占用永远由事实流求和得出（Decimal，绝不用 SQL ``SUM()`` 求和 TEXT 列——那会把
   金额降级成 REAL/float）。计划是**研究假设资金**，不是实账订单。

数据库变更策略（migration 思维，roadmap §6）：只**新增**表与索引，``CREATE TABLE
IF NOT EXISTS`` / ``CREATE INDEX IF NOT EXISTS``；既有表只用 PRAGMA 守卫的
``ALTER TABLE ... ADD COLUMN`` 加列，不改写/不重建/不删除。旧版本代码可以继续只读
运行（它不认识这些新表/新列）。``PUBLICATION_SCHEMA_VERSION`` 是**发布链路**的升级
锚点；U2 计划闭环的加列与两张新表另有 ``PLAN_SCHEMA_VERSION`` 锚点（见其定义处）：

- ``tw-plan-v1``（2026-11-18，U2）：``tw_plan`` 新增 ``entry_zone_low_text`` /
  ``entry_zone_high_text`` / ``protective_stop_text`` / ``targets_json`` /
  ``costs_json`` / ``payload_sha256`` 六列（老行保持 NULL，语义为「升级前保存、
  未冻结几何」）；新增 ``tw_plan_budget``（研究预算声明，按 horizon+market 唯一）
  与 ``tw_plan_ledger``（追加式预留/释放事实流）两张表 + 索引。无数据回填、
  无删除、无重命名。
- ``tw-judgment-v1``（2026-11-18，J1/C67）：``tw_judgment`` 新增 15 列（目标/
  到期/规则版本/费用假设/数据新鲜度/支持与反对证据/数量未知原因/修订链/内容
  摘要），老行保持 NULL（语义为「升级前留存，未冻结这些字段」）；新增
  ``tw_judgment_event``（**追加式**结果事实，``UNIQUE (judgment_id,
  bar_open_ms)`` 保证同判断同 K 线最多一条）与 ``tw_judgment_tracking``
  （游标 + 阶段 + 租约；崩溃恢复的唯一可变状态）。无数据回填、无删除、
  无重命名。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation, localcontext
from enum import Enum
from typing import Any
from uuid import uuid4

from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError

from app.schemas.trading_workspace import CONTRACT_VERSION
from app.services.trading_workspace.projection import PROJECTION_VERSION, build_published_view

logger = logging.getLogger(__name__)

# 发布库结构版本。任何 DDL 变化都必须同时提升此版本并在本模块文档里写明迁移说明。
PUBLICATION_SCHEMA_VERSION = "tw-publication-v1"
# U2 计划闭环结构锚点（2026-11-18）。``tw_plan`` 的加列与两张新表有自己的升级
# 锚点，理由：``tw-publication-v1`` 已被发布链路的既有门禁钉住（本次不改发布语义、
# 不改既有表，只做纯增量）；把计划域版本单列，才能让"计划结构升级"与"发布结构升级"
# 分别审计与回滚判断。
#
# ``tw-plan-v2``（2026-11-22 审计修正）：新增 ``geometry_basis_json``——
# ``geometry_frozen`` 只说明"值已落库可读回"，不说明"值来自发布体"。客户端自算的
# 目标因此能和发布价位长得一样，页面出现"已保存目标"与"没有可核验目标"并存的矛盾。
# 新列逐字段记录来源（published / user_assumption / unknown）；老行保持 NULL =
# 来源未知，读取方不得补成 published。
PLAN_SCHEMA_VERSION = "tw-plan-v2"
# J1 判断留存结构锚点（2026-11-18，C67）。``tw_judgment`` 的加列与两个新表
# （``tw_judgment_event`` / ``tw_judgment_tracking``）同理单列锚点：留存与追踪
# 是独立生命周期（发布写 / 后台推进），与发布链路版本分开审计。
JUDGMENT_SCHEMA_VERSION = "tw-judgment-v1"
# 写事务遇到 SQLite 锁错误时的最大重试次数（每次重试都使用**新的** writer session）。
WRITE_RETRY_ATTEMPTS = 5
WRITE_RETRY_BASE_DELAY_SECONDS = 0.02
# phase 必须是 ASCII 标识符（与 refresh_jobs 同口径）。
MAX_PHASE_LENGTH = 80


# ---------------------------------------------------------------------------
# 错误类型
# ---------------------------------------------------------------------------


class PublicationError(RuntimeError):
    """发布层的领域错误基类。"""


class PublicationIntegrityError(PublicationError):
    """已发布内容自检失败（哈希/投影 id/合同版本不一致）——不得当作 LKG 使用。"""


class StalePublication(PublicationError):
    """晚响应：计算结果基于的输入时钟落后于当前发布头。"""


class WriteContention(PublicationError):
    """写事务重试用尽仍未恢复（记为未恢复锁错误）。"""


class WriterGateLeaked(PublicationError):
    """写门在失败后仍被持有：说明 session 可能被复用，必须硬失败。"""


class RefreshFailure(RuntimeError):
    """刷新任务失败（携带分类错误码与逐依赖状态）。

    ``dependencies`` 描述每个输入来源的可用性；LKG 投影据此区分"部分失败"
    与"全依赖失败"，但两者都保留 LKG 原文。
    """

    def __init__(
        self,
        code: str,
        message: str = "",
        *,
        dependencies: Sequence[DependencyStatus] = (),
    ) -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message or code
        self.dependencies = tuple(dependencies)


# ---------------------------------------------------------------------------
# 状态枚举与值对象
# ---------------------------------------------------------------------------


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"


ACTIVE_JOB_STATUSES = frozenset({JobStatus.QUEUED.value, JobStatus.RUNNING.value})
TERMINAL_JOB_STATUSES = frozenset({JobStatus.SUCCESS.value, JobStatus.FAILED.value})


class SystemState(str, Enum):
    """系统可用性（与市场方向/结论正交，AGENTS §九.1）。"""

    READY = "ready"
    REFRESHING = "refreshing"
    STALE = "stale"
    MISSING = "missing"
    UNAVAILABLE = "unavailable"


class FailureCode(str, Enum):
    """刷新失败分类。冷/旧/坏/超时/429/部分与全依赖失败必须分开。"""

    CACHE_COLD = "cache_cold"
    CACHE_STALE = "cache_stale"
    CACHE_CORRUPT = "cache_corrupt"
    TIMEOUT = "timeout"
    PROVIDER_RATE_LIMITED = "provider_rate_limited"
    PARTIAL_DEPENDENCY = "partial_dependency"
    ALL_DEPENDENCIES_FAILED = "all_dependencies_failed"
    LATE_RESPONSE = "late_response"
    PUBLICATION_MISMATCH = "publication_mismatch"
    WRITE_CONTENTION = "write_contention"
    INTERRUPTED = "interrupted"
    CANCELLED = "cancelled"
    INTERNAL_ERROR = "internal_error"


@dataclass(frozen=True, slots=True)
class DependencyStatus:
    """单个输入来源的可用性。``ok=False`` 时必须给明确 error_code。"""

    name: str
    ok: bool
    error_code: str | None = None

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("dependency name is required")
        if not self.ok and not self.error_code:
            raise ValueError(f"dependency {self.name!r} is not ok but has no error_code")

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "ok": self.ok, "error_code": self.error_code}


@dataclass(frozen=True, slots=True)
class RefreshScope:
    """一次刷新请求的身份：标的三元组 + 输入身份 + 输入时钟。

    - ``view_key``（instrument|horizon|product）是**发布头**的作用域：同一标的同一
      级别同一执行产品共用一条发布头，后续输入版本推进同一条头。
    - ``dedupe_key`` 额外包含 ``input_version``：输入身份不同就是不同任务；这样
      "旧输入还在算、新输入已经到达"不会把新请求错误地并入旧任务。
    - ``input_sequence`` 是输入时钟（例如最新已闭合 K 线的 epoch ms）。发布时用它
      拒绝**晚响应**：时钟落后于当前头的结果不得覆盖更新的头。
    """

    instrument_id: str
    horizon: str
    product: str
    input_version: str
    input_sequence: int = 0

    def __post_init__(self) -> None:
        for name in ("instrument_id", "horizon", "product", "input_version"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value:
                raise ValueError(f"scope.{name} must be a non-empty string")
            if "|" in value or "\x1f" in value:
                raise ValueError(f"scope.{name} must not contain '|' or unit separator")
        if isinstance(self.input_sequence, bool) or not isinstance(self.input_sequence, int):
            raise ValueError("scope.input_sequence must be an int")
        if self.input_sequence < 0:
            raise ValueError("scope.input_sequence must be >= 0")

    @property
    def view_key(self) -> str:
        return f"{self.instrument_id}|{self.horizon}|{self.product}"

    @property
    def dedupe_key(self) -> str:
        raw = f"{self.view_key}\x1f{self.input_version}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class ComputedWorkspace:
    """Result and the archive watermark actually read after source acquisition."""

    result: Any
    input_version: str
    input_sequence: int
    validate_inputs: Callable[[Any], Awaitable[None]] | None = None


@dataclass(frozen=True, slots=True)
class PublishOutcome:
    """一次发布的结果。``changed=False`` 表示"无新业务内容"，未产生新版本。"""

    pub_id: str
    snapshot_id: str
    seq: int
    changed: bool
    previous_seq: int | None


@dataclass(frozen=True, slots=True)
class PublishedRecord:
    """已发布头 + 完整版本内容（读取时已通过自检）。

    两组输入身份分别记录，因为"没有新业务内容"时只对齐头、不新建版本：

    - ``input_version`` / ``input_sequence``：**头**上的已核验最新输入（消费方
      重读时按这两个值确认自己拿到的是它期待的新输入版本）。
    - ``body_input_version`` / ``body_input_sequence``：**这份内容**第一次被算出
      来时的输入（审计/回放用；内容寻址 id 不变即业务内容未变）。
    """

    view_key: str
    pub_id: str
    seq: int
    snapshot_id: str
    input_version: str
    input_sequence: int
    body_input_version: str
    body_input_sequence: int
    published_at: str
    body: dict[str, Any]
    identity_rows: tuple[dict[str, Any], ...]
    contract_version: str


@dataclass(frozen=True, slots=True)
class WorkspaceRefreshReceipt:
    """刷新任务回执（持久化；``joined`` 只是本次返回的标记，不落库）。"""

    job_id: str
    dedupe_key: str
    view_key: str
    status: str
    phase: str
    progress: int
    input_version: str
    input_sequence: int
    snapshot_id: str | None = None
    error_code: str | None = None
    error: str | None = None
    dependencies: tuple[DependencyStatus, ...] = ()
    created_at: str | None = None
    started_at: str | None = None
    completed_at: str | None = None
    joined: bool = False

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_JOB_STATUSES

    @property
    def is_active(self) -> bool:
        return self.status in ACTIVE_JOB_STATUSES


@dataclass(frozen=True, slots=True)
class ServedWorkspaceView:
    """对外提供的视图：**市场态**与**系统态**分开。

    ``market`` 是已发布载荷原文（机会、方向、价位）；``system_state`` /
    ``error_code`` / ``dependencies`` 只描述**当前**可用性。失败时 ``market``
    保持 LKG 原文不变（包括其中的 ``published_view.system_availability``——那是
    快照自身的历史口径，不是当前系统态），``system_state`` 不得为 ready。
    """

    view_key: str
    market: Mapping[str, Any] | None
    snapshot_id: str | None
    published_at: str | None
    system_state: SystemState
    served_from: str
    error_code: str | None = None
    error: str | None = None
    dependencies: tuple[DependencyStatus, ...] = ()
    job_id: str | None = None
    job_status: str | None = None
    lkg_seq: int | None = None
    #: 发布头的已核验最新输入版本（R4：GET 对比当前 K 线判断是否落后）。
    input_version: str | None = None

    @property
    def is_success(self) -> bool:
        """只有"本次任务成功且正是它发布的内容"才算成功。"""
        return (
            self.job_status == JobStatus.SUCCESS.value
            and self.served_from == "live"
            and self.system_state is SystemState.READY
            and self.error_code is None
        )

    @property
    def has_market_view(self) -> bool:
        return self.market is not None

    def as_dict(self) -> dict[str, Any]:
        return {
            "view_key": self.view_key,
            "market": None if self.market is None else dict(self.market),
            "snapshot_id": self.snapshot_id,
            "published_at": self.published_at,
            "system_state": self.system_state.value,
            "served_from": self.served_from,
            "error_code": self.error_code,
            "error": self.error,
            "dependencies": [item.as_dict() for item in self.dependencies],
            "job_id": self.job_id,
            "job_status": self.job_status,
            "lkg_seq": self.lkg_seq,
        }


# ---------------------------------------------------------------------------
# 投影对齐：把评测压成可落库、可重算的内容寻址身份
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _IdentityProvenance:
    as_of: str
    profile_version: str
    rules_version: str
    bars_used: int


@dataclass(frozen=True, slots=True)
class _IdentityGeometry:
    values: Mapping[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return dict(self.values)


@dataclass(frozen=True, slots=True)
class _StateToken:
    """``str(evaluation.state)`` 的原文承载者（投影里用的是 ``str(state)``）。"""

    token: str

    def __str__(self) -> str:
        return self.token

    def __bool__(self) -> bool:
        return True


@dataclass(frozen=True, slots=True)
class _DirectionToken:
    value: str


@dataclass(frozen=True, slots=True)
class _IdentityEvaluation:
    provenance: _IdentityProvenance
    geometry: _IdentityGeometry | None
    state: Any
    direction: _DirectionToken
    triggered_at: str = ""
    trigger_review: Any = None
    review_anchor: Any = None


def _identity_rows_from_evaluations(
    evaluations: Sequence[Any],
) -> tuple[dict[str, Any], ...]:
    """把真实 ``SetupEvaluation`` 压成可落库、可重算的投影身份行。

    只保存 ``build_published_view`` 实际读取的字段，且**原样保存它 str() 出来的
    字符串**（``as_of`` / ``state``），因此重算时的 parts 序列逐字节相同。

    ``instrument_id`` / ``horizon`` 逐行取自该评测自己的 provenance，不取"第一条
    的"：跨身份混用会在这里被显式拒绝（G-D01「跨身份混用 0 次」），而不是被
    悄悄套上第一个标的的身份。
    """
    rows: list[dict[str, Any]] = []
    identities: set[tuple[str, str]] = set()
    for evaluation in evaluations:
        provenance = getattr(evaluation, "provenance", None)
        instrument_id = str(getattr(provenance, "instrument_id", ""))
        horizon = str(getattr(provenance, "primary_horizon", ""))
        if not instrument_id or not horizon:
            raise PublicationIntegrityError(
                "evaluation provenance must carry instrument_id and primary_horizon"
            )
        identities.add((instrument_id, horizon))
        geometry = getattr(evaluation, "geometry", None)
        direction = getattr(evaluation, "direction", None)
        rows.append(
            {
                "instrument_id": instrument_id,
                "horizon": horizon,
                "setup_key": str(getattr(getattr(evaluation, "setup", None), "value", "")),
                "direction": str(getattr(direction, "value", "")),
                # 必须与 ``build_published_view`` 内部用的 ``str(provenance.as_of)``
                # 逐字节一致（``str(datetime)`` 用空格分隔，``isoformat()`` 用 T）——
                # 否则重算 parts 会变，内容寻址 id 对不上。
                "as_of": str(provenance.as_of),
                "profile_version": str(provenance.profile_version),
                "rules_version": str(provenance.rules_version),
                "bars_used": int(provenance.bars_used),
                "geometry": None if geometry is None else geometry.as_dict(),
                "state": str(evaluation.state) if evaluation.state else "none",
                "projection_version": PROJECTION_VERSION,
                "triggered_at": str(getattr(evaluation, "triggered_at", None) or ""),
                "trigger_review": getattr(evaluation, "trigger_review", None),
                "review_anchor": getattr(evaluation, "review_anchor", None),
            }
        )
    if len(identities) > 1:
        raise PublicationIntegrityError(
            "mixed instrument/horizon identities in one publication: "
            + ", ".join(f"{instrument}@{horizon}" for instrument, horizon in sorted(identities))
        )
    return tuple(rows)


def _evaluations_from_identity_rows(
    rows: Sequence[Mapping[str, Any]],
) -> list[tuple[Any, str, str, str]]:
    """身份行 → ``build_published_view`` 可接受的评测替身。"""
    rebuilt: list[tuple[Any, str, str, str]] = []
    for row in rows:
        state_token = str(row["state"])
        geometry_values = row.get("geometry")
        rebuilt.append(
            (
                _IdentityEvaluation(
                    provenance=_IdentityProvenance(
                        as_of=str(row["as_of"]),
                        profile_version=str(row["profile_version"]),
                        rules_version=str(row["rules_version"]),
                        bars_used=int(row["bars_used"]),
                    ),
                    geometry=(
                        None
                        if geometry_values is None
                        else _IdentityGeometry(values=dict(geometry_values))
                    ),
                    state=None if state_token == "none" else _StateToken(state_token),
                    direction=_DirectionToken(str(row["direction"])),
                    triggered_at=str(row.get("triggered_at") or ""),
                    trigger_review=row.get("trigger_review"),
                    review_anchor=row.get("review_anchor"),
                ),
                str(row["instrument_id"]),
                str(row["horizon"]),
                str(row["setup_key"]),
            )
        )
    return rebuilt


def recompute_snapshot_id(identity_rows: Sequence[Mapping[str, Any]], *, as_of: Any) -> str:
    """用**投影层同一个函数**重算内容寻址 id（不存在第二套哈希口径）。"""
    if not identity_rows:
        raise PublicationIntegrityError("identity rows are required to address a publication")
    try:
        versions = {
            row.get("projection_version", "trading-workspace-projection-v1")
            for row in identity_rows
        }
        if len(versions) != 1:
            raise PublicationIntegrityError("mixed projection identity versions")
        view = build_published_view(
            evaluations=_evaluations_from_identity_rows(identity_rows),
            as_of=as_of,
            projection_version=versions.pop(),
        )
    except Exception as exc:  # noqa: BLE001 — 任何重算失败都意味着这份内容不可核验
        raise PublicationIntegrityError(f"snapshot id recomputation failed: {exc}") from exc
    return view.snapshot_id


def _canonical_json(payload: Any) -> str:
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _iso(value: Any) -> str:
    """UTC ISO 8601 字符串；无时区的 datetime 直接拒绝（不得当 UTC 猜）。"""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise PublicationIntegrityError("datetime must be timezone-aware (UTC)")
        return value.isoformat()
    return str(value)


def _parse_iso(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise PublicationIntegrityError(f"timestamp {value!r} is not timezone-aware")
    return parsed


@dataclass(frozen=True, slots=True)
class PublicationDraft:
    """待发布的一版：内容寻址 id + 对外载荷 + 可重算身份。"""

    snapshot_id: str
    as_of: str
    input_version: str
    input_sequence: int
    body: Mapping[str, Any]
    identity_rows: tuple[dict[str, Any], ...]
    contract_version: str = CONTRACT_VERSION


def build_publication_draft(
    result: Any,
    *,
    input_version: str,
    input_sequence: int = 0,
) -> PublicationDraft:
    """从 ``service.WorkspaceResult`` 构建发布草稿并**当场校验**投影一致性。

    ``result.snapshot_id`` 必须等于重新调用 ``build_published_view`` 得到的 id；
    不相等说明服务层与投影层已经漂移，这里必须硬失败而不是发布一个自称的 id。
    """
    evaluations = tuple(getattr(result, "evaluations", ()))
    if not evaluations:
        raise PublicationIntegrityError("workspace result has no evaluations to publish")
    identity_rows = _identity_rows_from_evaluations(evaluations)
    recomputed = recompute_snapshot_id(identity_rows, as_of=result.as_of)
    declared = str(getattr(result, "snapshot_id", ""))
    if recomputed != declared:
        raise PublicationIntegrityError(
            f"service snapshot_id {declared!r} != projection recomputation {recomputed!r}"
        )
    body = dict(result.as_dict())
    published_view = body.get("published_view") or {}
    if body.get("snapshot_id") != declared:
        raise PublicationIntegrityError("body.snapshot_id does not match the result snapshot")
    if published_view.get("snapshot_id") != declared:
        raise PublicationIntegrityError("published_view.snapshot_id does not match the result")
    if published_view.get("contract_version") != CONTRACT_VERSION:
        raise PublicationIntegrityError(
            f"published_view contract_version {published_view.get('contract_version')!r} "
            f"!= {CONTRACT_VERSION!r}"
        )
    return PublicationDraft(
        # 与 ``WorkspaceResult.as_dict()`` 的序列化口径一致（ISO 8601），否则
        # "draft.as_of != body.as_of" 会在发布前自检里误报。
        as_of=_iso(result.as_of),
        snapshot_id=declared,
        input_version=input_version,
        input_sequence=input_sequence,
        body=body,
        identity_rows=identity_rows,
    )


def _assert_draft_matches_scope(draft: PublicationDraft, view_key: str) -> None:
    """发布前守住"头的作用域 = 内容身份"。

    发布头按 ``instrument|horizon|product`` 分 scope；若把另一个标的/级别的载荷
    写进这个 scope 的头，扫描与详情就会串标的（G-D01/G-U02）。这里在写库前
    拒绝，而不是靠事后审计发现。
    """
    parts = view_key.split("|")
    if len(parts) != 3 or not all(parts):
        raise PublicationIntegrityError(f"invalid view_key {view_key!r}")
    instrument_id, horizon, _product = parts
    for position, row in enumerate(draft.identity_rows):
        if str(row.get("instrument_id")) != instrument_id:
            raise PublicationIntegrityError(
                f"identity row {position} instrument {row.get('instrument_id')!r} "
                f"does not match publish scope {instrument_id!r}"
            )
        if str(row.get("horizon")) != horizon:
            raise PublicationIntegrityError(
                f"identity row {position} horizon {row.get('horizon')!r} "
                f"does not match publish scope {horizon!r}"
            )
    body_as_of = str((draft.body or {}).get("as_of", ""))
    if body_as_of != draft.as_of:
        raise PublicationIntegrityError(f"draft as_of {draft.as_of!r} != body as_of {body_as_of!r}")


# ---------------------------------------------------------------------------
# 写门守卫
# ---------------------------------------------------------------------------


def _assert_no_ambient_writer(database: Any) -> None:
    """拒绝在**当前任务**已持写门时执行抓源/计算。

    ``writer_session`` 对同任务可重入，调用方若把网络取数包进写事务，整个抓源
    过程会占着 SQLite 单写者（AGENTS §九.4 / T1 回归）。此处响亮失败。
    """
    depth = getattr(database, "_writer_depth", 0)
    owner = getattr(database, "_writer_owner", None)
    if depth and owner is asyncio.current_task():
        raise PublicationError(
            "trading workspace compute must not run inside a held writer session"
        )


def _assert_writer_gate_released(database: Any) -> None:
    depth = getattr(database, "_writer_depth", 0)
    ambient = getattr(database, "_ambient_writer_session", None)
    owner = getattr(database, "_writer_owner", None)
    if depth or ambient is not None or owner is not None:
        raise WriterGateLeaked(
            "writer gate still held after a failed transaction: "
            f"depth={depth} ambient={ambient is not None} owner={'set' if owner else None}"
        )


# ---------------------------------------------------------------------------
# 发布存储（G-S02 写事务边界 + G-S04 原子发布头）
# ---------------------------------------------------------------------------


_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS tw_publication (
        pub_id TEXT PRIMARY KEY,
        view_key TEXT NOT NULL,
        snapshot_id TEXT NOT NULL,
        input_version TEXT NOT NULL,
        input_sequence INTEGER NOT NULL,
        contract_version TEXT NOT NULL,
        body_json TEXT NOT NULL,
        body_sha256 TEXT NOT NULL,
        identity_json TEXT NOT NULL,
        identity_sha256 TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE (view_key, pub_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS tw_publish_head (
        view_key TEXT PRIMARY KEY,
        pub_id TEXT NOT NULL,
        seq INTEGER NOT NULL,
        input_version TEXT NOT NULL,
        input_sequence INTEGER NOT NULL,
        published_at TEXT NOT NULL,
        FOREIGN KEY (view_key, pub_id)
            REFERENCES tw_publication (view_key, pub_id)
            DEFERRABLE INITIALLY DEFERRED
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS tw_refresh_job (
        job_id TEXT PRIMARY KEY,
        dedupe_key TEXT NOT NULL,
        view_key TEXT NOT NULL,
        status TEXT NOT NULL,
        phase TEXT NOT NULL,
        progress INTEGER NOT NULL,
        input_version TEXT NOT NULL,
        input_sequence INTEGER NOT NULL,
        snapshot_id TEXT,
        error_code TEXT,
        error TEXT,
        dependencies_json TEXT NOT NULL DEFAULT '[]',
        created_at TEXT NOT NULL,
        started_at TEXT,
        completed_at TEXT,
        updated_at TEXT NOT NULL
    )
    """,
    # 同一 dedupe key 最多一个活动任务（跨进程兜底；进程内另有 asyncio.Lock）。
    """
    CREATE UNIQUE INDEX IF NOT EXISTS uq_tw_refresh_job_active
        ON tw_refresh_job (dedupe_key)
        WHERE status IN ('queued', 'running')
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_tw_refresh_job_dedupe
        ON tw_refresh_job (dedupe_key, status)
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_tw_publication_scope
        ON tw_publication (view_key, created_at)
    """,
    # J1（C67）：判断留存。发布成功时同事务写入每条机会的冻结条件；
    # 幂等：同一快照同一机会只记一条（修订追加新快照行，不覆盖）。
    #
    # 注意：本 CREATE 语句保持**加列前**的列集合；目标/到期/规则版本/费用/
    # 数量未知原因/证据/新鲜度/修订链等列由 ``_JUDGMENT_ADDED_COLUMNS`` 在
    # ``ensure_schema`` 里用 PRAGMA 守卫的 ``ALTER TABLE ... ADD COLUMN`` 追加
    # （与 ``tw_plan`` 同一升级路径：老库与全新库只有一份列清单）。
    """
    CREATE TABLE IF NOT EXISTS tw_judgment (
        judgment_id TEXT PRIMARY KEY,
        snapshot_id TEXT NOT NULL,
        view_key TEXT NOT NULL,
        instrument_id TEXT NOT NULL,
        horizon TEXT NOT NULL,
        opportunity_id TEXT NOT NULL,
        episode_id TEXT,
        direction TEXT,
        setup TEXT,
        state TEXT,
        trigger_json TEXT NOT NULL DEFAULT '{}',
        invalidation_json TEXT NOT NULL DEFAULT '{}',
        as_of TEXT NOT NULL,
        published_at TEXT NOT NULL,
        UNIQUE (snapshot_id, opportunity_id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_tw_judgment_instrument
        ON tw_judgment (instrument_id, horizon)
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_tw_judgment_chain
        ON tw_judgment (instrument_id, horizon, opportunity_id, published_at)
    """,
    # J1（C67）后台追踪：**追加式**（append-only）结果事实。每条事实锚定到
    # 触发它的那根已闭合 K 线（``bar_open_ms``），``UNIQUE (judgment_id,
    # bar_open_ms)`` 保证「同一判断 + 同一根 K 线最多一条结果事实」——重复
    # 轮询、重启重算、游标回退都不可能双记。冲突区间（一根 K 线同时跨越止损
    # 与目标）记 ``path_ambiguous``，绝不挑有利路径。
    """
    CREATE TABLE IF NOT EXISTS tw_judgment_event (
        event_id TEXT PRIMARY KEY,
        judgment_id TEXT NOT NULL,
        opportunity_id TEXT NOT NULL,
        instrument_id TEXT NOT NULL,
        horizon TEXT NOT NULL,
        kind TEXT NOT NULL,
        bar_open_at TEXT,
        bar_open_ms INTEGER,
        bar_close_at TEXT,
        bar_high_text TEXT,
        bar_low_text TEXT,
        bar_close_text TEXT,
        price_source TEXT,
        detail_json TEXT NOT NULL DEFAULT '{}',
        rule_version TEXT,
        observed_at TEXT NOT NULL,
        UNIQUE (judgment_id, bar_open_ms)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_tw_judgment_event_judgment
        ON tw_judgment_event (judgment_id, bar_open_ms)
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_tw_judgment_event_opportunity
        ON tw_judgment_event (opportunity_id, instrument_id, horizon)
    """,
    # J1（C67）追踪游标：判断行本身**只插不改**；可变的只有这张游标表。
    # ``status='running'`` + ``resume_status`` + ``lease_until`` 是崩溃恢复的
    # 持久标记：进程被杀后启动时 ``recover_interrupted`` 把 running 退回
    # resume_status；租约过期的 running 也视为可重做（重做是幂等的）。
    """
    CREATE TABLE IF NOT EXISTS tw_judgment_tracking (
        judgment_id TEXT PRIMARY KEY,
        opportunity_id TEXT NOT NULL,
        instrument_id TEXT NOT NULL,
        horizon TEXT NOT NULL,
        status TEXT NOT NULL,
        phase TEXT NOT NULL DEFAULT 'watching',
        resume_status TEXT,
        terminal_kind TEXT,
        terminal_at TEXT,
        outcome_kind TEXT,
        cursor_bar_open_ms INTEGER,
        cursor_bar_open_at TEXT,
        bars_processed INTEGER NOT NULL DEFAULT 0,
        bar_interval TEXT,
        price_source TEXT,
        expiry_bars INTEGER,
        expiry_rule TEXT,
        expires_at TEXT,
        lease_until TEXT,
        last_checked_at TEXT,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_tw_judgment_tracking_status
        ON tw_judgment_tracking (status, horizon)
    """,
    # U2（PD1 计划闭环）：研究计划（非实账）。幂等键唯一，同 key 同 payload
    # 重放原回执（CE4）；同 key 不同 payload 冲突拒绝（CE5）；预留/释放只改
    # 状态机 + 追加预算事实，不改写历史行。
    #
    # 注意：本 CREATE 语句保持**升级前**的列集合；新增列（market / episode_id /
    # 冻结几何 / costs / 请求摘要）由 ``_PLAN_ADDED_COLUMNS`` 在 ``ensure_schema``
    # 里用 PRAGMA 守卫的 ``ALTER TABLE ... ADD COLUMN`` 追加。这样"老库升级"与
    # "全新库初始化"走同一条加列路径，不存在两份列清单互相漂移。
    """
    CREATE TABLE IF NOT EXISTS tw_plan (
        plan_id TEXT PRIMARY KEY,
        idempotency_key TEXT NOT NULL UNIQUE,
        opportunity_id TEXT NOT NULL,
        snapshot_id TEXT NOT NULL,
        instrument_id TEXT NOT NULL,
        horizon TEXT NOT NULL,
        direction TEXT,
        amount_text TEXT NOT NULL DEFAULT '0',
        expected_budget_version TEXT,
        budget_version TEXT,
        status TEXT NOT NULL DEFAULT 'draft',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_tw_plan_opportunity
        ON tw_plan (opportunity_id, snapshot_id)
    """,
    # U2 预算声明：一个 (horizon, market) 作用域只声明一次研究预算总额。
    # 计划只能占用已声明的预算；未声明时预留明确失败（不猜一个默认总额）。
    """
    CREATE TABLE IF NOT EXISTS tw_plan_budget (
        scope_key TEXT PRIMARY KEY,
        horizon TEXT NOT NULL,
        market TEXT NOT NULL,
        total_text TEXT NOT NULL,
        budget_version TEXT NOT NULL,
        declared_at TEXT NOT NULL
    )
    """,
    # U2 预算事实流：**追加式**（append-only）。每个计划每种事实最多一条
    # （reserve 一次、release 一次），double-reserve / double-release 在
    # 数据库层就不可表达。预算占用 = 事实流重放求和，绝不用 SQL SUM() 求 TEXT。
    """
    CREATE TABLE IF NOT EXISTS tw_plan_ledger (
        entry_id TEXT PRIMARY KEY,
        plan_id TEXT NOT NULL,
        scope_key TEXT NOT NULL,
        kind TEXT NOT NULL,
        horizon TEXT NOT NULL,
        market TEXT NOT NULL,
        episode_id TEXT NOT NULL DEFAULT '',
        risk_amount_text TEXT NOT NULL,
        margin_amount_text TEXT NOT NULL,
        budget_revision INTEGER NOT NULL,
        occurred_at TEXT NOT NULL,
        UNIQUE (plan_id, kind)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_tw_plan_ledger_scope
        ON tw_plan_ledger (scope_key, occurred_at)
    """,
)

_COLUMNS = (
    "job_id, dedupe_key, view_key, status, phase, progress, input_version, "
    "input_sequence, snapshot_id, error_code, error, dependencies_json, created_at, "
    "started_at, completed_at"
)

# ---------------------------------------------------------------------------
# U2 计划闭环：tw_plan 的**纯增量**列（PRAGMA 守卫的 ALTER TABLE ADD COLUMN）
# ---------------------------------------------------------------------------
#
# 老库（v1 时建的表）缺这些列，而 ``CREATE TABLE IF NOT EXISTS`` 不会补列。
# 因此升级路径必须是「PRAGMA table_info 读现有列 → 只 ADD 缺的列」。加列只追加、
# 不改类型、不加 NOT NULL（SQLite 对已有行无法在 ADD COLUMN 上带非空默认值），
# 也不回填历史行：老行的 NULL 语义是「升级前保存的计划，未冻结几何」。
#
# 金额/价格一律 TEXT（Decimal 字符串）。SQLite 的 NUMERIC 亲和会把这些值转成
# REAL（float），违反 AGENTS「禁止 float 存储金额/数量/价格」。TEXT 保精度。
_PLAN_ADDED_COLUMNS: tuple[tuple[str, str], ...] = (
    # 计划所属市场（crypto / traditional）；老行为 NULL 时按 crypto 解释。
    ("market", "TEXT NOT NULL DEFAULT 'crypto'"),
    # 计划归属的 episode（预算竞争/重试口径需要，与 BudgetBook.reserve 对齐）。
    ("episode_id", "TEXT NOT NULL DEFAULT ''"),
    # 冻结条件（研究计划必须能原样读回，否则不可审计）。
    ("entry_zone_low_text", "TEXT"),
    ("entry_zone_high_text", "TEXT"),
    ("protective_stop_text", "TEXT"),
    ("targets_json", "TEXT"),
    # 费用口径（CostModel 的精确十进制字段）+ 其余请求字段的规范化摘要。
    ("costs_json", "TEXT"),
    # 请求摘要：CE5 判定「同 key 同 payload」的唯一依据（不是逐字段手比）。
    ("payload_sha256", "TEXT"),
    # 几何来源（2026-11-22 审计修正）：逐字段记录提交的入场区/止损/目标是否与
    # 该快照冻结的判断一致。``geometry_frozen`` 只说明"值已落库、可原样读回"，
    # 不说明"值来自发布体"；两者混为一谈会让客户端自填的目标看起来像发布事实。
    # 老行为 NULL = 升级前的计划，来源未知，读取方必须按 unknown 处理。
    ("geometry_basis_json", "TEXT"),
)


# ---------------------------------------------------------------------------
# J1 判断留存（C67）：tw_judgment 的**纯增量**列（PRAGMA 守卫的 ALTER TABLE）
# ---------------------------------------------------------------------------
#
# 升级前的 ``tw_judgment`` 只冻结了 trigger/invalidation 两个 JSON。C67 要求
# 「记录 what the system already knows」：目标、到期、规则版本、费用假设、
# 支持/反对证据、数据新鲜度、数量/风险的未知原因，以及跨快照的修订链。
#
# 与 ``_PLAN_ADDED_COLUMNS`` 同一升级路径：老行保持 NULL，语义是「升级前留存，
# 未冻结这些字段」——读取方必须把它当 unknown，不能补 0 或猜价位。所有金额/
# 价位列一律 TEXT（Decimal 字符串），避免 SQLite NUMERIC 亲和把值降级成 float。
_JUDGMENT_ADDED_COLUMNS: tuple[tuple[str, str], ...] = (
    # 目标序列（list[decimal-string]，由近到远；空列表 = 冻结时确知「没有目标」）。
    ("targets_json", "TEXT"),
    # 到期时刻（ISO UTC）；None = 冻结时没有时间期限（按 bars 计的口径另存）。
    ("expires_at", "TEXT"),
    # 到期口径：按所属级别 K 线的根数（lifecycle timeline）+ 参数版本。
    ("expiry_bars", "INTEGER"),
    ("expiry_rule", "TEXT"),
    # 规则/口径版本：setups / lifecycle timeline / projection / service。
    ("rules_version", "TEXT"),
    ("timeline_version", "TEXT"),
    ("projection_version", "TEXT"),
    # 费用与风险假设（CostModel 精确十进制字段 + 已知/未知原因）。
    ("cost_assumptions_json", "TEXT"),
    # 数据新鲜度（as_of / 最新已闭合 K 线 / bars_used / 缺口）。
    ("data_freshness_json", "TEXT"),
    # 支持 / 反对证据（条件逐条 + 结构锚点 + blocked reasons）。
    ("supporting_json", "TEXT"),
    ("opposing_json", "TEXT"),
    # 数量/杠杆/风险预算的冻结结果：有值就是当时的数，无值必须有原因。
    ("sizing_json", "TEXT"),
    # 修订链：真正的新增/修改判断指向上一条同机会判断；重复发布为 NULL。
    ("prior_judgment_id", "TEXT"),
    ("revision_kind", "TEXT"),
    # 判断内容的规范化摘要：判定「同机会同内容」与「实质修订」的唯一依据。
    ("content_sha256", "TEXT"),
)


# ---------------------------------------------------------------------------
# J1 冻结判断载荷（C67）：发布体里系统已知的一切 → 可审计的留存字段
# ---------------------------------------------------------------------------
#
# 设计原则（合同 C67，实现口径在这里一次写清，避免散落到各调用点）：
#
# - **零手填**：能从发布体/评测派生的一律自动冻结。派生不出来的写进
#   ``unknown_reasons``，带上稳定原因码，而不是留空让用户去猜。
# - **未知不阻塞**：缺数量/缺费用规则时，判断照常留存、照常追踪；只是不输出
#   任何金额 PnL（``sizing.complete=False``）。金额一旦缺失就不出现在响应里。
# - **不加解释的补全**：目标缺失就写空列表（不是"暂定目标"），到期缺失就写
#   ``expiry_bars``（按级别 K 线计数）+ ``expiry_rule``，不发明自然日。
# - 所有价位是 Decimal 的字符串形式（``str(Decimal)``），JSON 里不出现 float。

#: 冻结载荷的版本锚点：改变「哪些字段被冻结 / 如何派生」必须升版本号。
JUDGMENT_FREEZE_VERSION = "tw-judgment-freeze-v1"

#: 判断载荷里「系统已知但当前发布体没带」的字段的稳定原因码。
JUDGMENT_UNKNOWN_REASONS: dict[str, str] = {
    "targets_unknown": "发布体没有目标价位（几何确知无目标或未提供）。",
    "expiry_unknown": "该级别没有登记期限参数，且发布体未给 expires_at。",
    "sizing_unknown": "缺风险预算/杠杆/数量口径，不能冻结数量与金额。",
    "costs_unknown": "缺可核验的费用模型（费率/最低费用/滑点）。",
    "slippage_unknown": "缺滑点假设，不能输出净收益。",
}

#: ``Direction`` 的字符串口径（发布体里的 direction 已经是字符串）。
_JUDGMENT_LONG = "long"
_JUDGMENT_SHORT = "short"


def _judgment_decimal_text(value: Any) -> str | None:
    """任意价位 → 规范 Decimal 字符串；缺失/非法返回 None（不冒充 0）。

    ``float`` 一律拒绝：发布体是从 Pydantic/Decimal 序列化来的字符串，出现
    float 说明上游已经降级，静默接受会把精度问题带进审计记录。
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float):
        raise PublicationIntegrityError("judgment price must not be a float")
    try:
        parsed = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, AttributeError):
        return None
    if not parsed.is_finite():
        return None
    return str(parsed)


def _judgment_targets(item: Mapping[str, Any], trigger: Mapping[str, Any]) -> list[str]:
    """目标序列：优先 ``targets`` 列表，其次 ``trigger.target`` 单值。

    空列表的语义是「冻结时确知没有可核验目标」——这与「字段缺失」不同，所以
    调用方据此决定是否写 ``targets_unknown`` 原因。
    """
    raw = item.get("targets")
    values: list[Any] = []
    if isinstance(raw, (list, tuple)):
        values = list(raw)
    elif raw is not None:
        values = [raw]
    else:
        single = trigger.get("target")
        if single is not None:
            values = [single]
    out: list[str] = []
    for value in values:
        text = _judgment_decimal_text(value)
        if text is not None and text not in out:
            out.append(text)
    return out


def _judgment_conditions(item: Mapping[str, Any]) -> tuple[list[dict], list[dict], list[str]]:
    """把 blocked_reasons 拆成「支持 / 反对 / 未知」三类可读证据。

    发布体只带 ``blocked_reasons``（``PLAN_INCOMPLETE:*`` / ``INPUT_GAP:*`` /
    ``CONDITION_NOT_MET:*``）。它们不是市场方向，也不是同一种东西：缺输入是
    **未知**，条件不满足才是**反对证据**。这里按前缀分流，不把未知说成反对。
    """
    supporting: list[dict[str, Any]] = []
    opposing: list[dict[str, Any]] = []
    unknown: list[str] = []
    raw = item.get("blocked_reasons")
    if not isinstance(raw, (list, tuple)):
        return supporting, opposing, unknown
    for reason in raw:
        text = str(reason)
        head, _, tail = text.partition(":")
        entry = {"code": head, "detail": tail}
        if head in {"CONDITION_NOT_MET"} and tail:
            opposing.append(entry)
        elif head in {"PLAN_INCOMPLETE", "INPUT_GAP"} and tail:
            unknown.append(tail)
        else:
            # 无前缀（或未知前缀）不猜语义：既不算支持也不算反对。
            unknown.append(text)
    return supporting, opposing, unknown


def _judgment_freshness(body: Mapping[str, Any], as_of: str, snapshot_id: str) -> dict[str, Any]:
    """数据新鲜度：判断所基于的输入能否核验（不是"数据多新"的主观评价）。

    只记录发布体里确实存在的字段；缺的一律 None，不填"现在"。
    """
    gaps = body.get("gaps")
    return {
        "as_of": as_of,
        "snapshot_id": snapshot_id,
        "availability": str(body.get("availability") or "") or None,
        "structure_source": str(body.get("structure_source") or "") or None,
        "gaps": [str(gap) for gap in gaps] if isinstance(gaps, (list, tuple)) else [],
        "freeze_version": JUDGMENT_FREEZE_VERSION,
    }


def _judgment_expiry(
    item: Mapping[str, Any], horizon: str
) -> tuple[str | None, int | None, str | None, str | None]:
    """到期口径：返回 ``(expires_at, expiry_bars, expiry_rule, unknown_reason)``。

    优先级：发布体的显式 ``expires_at`` → lifecycle 该级别的 ``observe_bars``
    根 K 线（A13 候选参数）。两者都没有就写 unknown，**不发明**一个自然日期。
    """
    raw_expires = item.get("expires_at")
    if raw_expires not in (None, ""):
        return str(raw_expires), None, "explicit_expires_at", None
    try:
        from app.services.trading_workspace.lifecycle import timeline_parameters_for

        timeline = timeline_parameters_for(horizon)
    except Exception:  # noqa: BLE001 —— 未知级别就是"没有期限参数"，不是崩溃
        return None, None, None, "expiry_unknown"
    return (
        None,
        int(timeline.observe_bars),
        f"{timeline.timeline_version}:observe_bars",
        None,
    )


def freeze_judgment_payload(
    item: Mapping[str, Any],
    *,
    instrument_id: str,
    horizon: str,
    as_of: str,
    snapshot_id: str,
    body: Mapping[str, Any],
    versions: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """把一条发布体机会压成**可审计的冻结判断**（C67）。

    返回值直接对应 ``tw_judgment`` 的新增列，全部是可写入 SQL 的标量：

    ``trigger_json`` / ``invalidation_json`` / ``targets_json`` /
    ``expires_at`` / ``expiry_bars`` / ``expiry_rule`` / ``rules_version`` /
    ``timeline_version`` / ``projection_version`` / ``cost_assumptions_json`` /
    ``data_freshness_json`` / ``supporting_json`` / ``opposing_json`` /
    ``sizing_json`` / ``content_sha256``。

    ``content_sha256`` 覆盖**全部条件字段**（不含快照/发布时间），因此
    "同机会、条件没变"与"实质修订"可以区分：前者 ``revision_kind='republished'``，
    后者 ``'substantive'`` 并链接前版。
    """
    trigger_raw = item.get("trigger") or {}
    invalidation_raw = item.get("invalidation") or {}
    if not isinstance(trigger_raw, Mapping):
        trigger_raw = {}
    if not isinstance(invalidation_raw, Mapping):
        invalidation_raw = {}
    trigger = {str(key): _judgment_decimal_text(value) for key, value in trigger_raw.items()}
    invalidation = {
        str(key): _judgment_decimal_text(value) for key, value in invalidation_raw.items()
    }
    targets = _judgment_targets(item, trigger_raw)
    expires_at, expiry_bars, expiry_rule, expiry_unknown = _judgment_expiry(item, horizon)
    supporting, opposing, unknown_inputs = _judgment_conditions(item)
    freshness = _judgment_freshness(body, as_of, snapshot_id)
    # ``sizing`` 目前不由发布体给出（数量/杠杆/风险预算属用户与研究计划域）。
    # 缺它不是"发布失败"：判断照常冻结与追踪，但**不得**输出任何金额 PnL。
    sizing = {
        "quantity": None,
        "leverage": None,
        "risk_budget": None,
        "margin": None,
        "complete": False,
        "blocked_reasons": ["sizing_unknown"],
        "policy_version": None,
    }
    costs = {
        # 规则侧的占位费率是"研究参数"而非可核验产品费率：如实标注来源与
        # 已知缺口，不把占位值包装成校准后的成本。
        "fee_rate_per_side": None,
        "min_fee_per_order": None,
        "entry_slippage_rate": None,
        "exit_slippage_rate": None,
        "complete": False,
        "source": "unknown",
        "blocked_reasons": ["costs_unknown", "slippage_unknown"],
    }
    unknown_reasons: list[str] = []
    if not targets:
        unknown_reasons.append("targets_unknown")
    if expiry_unknown:
        unknown_reasons.append(expiry_unknown)
    unknown_reasons.append("sizing_unknown")
    unknown_reasons.append("costs_unknown")
    for reason in unknown_inputs:
        if reason.startswith("no_verifiable_"):
            unknown_reasons.append(reason)
    # 去重但保序：原因列表要让前端直接渲染，不需要再排序。
    deduped_reasons: list[str] = []
    for reason in unknown_reasons:
        if reason not in deduped_reasons:
            deduped_reasons.append(reason)
    freshness["unknown_reasons"] = deduped_reasons
    verify = item.get("verification") or {}
    supporting_payload = {
        "conditions_met": list(verify.get("conditions_met") or [])
        if isinstance(verify, Mapping)
        else [],
        "blocked_reasons": [entry["detail"] for entry in supporting],
        "anchor": item.get("anchor"),
    }
    opposing_payload = {
        "conditions_not_met": [entry["detail"] for entry in opposing],
        "path_uncertain": bool(item.get("path_uncertain")),
    }
    versions = versions or {}
    rule_version = str(versions.get("setups") or "")
    timeline_version = ""
    try:
        from app.services.trading_workspace.lifecycle import LIFECYCLE_VERSION

        timeline_version = LIFECYCLE_VERSION
    except Exception:  # noqa: BLE001 —— 版本字段缺失时保持空串，不猜
        timeline_version = ""
    projection_version = str(versions.get("projection") or "")
    if not projection_version:
        from app.services.trading_workspace.projection import PROJECTION_VERSION

        projection_version = PROJECTION_VERSION
    content = {
        "instrument_id": instrument_id,
        "horizon": horizon,
        "opportunity_id": str(item.get("opportunity_id") or ""),
        "episode_id": str(item.get("episode_id") or "") or None,
        "direction": str(item.get("direction") or "") or None,
        "setup": str(item.get("setup") or "") or None,
        "state": str(item.get("state") or "") or None,
        "trigger": trigger,
        "invalidation": invalidation,
        "targets": targets,
        "expires_at": expires_at,
        "expiry_bars": expiry_bars,
        "expiry_rule": expiry_rule,
        # 注意：**不含 as_of / snapshot_id / published_at**。内容摘要的职责是
        # 判定"判断条件是否真的变了"；每次扫描 as_of 都会前进，把它算进去会让
        # 每一版都成了"实质修订"，修订链就失去了区分力。
    }
    if item.get("anchor") is not None:
        content["anchor"] = item["anchor"]
    content_sha = hashlib.sha256(_canonical_json(content).encode("utf-8")).hexdigest()
    return {
        "trigger_json": _canonical_json(trigger),
        "invalidation_json": _canonical_json(invalidation),
        "targets_json": _canonical_json(targets),
        "expires_at": expires_at,
        "expiry_bars": expiry_bars,
        "expiry_rule": expiry_rule,
        "rules_version": rule_version or None,
        "timeline_version": timeline_version or None,
        "projection_version": projection_version or None,
        "cost_assumptions_json": _canonical_json(costs),
        "data_freshness_json": _canonical_json(freshness),
        "supporting_json": _canonical_json(supporting_payload),
        "opposing_json": _canonical_json(opposing_payload),
        "sizing_json": _canonical_json(sizing),
        "content_sha256": content_sha,
    }


async def _ensure_tracking_row(
    session: Any,
    *,
    judgment_id: str,
    instrument_id: str,
    horizon: str,
    opportunity_id: str,
    frozen: Mapping[str, Any],
    published_state: str | None = None,
) -> None:
    """为刚留存的判断建（或补）追踪游标行——与判断行**同一个发布事务**。

    ``INSERT OR IGNORE``：同一 judgment_id 重复进入（快照重试）不重建游标，也
    不把已推进的 ``cursor_bar_open_ms`` 回退到空。老库升级时已存在的 judgment
    行由 :meth:`JudgmentTracker.ensure_tracking_rows` 补齐（幂等）。

    发布时已经是终态（``invalidated``）的判断**不进入追踪**：它没有"后续演变"
    可追，把游标标成 terminal 比让它每轮被扫一遍更诚实（也避免出现一条永远
    无法推进的 pending）。
    """
    from app.services.trading_workspace.lifecycle import HORIZON_BAR_INTERVAL

    now = _utc_now_iso()
    state = str(published_state or "").strip().lower()
    is_terminal = state in {"expired", "invalidated", "closed"}
    await session.execute(
        text(
            "INSERT OR IGNORE INTO tw_judgment_tracking ("
            "judgment_id, opportunity_id, instrument_id, horizon, status, phase, "
            "bars_processed, bar_interval, expiry_bars, expiry_rule, expires_at, "
            "terminal_kind, terminal_at, outcome_kind, updated_at) VALUES ("
            ":judgment_id, :opportunity_id, :instrument_id, :horizon, :status, :phase, "
            "0, :bar_interval, :expiry_bars, :expiry_rule, :expires_at, "
            ":terminal_kind, :terminal_at, :terminal_kind, :now)"
        ),
        {
            "judgment_id": judgment_id,
            "opportunity_id": opportunity_id,
            "instrument_id": instrument_id,
            "horizon": horizon,
            "status": "terminal" if is_terminal else "pending",
            "phase": "terminal" if is_terminal else "watching",
            "bar_interval": HORIZON_BAR_INTERVAL.get(horizon),
            "expiry_bars": frozen.get("expiry_bars"),
            "expiry_rule": frozen.get("expiry_rule"),
            "expires_at": frozen.get("expires_at"),
            "terminal_kind": f"published_{state}" if is_terminal else None,
            "terminal_at": now if is_terminal else None,
            "now": now,
        },
    )


class PublicationStore:
    """作品版本存储：原子发布头、可核验读取、受控写事务。"""

    def __init__(
        self,
        *,
        database: Any | None = None,
        retry_attempts: int = WRITE_RETRY_ATTEMPTS,
        retry_delay_seconds: float = WRITE_RETRY_BASE_DELAY_SECONDS,
        fault_injector: Callable[[str], None] | None = None,
    ) -> None:
        self._database = database
        self._retry_attempts = max(0, int(retry_attempts))
        self._retry_delay_seconds = max(0.0, float(retry_delay_seconds))
        # 仅测试使用的故障注入点：write / flush / head / commit。
        self._fault_injector = fault_injector
        self._schema_ready = False
        self._schema_lock = asyncio.Lock()
        self.stats: dict[str, int] = {
            "write_attempts": 0,
            "lock_errors": 0,
            "retried": 0,
            "unrecovered": 0,
            "gate_leaks": 0,
            "published_versions": 0,
            "unchanged_publishes": 0,
            "head_advanced": 0,
        }

    # -- 基础设施 ---------------------------------------------------------

    @property
    def database(self) -> Any:
        if self._database is None:
            from app.core.db import db_manager

            self._database = db_manager
        return self._database

    def _inject(self, point: str) -> None:
        if self._fault_injector is not None:
            self._fault_injector(point)

    async def ensure_schema(self) -> None:
        """建表（只新增，幂等）。DDL 也走 writer 边界。

        两步，都在**同一个** writer 事务里：

        1. ``_SCHEMA_STATEMENTS``：``CREATE TABLE/INDEX IF NOT EXISTS``（纯增量）；
        2. ``_ensure_added_columns``：``PRAGMA table_info`` → 只对缺失的列执行
           ``ALTER TABLE ... ADD COLUMN``（``tw_plan`` 与 ``tw_judgment``）。

        第 2 步是必需的：``CREATE TABLE IF NOT EXISTS`` 在"表已存在"时完全跳过，
        不会补新列。老库（U2 / J1 之前）的 ``tw_plan`` / ``tw_judgment`` 因此永远
        拿不到冻结条件列。
        """
        if self._schema_ready:
            return
        async with self._schema_lock:
            if self._schema_ready:
                return

            async def work(session: Any) -> None:
                for statement in _SCHEMA_STATEMENTS:
                    await session.execute(text(statement))
                await self._ensure_plan_columns(session)
                await self._ensure_judgment_columns(session)

            await self._write(work)
            self._schema_ready = True

    @staticmethod
    async def _ensure_plan_columns(session: Any) -> None:
        """给既有 ``tw_plan`` 补上 ``_PLAN_ADDED_COLUMNS`` 里缺的列（只增不改）。"""
        existing = {
            str(row[1])
            for row in (await session.execute(text("PRAGMA table_info(tw_plan)"))).fetchall()
        }
        if not existing:
            # 表不存在（不应发生：_SCHEMA_STATEMENTS 刚建过）——不静默跳过，
            # 否则后面的 INSERT 会以"no such table"变成 500 而不是明确失败。
            raise PublicationIntegrityError("tw_plan is missing after schema creation")
        for column, ddl in _PLAN_ADDED_COLUMNS:
            if column in existing:
                continue
            await session.execute(text(f"ALTER TABLE tw_plan ADD COLUMN {column} {ddl}"))

    @staticmethod
    async def _ensure_judgment_columns(session: Any) -> None:
        """给既有 ``tw_judgment`` 补上 ``_JUDGMENT_ADDED_COLUMNS`` 里缺的列。"""
        existing = {
            str(row[1])
            for row in (await session.execute(text("PRAGMA table_info(tw_judgment)"))).fetchall()
        }
        if not existing:
            raise PublicationIntegrityError("tw_judgment is missing after schema creation")
        for column, ddl in _JUDGMENT_ADDED_COLUMNS:
            if column in existing:
                continue
            await session.execute(text(f"ALTER TABLE tw_judgment ADD COLUMN {column} {ddl}"))

    async def _write(self, work: Callable[[Any], Awaitable[Any]]) -> Any:
        """在一个 writer session 内执行 ``work``；锁错误时用**新** session 重试。

        ``writer_session`` 已经保证：异常/取消时 rollback 并 close，commit 也在锁内。
        本方法额外保证：重试不复用同一 session，且重试前断言写门已释放。
        """
        _ = self.database  # 提前解析默认 database，避免首调抛未初始化错误
        attempt = 0
        while True:
            attempt += 1
            self.stats["write_attempts"] += 1
            try:
                async with self.database.writer_session() as session:
                    return await work(session)
            except OperationalError as exc:
                self.stats["lock_errors"] += 1
                # writer_session 已 rollback + close 当前 session；这里只确认写门归零，
                # 绝不在 poisoned session 上继续执行（AGENTS §九.4）。
                try:
                    _assert_writer_gate_released(self.database)
                except WriterGateLeaked:
                    self.stats["gate_leaks"] += 1
                    raise
                if attempt > self._retry_attempts:
                    self.stats["unrecovered"] += 1
                    raise WriteContention(
                        f"write lock not recovered after {attempt} attempts: {exc}"
                    ) from exc
                self.stats["retried"] += 1
                await asyncio.sleep(self._retry_delay_seconds * attempt)

    # -- G-S04：原子发布 --------------------------------------------------

    async def publish(
        self,
        draft: PublicationDraft,
        *,
        view_key: str,
        validate_inputs: Callable[[Any], Awaitable[None]] | None = None,
    ) -> PublishOutcome:
        """写入新版本并原子切换发布头。

        事务内的顺序：读当前头 → 晚响应/幂等判定 → 写新版本行 → flush → 切头 →
        commit。``tw_publish_head`` 的延迟外键在 commit 时校验，因此任何中断都只能
        得到"完整旧版"或"完整新版"。
        """
        _assert_draft_matches_scope(draft, view_key)
        body_json = _canonical_json(draft.body)
        identity_json = _canonical_json(list(draft.identity_rows))
        body_sha = hashlib.sha256(body_json.encode("utf-8")).hexdigest()
        identity_sha = hashlib.sha256(identity_json.encode("utf-8")).hexdigest()
        pub_id = f"{view_key}#{draft.snapshot_id}"
        timestamp = _utc_now_iso()

        async def work(session: Any) -> PublishOutcome:
            # Same-bar revisions have equal input_sequence. Recheck the actual
            # archive in this writer transaction before touching the publication.
            if validate_inputs is not None:
                await validate_inputs(session)
            if self._fault_injector is not None:
                injector = self._fault_injector

                @event.listens_for(session.sync_session, "before_commit")
                def _commit_hook(_sync_session: Any) -> None:
                    injector("commit")

            head = (
                (
                    await session.execute(
                        text(
                            "SELECT h.pub_id AS head_pub_id, h.seq, h.input_version, "
                            "h.input_sequence, p.snapshot_id "
                            "FROM tw_publish_head h LEFT JOIN tw_publication p "
                            "ON p.pub_id = h.pub_id AND p.view_key = h.view_key "
                            "WHERE h.view_key = :view_key"
                        ),
                        {"view_key": view_key},
                    )
                )
                .mappings()
                .first()
            )
            current_seq = None if head is None else int(head["seq"])

            if head is not None:
                self._reject_late_response(head, draft)
                if head["snapshot_id"] == draft.snapshot_id:
                    # 业务内容未变：不强求新版本，也不推进 seq；只把头的输入身份
                    # 对齐到本次可核验的输入，让消费方重读时版本匹配。
                    if head["input_version"] != draft.input_version:
                        await session.execute(
                            text(
                                "UPDATE tw_publish_head SET input_version = :input_version, "
                                "input_sequence = :input_sequence, published_at = :published_at "
                                "WHERE view_key = :view_key"
                            ),
                            {
                                "view_key": view_key,
                                "input_version": draft.input_version,
                                "input_sequence": draft.input_sequence,
                                "published_at": timestamp,
                            },
                        )
                        await session.flush()
                    self.stats["unchanged_publishes"] += 1
                    return PublishOutcome(
                        pub_id=str(head["head_pub_id"]),
                        snapshot_id=str(head["snapshot_id"]),
                        seq=int(head["seq"]),
                        changed=False,
                        previous_seq=int(head["seq"]),
                    )

            self._inject("write")
            inserted = await session.execute(
                text(
                    "INSERT OR IGNORE INTO tw_publication ("
                    "pub_id, view_key, snapshot_id, input_version, input_sequence, "
                    "contract_version, body_json, body_sha256, identity_json, "
                    "identity_sha256, created_at) VALUES ("
                    ":pub_id, :view_key, :snapshot_id, :input_version, :input_sequence, "
                    ":contract_version, :body_json, :body_sha256, :identity_json, "
                    ":identity_sha256, :created_at)"
                ),
                {
                    "pub_id": pub_id,
                    "view_key": view_key,
                    "snapshot_id": draft.snapshot_id,
                    "input_version": draft.input_version,
                    "input_sequence": draft.input_sequence,
                    "contract_version": draft.contract_version,
                    "body_json": body_json,
                    "body_sha256": body_sha,
                    "identity_json": identity_json,
                    "identity_sha256": identity_sha,
                    "created_at": timestamp,
                },
            )
            if inserted.rowcount == 0:
                # 内容寻址 id 已存在：同 id 必须同内容，否则是哈希/身份冲突。
                existing = (
                    (
                        await session.execute(
                            text(
                                "SELECT body_sha256, identity_sha256 FROM tw_publication "
                                "WHERE pub_id = :pub_id AND view_key = :view_key"
                            ),
                            {"pub_id": pub_id, "view_key": view_key},
                        )
                    )
                    .mappings()
                    .first()
                )
                if existing is None:
                    raise PublicationIntegrityError(
                        f"publication {pub_id!r} vanished after a conflicting insert"
                    )
                if (
                    existing["body_sha256"] != body_sha
                    or existing["identity_sha256"] != identity_sha
                ):
                    raise PublicationIntegrityError(
                        f"content-addressed id collision for {pub_id!r}: "
                        "same snapshot id, different bytes"
                    )

            # 显式 flush：新版本行在切头之前真的到达 SQL；"flush 后 / 切头前"的
            # 故障注入点也落在这里。
            await session.flush()
            self._inject("flush")

            next_seq = 1 if current_seq is None else current_seq + 1
            self._inject("head")
            await session.execute(
                text(
                    "INSERT INTO tw_publish_head ("
                    "view_key, pub_id, seq, input_version, input_sequence, published_at) "
                    "VALUES (:view_key, :pub_id, :seq, :input_version, :input_sequence, "
                    ":published_at) ON CONFLICT (view_key) DO UPDATE SET "
                    "pub_id = excluded.pub_id, seq = excluded.seq, "
                    "input_version = excluded.input_version, "
                    "input_sequence = excluded.input_sequence, "
                    "published_at = excluded.published_at"
                ),
                {
                    "view_key": view_key,
                    "pub_id": pub_id,
                    "seq": next_seq,
                    "input_version": draft.input_version,
                    "input_sequence": draft.input_sequence,
                    "published_at": timestamp,
                },
            )
            self.stats["published_versions"] += 1
            self.stats["head_advanced"] += 1
            # J1 留存（C67）：同事务写入每条机会的冻结判断。幂等：
            # INSERT OR IGNORE（snapshot_id, opportunity_id）唯一。
            await self._store_judgments(
                session,
                view_key=view_key,
                snapshot_id=draft.snapshot_id,
                as_of=draft.as_of,
                published_at=timestamp,
                body=draft.body,
                identity_rows=draft.identity_rows,
            )
            return PublishOutcome(
                pub_id=pub_id,
                snapshot_id=draft.snapshot_id,
                seq=next_seq,
                changed=True,
                previous_seq=current_seq,
            )

        return await self._write(work)

    @staticmethod
    async def _store_judgments(
        session: Any,
        *,
        view_key: str,
        snapshot_id: str,
        as_of: str,
        published_at: str,
        body: Mapping[str, Any],
        identity_rows: Sequence[Mapping[str, Any]] = (),
    ) -> int:
        """J1 留存：发布体 opportunities → tw_judgment（同写事务，幂等）。

        C67 硬约束（这些不是可选字段）：

        1. **零手填**：发布体里系统已经知道的一切都必须在**同一事务**里冻结，
           不接受"等用户在复盘页补录数量/费用"。缺失的部分落成显式 unknown +
           reason，而不是留空、补 0 或猜价位。
        2. **同快照同机会只一条**：``INSERT OR IGNORE`` + ``UNIQUE (snapshot_id,
           opportunity_id)``。重复发布（同快照重试）既不新增行也不改写历史。
        3. **修订和重发均链接前版**：有上一条留存时，新行的 ``prior_judgment_id``
           保留其编号。相同摘要标记 ``revision_kind='republished'``，不同摘要标记
           ``substantive``。历史行永不改写。
        4. **金额/价格一律 Decimal 字符串**（JSON 内的字符串），不落 float。
        """
        opportunities = body.get("opportunities")
        if not isinstance(opportunities, (list, tuple)) or not opportunities:
            return 0
        parts = str(view_key).split("|")
        view_instrument = parts[0] if len(parts) > 0 else ""
        view_horizon = parts[1] if len(parts) > 1 else ""
        versions = dict(body.get("versions") or {})
        anchors = {}
        for row in identity_rows:
            if row.get("projection_version"):
                versions["projection"] = row["projection_version"]
            # Each evaluation has exactly one setup/direction in this publication.
            key = (row["instrument_id"], row["horizon"], row["setup_key"], row["direction"])
            anchors[key] = row.get("review_anchor")
        count = 0
        for item in opportunities:
            if not isinstance(item, Mapping):
                continue
            opportunity_id = str(item.get("opportunity_id") or "")
            if not opportunity_id:
                continue
            instrument_id = str(
                item.get("instrument_id") or body.get("instrument_id") or view_instrument
            )
            horizon = str(item.get("primary_horizon") or body.get("horizon") or view_horizon)
            judgment_id = f"{snapshot_id}#{opportunity_id}"
            frozen = freeze_judgment_payload(
                {
                    **item,
                    "anchor": anchors.get(
                        (instrument_id, horizon, item.get("setup"), item.get("direction"))
                    ),
                },
                instrument_id=instrument_id,
                horizon=horizon,
                as_of=as_of,
                snapshot_id=snapshot_id,
                body=body,
                versions=versions,
            )
            # 前版 = 同机会**已留存且早于本快照**的最新一条。只读本 scope 的
            # 判断链，不跨标的/级别借用（串标的的修订链比没有链更糟）。
            prior = (
                (
                    await session.execute(
                        text(
                            "SELECT judgment_id, content_sha256 FROM tw_judgment "
                            "WHERE opportunity_id = :oid AND instrument_id = :iid "
                            "AND horizon = :hz AND snapshot_id <> :snap "
                            "ORDER BY published_at DESC, rowid DESC LIMIT 1"
                        ),
                        {
                            "oid": opportunity_id,
                            "iid": instrument_id,
                            "hz": horizon,
                            "snap": snapshot_id,
                        },
                    )
                )
                .mappings()
                .first()
            )
            prior_id = None if prior is None else str(prior["judgment_id"])
            if prior is None:
                revision_kind = "initial"
            elif str(prior["content_sha256"] or "") == frozen["content_sha256"]:
                # 条件完全没变：仍是新快照行（快照身份不同），但不是实质修订。
                revision_kind = "republished"
            else:
                revision_kind = "substantive"
            result = await session.execute(
                text(
                    "INSERT OR IGNORE INTO tw_judgment ("
                    "judgment_id, snapshot_id, view_key, instrument_id, horizon, "
                    "opportunity_id, episode_id, direction, setup, state, "
                    "trigger_json, invalidation_json, as_of, published_at, "
                    "targets_json, expires_at, expiry_bars, expiry_rule, "
                    "rules_version, timeline_version, projection_version, "
                    "cost_assumptions_json, data_freshness_json, "
                    "supporting_json, opposing_json, sizing_json, "
                    "prior_judgment_id, revision_kind, content_sha256) VALUES ("
                    ":judgment_id, :snapshot_id, :view_key, :instrument_id, :horizon, "
                    ":opportunity_id, :episode_id, :direction, :setup, :state, "
                    ":trigger_json, :invalidation_json, :as_of, :published_at, "
                    ":targets_json, :expires_at, :expiry_bars, :expiry_rule, "
                    ":rules_version, :timeline_version, :projection_version, "
                    ":cost_assumptions_json, :data_freshness_json, "
                    ":supporting_json, :opposing_json, :sizing_json, "
                    ":prior_judgment_id, :revision_kind, :content_sha256)"
                ),
                {
                    "judgment_id": judgment_id,
                    "snapshot_id": snapshot_id,
                    "view_key": view_key,
                    "instrument_id": instrument_id,
                    "horizon": horizon,
                    "opportunity_id": opportunity_id,
                    "episode_id": str(item.get("episode_id") or "") or None,
                    "direction": str(item.get("direction") or "") or None,
                    "setup": str(item.get("setup") or "") or None,
                    "state": str(item.get("state") or "") or None,
                    "trigger_json": frozen["trigger_json"],
                    "invalidation_json": frozen["invalidation_json"],
                    "as_of": as_of,
                    "published_at": published_at,
                    "prior_judgment_id": prior_id,
                    "revision_kind": revision_kind,
                    **frozen,
                },
            )
            inserted = int(result.rowcount or 0)
            if inserted:
                count += inserted
                await _ensure_tracking_row(
                    session,
                    judgment_id=judgment_id,
                    instrument_id=instrument_id,
                    horizon=horizon,
                    opportunity_id=opportunity_id,
                    frozen=frozen,
                    published_state=str(item.get("state") or "") or None,
                )
        return count

    @staticmethod
    def _reject_late_response(head: Mapping[str, Any], draft: PublicationDraft) -> None:
        if draft.input_sequence and head["input_sequence"]:
            if draft.input_sequence < int(head["input_sequence"]):
                raise StalePublication(
                    "late_response: input clock "
                    f"{draft.input_sequence} < published {head['input_sequence']}"
                )

    # -- G-S03：可核验读取 ------------------------------------------------

    async def read_published(self, view_key: str) -> PublishedRecord | None:
        """读取当前发布头与完整版本，并做内容自检。

        头与版本在**同一个只读事务**里读，避免看到"新头 + 旧版本"这类撕裂。
        自检失败抛 :class:`PublicationIntegrityError`——调用方必须把它当作
        "没有可核验 LKG"，不得降级使用坏数据。
        """
        async with self.database.session() as session:
            row = (
                (
                    await session.execute(
                        text(
                            # 头的输入身份是"已核验的最新输入"；版本的输入身份是
                            # "该内容第一次被算出来的输入"。两者可能不同（无新业务
                            # 内容时只对齐头，不新建版本），所以分别取名，避免歧义。
                            "SELECT h.view_key, h.pub_id, h.seq, h.published_at, "
                            "h.input_version AS head_input_version, "
                            "h.input_sequence AS head_input_sequence, "
                            "p.snapshot_id, p.input_version AS body_input_version, "
                            "p.input_sequence AS body_input_sequence, "
                            "p.contract_version, p.body_json, p.body_sha256, "
                            "p.identity_json, p.identity_sha256 "
                            "FROM tw_publish_head h JOIN tw_publication p "
                            "ON p.pub_id = h.pub_id AND p.view_key = h.view_key "
                            "WHERE h.view_key = :view_key"
                        ),
                        {"view_key": view_key},
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            return None
        return self._verify_row(row)

    @staticmethod
    def _verify_row(row: Mapping[str, Any]) -> PublishedRecord:
        body_json = str(row["body_json"])
        identity_json = str(row["identity_json"])
        if hashlib.sha256(body_json.encode("utf-8")).hexdigest() != row["body_sha256"]:
            raise PublicationIntegrityError("published body hash mismatch (corrupt cache)")
        if hashlib.sha256(identity_json.encode("utf-8")).hexdigest() != row["identity_sha256"]:
            raise PublicationIntegrityError("published identity hash mismatch (corrupt cache)")
        try:
            body = json.loads(body_json)
            identity_rows = tuple(json.loads(identity_json))
        except (TypeError, ValueError) as exc:
            raise PublicationIntegrityError(f"published payload is not JSON: {exc}") from exc
        if not isinstance(body, dict) or not identity_rows:
            raise PublicationIntegrityError("published payload is empty")
        contract_version = str(row["contract_version"])
        if contract_version != CONTRACT_VERSION:
            raise PublicationIntegrityError(
                f"published contract_version {contract_version!r} != {CONTRACT_VERSION!r}"
            )
        body_view = body.get("published_view") or {}
        if body_view.get("contract_version") != CONTRACT_VERSION:
            raise PublicationIntegrityError("body contract_version disagrees with the header")
        snapshot_id = str(row["snapshot_id"])
        if body.get("snapshot_id") != snapshot_id:
            raise PublicationIntegrityError("body snapshot_id disagrees with the publish head")
        if body_view.get("snapshot_id") != snapshot_id:
            raise PublicationIntegrityError("published_view snapshot_id disagrees with the head")
        recomputed = recompute_snapshot_id(identity_rows, as_of=_parse_iso(str(body.get("as_of"))))
        if recomputed != snapshot_id:
            raise PublicationIntegrityError(
                f"snapshot id {snapshot_id!r} != projection recomputation {recomputed!r}"
            )
        return PublishedRecord(
            view_key=str(row["view_key"]),
            pub_id=str(row["pub_id"]),
            seq=int(row["seq"]),
            snapshot_id=snapshot_id,
            # 头的输入身份 = 已核验的最新输入（无新业务内容时只是对齐头，不新建版本）。
            input_version=str(row["head_input_version"]),
            input_sequence=int(row["head_input_sequence"]),
            body_input_version=str(row["body_input_version"]),
            body_input_sequence=int(row["body_input_sequence"]),
            published_at=str(row["published_at"]),
            body=body,
            identity_rows=identity_rows,
            contract_version=contract_version,
        )


# ---------------------------------------------------------------------------
# U2 研究计划闭环：冻结条件 + 幂等键 + 预算预留/释放事实流
# ---------------------------------------------------------------------------
#
# 为什么这一域单独实现，而不是复用发布链路：
#
# - 发布链路是**内容寻址、只读快照**语义（同输入同 id、绝不原地改写）；研究计划
#   是**用户意图**语义（幂等键 + 状态机 + 预算占用），两者的并发边界不同。
# - 计划必须能原样读回"冻结的条件"（入场区/保护止损/目标/费用口径），否则用户
#   无法复核当初为什么这样算。旧 ``tw_plan`` 只有金额没有价格几何，读回的是一句
#   "1000 这个数"——不可审计。加列 + 一个请求摘要哈希把这件事补上。
# - 金额/价格/数量全部以 **TEXT 存 Decimal**，读回时用 ``Decimal()`` 重建。绝不
#   依赖 SQLite 的 NUMERIC 亲和（它会把 ``0.1+0.2`` 变成 float）。
#
# 状态机（唯一合法转移）::
#
#     draft --reserve--> reserved --release--> released
#
# 每种转移都由**条件更新**（``WHERE status = <前置状态>``）实现，所以并发重复请求
# 不会产生第二个事实；事实表上 ``UNIQUE (plan_id, kind)`` 是数据库层的硬兜底。


class PlanConflict(PublicationError):
    """计划域的业务拒绝（几何非法/幂等键冲突/预算版本不符/状态冲突）。

    ``code`` 是稳定的机器可读原因码，直接作为 HTTP 409/400 的 ``detail.code``；
    ``extra`` 里放调用方需要回显的字段（如 ``current_budget_version``）。
    """

    def __init__(self, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra: dict[str, Any] = dict(extra)


class PlanBudgetExhausted(PlanConflict):
    """预算不足以预留（明确失败，不部分预留、不静默截断）。"""


@dataclass(frozen=True, slots=True)
class PlanBudgetState:
    """一个 (horizon, market) 作用域的研究预算现状（全部 Decimal 精确值）。"""

    scope_key: str
    horizon: str
    market: str
    total: Decimal
    reserved_risk: Decimal
    reserved_margin: Decimal
    budget_version: str
    declared_at: str

    @property
    def available_risk(self) -> Decimal:
        return _budget_sum([self.total, self.reserved_risk.copy_negate()])

    @property
    def available_margin(self) -> Decimal:
        return _budget_sum([self.total, self.reserved_margin.copy_negate()])


def _plan_decimal(value: Any, *, field: str) -> Decimal:
    """TEXT → Decimal（float/bool 一律拒绝：金额/价格/数量禁 float）。"""
    if isinstance(value, bool) or isinstance(value, float):
        raise PublicationIntegrityError(f"{field} must be an exact decimal string, not float")
    if isinstance(value, Decimal):
        parsed = value
    elif isinstance(value, int):
        parsed = Decimal(value)
    elif isinstance(value, str):
        try:
            parsed = Decimal(value.strip())
        except InvalidOperation:
            raise PublicationIntegrityError(f"{field} is not a valid decimal: {value!r}") from None
    else:
        raise PublicationIntegrityError(
            f"{field} must be an exact decimal string, got {type(value).__name__}"
        )
    if not parsed.is_finite():
        raise PublicationIntegrityError(f"{field} must be finite, got {parsed!r}")
    return parsed


def plan_decimal_text(value: Any, *, field: str = "value") -> str:
    """规范化的精确十进制文本（无指数、无多余尾零）。

    用途有两个，都要求"同值同串"：

    1. **幂等摘要**：``"1000"`` / ``"1000.0"`` / ``"1000.00"`` 必须哈希相同，否则
       用户换个写法重放就会被误判成"不同 payload"；
    2. **落库与读回**：读回的字符串与保存时的规范化形式一致，前端可以直接比对。

    实现要点：``Decimal.normalize()`` 会把 ``1000`` 变成 ``1E+3``，所以这里用
    ``format(value, "f")`` 强制普通小数记法，再剥掉小数部分的尾零（只在含 ``.``
    时剥离，整数位不受影响）。
    """
    parsed = _plan_decimal(value, field=field)
    text = format(parsed, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    # ``-0`` 归一为 ``0``：负零与零是同一个金额，不应产生两个摘要。
    return "0" if text in ("", "-0") else text


def plan_payload_digest(payload: Mapping[str, Any]) -> str:
    """请求摘要：CE4（同 key 同 payload 回放）/ CE5（同 key 不同 payload 冲突）。

    摘要覆盖**全部冻结条件**，不只是金额——否则"改了止损但金额不变"会被误判成
    重放，把用户的新意图吞掉。做规范化（排序键、金额统一无尾零文本）后再哈希，
    因此 ``"1000"`` 与 ``"1000.0"`` 视为同一 payload，``1000`` 与 ``1000.01``
    视为不同 payload。
    """
    normalized = dict(payload)
    for key in ("amount", "entry_zone_low", "entry_zone_high", "protective_stop"):
        if normalized.get(key) is not None:
            normalized[key] = plan_decimal_text(normalized[key], field=key)
    targets = normalized.get("targets")
    if targets is not None:
        if not isinstance(targets, (list, tuple)):
            raise PublicationIntegrityError("targets must be a list of exact decimal strings")
        normalized["targets"] = [plan_decimal_text(item, field="targets[]") for item in targets]
    costs = normalized.get("costs")
    if isinstance(costs, Mapping):
        normalized["costs"] = {
            str(key): plan_decimal_text(value, field=f"costs.{key}") for key, value in costs.items()
        }
    return hashlib.sha256(_canonical_json(normalized).encode("utf-8")).hexdigest()


def _plan_scope_key(horizon: str, market: str) -> str:
    return f"{horizon}|{market}"


def plan_row_to_dict(row: Mapping[str, Any]) -> dict[str, Any]:
    """``tw_plan`` 行 → 对外计划 DTO（金额/价格保持 Decimal 字符串原文）。

    读回必须与保存时**逐字段一致**：金额、入场区上下沿、保护止损、目标列表、
    费用口径、方向、所属 scope。缺列（升级前保存的老行）显式返回 ``None`` 并把
    ``geometry_frozen`` 标 False，而不是补 0 或猜一个价位。
    """
    targets_raw = row.get("targets_json")
    targets: list[str] = []
    if targets_raw:
        try:
            parsed = json.loads(str(targets_raw))
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, list):
            targets = [str(item) for item in parsed]
    costs_raw = row.get("costs_json")
    costs: dict[str, str] = {}
    if costs_raw:
        try:
            parsed_costs = json.loads(str(costs_raw))
        except (TypeError, ValueError):
            parsed_costs = None
        if isinstance(parsed_costs, dict):
            costs = {str(key): str(value) for key, value in parsed_costs.items()}
    # 几何来源（2026-11-22 审计修正）。老行没有这一列 → ``None``，语义是
    # "来源未知"，与 ``geometry_frozen=False`` 的老行同口径，绝不补成 published。
    geometry_basis = row.get("geometry_basis_json")
    basis: dict[str, str] | None = None
    if geometry_basis:
        try:
            parsed_basis = json.loads(str(geometry_basis))
        except (TypeError, ValueError):
            parsed_basis = None
        if isinstance(parsed_basis, dict):
            basis = {str(key): str(value) for key, value in parsed_basis.items()}
    entry_low = row.get("entry_zone_low_text")
    entry_high = row.get("entry_zone_high_text")
    stop = row.get("protective_stop_text")
    return {
        "plan_id": row.get("plan_id"),
        "idempotency_key": row.get("idempotency_key"),
        "opportunity_id": row.get("opportunity_id"),
        "snapshot_id": row.get("snapshot_id"),
        "instrument_id": row.get("instrument_id"),
        "market": row.get("market"),
        "episode_id": row.get("episode_id"),
        "horizon": row.get("horizon"),
        "direction": row.get("direction"),
        "amount": row.get("amount_text"),
        "entry_zone_low": entry_low,
        "entry_zone_high": entry_high,
        "protective_stop": stop,
        "targets": targets,
        "costs": costs,
        # 几何是否已冻结：老行（升级前保存）没有这些列 → 明确 False，
        # 让消费方知道"这条计划不能当作完整条件复核"。
        #
        # 注意它只回答"值已落库、可原样读回"，**不**回答"值来自发布体"。
        # 后者看 ``geometry_basis``。
        "geometry_frozen": bool(entry_low and entry_high and stop),
        "geometry_basis": basis,
        "expected_budget_version": row.get("expected_budget_version"),
        "budget_version": row.get("budget_version"),
        "status": row.get("status"),
        "payload_sha256": row.get("payload_sha256"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        # 研究计划永远不是实账订单（合同硬约束，不是可选字段）。
        "research_only": True,
        "execution_authority": "none",
    }


def _scope_budget_policy(horizon: str, market: str, total: Decimal) -> Any:
    """把「一个作用域的研究预算总额」表达成 ``budget.BudgetPolicy``。

    分池语义：只给目标级别 100% 权重，其他级别 0，现金池 0；目标级别里只给目标
    市场 100% 占比。于是 ``build_capital_pools`` 得到的该 (horizon, market) 池资本
    恰好等于声明总额，其他池为 0——这正是「一个作用域只有这么多研究预算」。

    ``risk_limits`` 把 global / horizon / market 三个聚合上限都设成总额：
    ``BudgetBook.reserve`` 用这三项挡住风险额，用市场资本挡住保证金，因此风险额
    与保证金都被同一笔声明总额约束（研究口径下两者共用同一预算池）。
    """
    from app.schemas.trading_workspace import BudgetPolicy

    weights = {
        name: ("1" if name == horizon else "0") for name in ("weekly", "daily", "h4", "cash")
    }
    splits: dict[str, dict[str, str]] = {name: {} for name in ("weekly", "daily", "h4")}
    # 4h 池只允许 CRYPTO（已确认 #2）；其余级别允许任意已登记市场。
    if horizon == "h4" and market != "crypto":
        raise PlanConflict(
            "plan_budget_scope_ineligible",
            f"4h 研究预算池只接受 crypto，收到 {market}。",
        )
    splits[horizon] = {market: "1"}
    return BudgetPolicy(
        policy_version=f"tw-plan-scope-{horizon}-{market}",
        report_currency="USD",
        capital_basis="plan_configuration",
        horizon_weights={name: Decimal(value) for name, value in weights.items()},
        market_splits={
            name: {key: Decimal(value) for key, value in row.items()}
            for name, row in splits.items()
        },
        risk_limits={
            "global": str(total),
            f"horizon.{horizon}": str(total),
            f"market.{market}": str(total),
        },
        leverage_policy={},
        pending_params=[],
    )


def _build_scope_book(
    total: Decimal, *, horizon: str, market: str, ledger: Sequence[Mapping[str, Any]]
) -> Any:
    """按声明总额 + 已有事实流重建 ``BudgetBook``（Decimal 全程，无 float）。

    重建而不是"记住内存状态"：进程重启、并发请求、读接口都能从**事实流**得到同一
    结论。预算占用的唯一真源是 append-only 事实，而不是某个可变计数器。
    """
    from app.services.trading_workspace.budget import (
        BudgetBook,
        build_capital_pools,
        parse_risk_limits,
    )

    policy = _scope_budget_policy(horizon, market, total)
    book = BudgetBook(build_capital_pools(policy, total), parse_risk_limits(policy))
    # A smaller declaration can make a historical peak impossible to replay.
    # Only outstanding facts consume today's pool. Never drop a refused replay.
    released = {str(row["plan_id"]) for row in ledger if row["kind"] == "release"}
    for row in ledger:
        plan_id = str(row["plan_id"])
        if row["kind"] != "reserve" or plan_id in released:
            continue
        decision = book.reserve(
            plan_id=plan_id,
            episode_id=str(row.get("episode_id") or ""),
            horizon=str(row["horizon"]),
            market=str(row["market"]),
            risk_amount=_plan_decimal(row["risk_amount_text"], field="risk_amount_text"),
            margin_amount=_plan_decimal(row["margin_amount_text"], field="margin_amount_text"),
        )
        if not decision.granted or decision.reused:
            raise PlanConflict("plan_state_inconsistent", "原预留与预算无法核对，未新增占用。")
    return book


def _budget_sum(values: Sequence[Decimal]) -> Decimal:
    """Keep tiny outstanding amounts when much larger facts cancel."""
    if not values:
        return Decimal(0)
    with localcontext() as ctx:
        highest = max(v.adjusted() for v in values)
        lowest = min(v.as_tuple().exponent for v in values)
        ctx.prec = max(ctx.prec, highest - lowest + 1 + len(str(len(values))))
        return sum(values, Decimal(0))


def _sum_ledger(rows: Sequence[Mapping[str, Any]]) -> tuple[Decimal, Decimal]:
    """Sum signed Decimal facts. SQLite SUM on these TEXT columns would use REAL."""
    risk, margin = [], []
    for row in rows:
        if row["kind"] not in {"reserve", "release"}:
            raise PlanConflict("plan_state_inconsistent", "预留流水类型无法核对。")
        for amounts, key in ((risk, "risk_amount_text"), (margin, "margin_amount_text")):
            value = _plan_decimal(row[key], field=key)
            amounts.append(value if row["kind"] == "reserve" else value.copy_negate())
    return _budget_sum(risk), _budget_sum(margin)


class PlanStore:
    """研究计划存储：幂等保存、冻结条件读回、预算预留/释放（全部走 writer 门）。"""

    def __init__(self, store: PublicationStore) -> None:
        self._store = store

    @property
    def database(self) -> Any:
        return self._store.database

    async def ensure_schema(self) -> None:
        await self._store.ensure_schema()

    # -- 预算声明 ---------------------------------------------------------

    async def declare_budget(
        self,
        *,
        horizon: str,
        market: str,
        total: Any,
        budget_version: str,
    ) -> dict[str, Any]:
        """声明（或对齐）一个作用域的研究预算总额。

        幂等：同 scope 同总额同口径 → 直接返回现有声明，不做任何写入。总额变化
        时**不改写历史**——预算本身不是交易事实，但"已声明多少"必须可核对，所以
        这里采用覆盖式 upsert 并保留 ``declared_at``；计划占用由独立事实流承载，
        不会因为总额调整而丢失。
        """
        from app.services.trading_workspace.budget import TRADING_HORIZONS

        if horizon not in TRADING_HORIZONS:
            raise PlanConflict(
                "plan_horizon_unknown", f"未知级别 {horizon!r}；支持 {list(TRADING_HORIZONS)}。"
            )
        total_value = _plan_decimal(total, field="total")
        if total_value <= 0:
            raise PlanConflict("plan_budget_invalid", "研究预算总额必须为正数。")
        scope_key = _plan_scope_key(horizon, market)
        now = _utc_now_iso()

        async def work(session: Any) -> dict[str, Any]:
            await session.execute(
                text(
                    "INSERT INTO tw_plan_budget (scope_key, horizon, market, total_text, "
                    "budget_version, declared_at) VALUES (:scope, :hz, :market, :total, "
                    ":version, :now) ON CONFLICT(scope_key) DO UPDATE SET "
                    "total_text = excluded.total_text, "
                    "budget_version = excluded.budget_version, "
                    "declared_at = excluded.declared_at"
                ),
                {
                    "scope": scope_key,
                    "hz": horizon,
                    "market": market,
                    "total": str(total_value),
                    "version": str(budget_version),
                    "now": now,
                },
            )
            return await self._budget_state_in(
                session, scope_key=scope_key, horizon=horizon, market=market
            )

        return await self._store._write(work)

    async def read_budget(self, *, horizon: str, market: str) -> PlanBudgetState | None:
        scope_key = _plan_scope_key(horizon, market)
        await self.ensure_schema()
        async with self.database.session() as session:
            return await self._budget_state_in(
                session, scope_key=scope_key, horizon=horizon, market=market
            )

    @staticmethod
    async def _budget_state_in(
        session: Any, *, scope_key: str, horizon: str, market: str
    ) -> PlanBudgetState | None:
        declaration = (
            (
                await session.execute(
                    text(
                        "SELECT scope_key, horizon, market, total_text, budget_version, "
                        "declared_at FROM tw_plan_budget WHERE scope_key = :scope"
                    ),
                    {"scope": scope_key},
                )
            )
            .mappings()
            .first()
        )
        if declaration is None:
            return None
        ledger_rows = (
            (
                await session.execute(
                    text(
                        "SELECT kind, risk_amount_text, margin_amount_text FROM tw_plan_ledger "
                        "WHERE scope_key = :scope"
                    ),
                    {"scope": scope_key},
                )
            )
            .mappings()
            .all()
        )
        risk, margin = _sum_ledger(ledger_rows)
        return PlanBudgetState(
            scope_key=str(declaration["scope_key"]),
            horizon=str(declaration["horizon"]),
            market=str(declaration["market"]),
            total=_plan_decimal(declaration["total_text"], field="total_text"),
            reserved_risk=risk,
            reserved_margin=margin,
            budget_version=str(declaration["budget_version"]),
            declared_at=str(declaration["declared_at"]),
        )

    # -- 保存（幂等） -----------------------------------------------------

    @staticmethod
    async def _check_plan_judgment(
        session: Any,
        *,
        opportunity_id: str,
        snapshot_id: str,
        instrument_id: str,
        horizon: str,
        view_key: str,
        episode_id: str | None,
        validate_current: Callable[[Any, str], Awaitable[None]] | None,
    ) -> str:
        """Check the exact snapshot inside the writer, AFTER any idempotent replay."""
        # A watching/armed judgment can also have expired since publication.
        # Read its exact tracking row after replay, inside the insert txn.
        judgment = (
            (
                await session.execute(
                    text(
                        "SELECT j.state, j.instrument_id, j.horizon, j.view_key, j.episode_id, "
                        "t.status AS tracking_status FROM tw_judgment j "
                        "LEFT JOIN tw_judgment_tracking t ON t.judgment_id=j.judgment_id "
                        "WHERE j.opportunity_id=:oid AND j.snapshot_id=:snap"
                    ),
                    {"oid": opportunity_id, "snap": snapshot_id},
                )
            )
            .mappings()
            .one_or_none()
        )
        if judgment is None:
            raise PlanConflict("plan_opportunity_not_published", "找不到这份判断的发布记录。")
        episode = judgment["episode_id"] or ""
        if (
            judgment["instrument_id"] != instrument_id
            or judgment["horizon"] != horizon
            or judgment["view_key"] != view_key
            or (episode_id is not None and episode_id != episode)
        ):
            raise PlanConflict(
                "plan_scope_mismatch", "计划与发布判断的标的、市场、周期或机会记录不一致。"
            )
        state = judgment["state"]
        if state in {"expired", "invalidated", "closed"} or (
            state != "triggered" and judgment["tracking_status"] == "terminal"
        ):
            raise PlanConflict(
                "plan_opportunity_terminal", "该判断已经结束，不能新建计划或预留预算。"
            )
        if state == "triggered" and (
            validate_current is None or judgment["tracking_status"] == "terminal"
        ):
            raise PlanConflict(
                "plan_current_validity_unverified",
                "该条件曾触发，但当前有效性尚未核验，不能新建计划或预留预算。",
            )
        if validate_current is not None:
            await validate_current(session, state)
        return episode

    async def save_plan(
        self,
        *,
        idempotency_key: str,
        payload_digest: str,
        fields: Mapping[str, Any],
        validate_new_plan: Callable[[Any, str], Awaitable[None]] | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """幂等保存研究计划；返回 ``(行, 是否重放)``。

        判定顺序（与冻结合同一致）：

        1. 同 ``idempotency_key`` 已存在**且** ``payload_sha256`` 相同 → 重放原行，
           不新建、不产生任何副作用（CE4）；
        2. 同 key 存在但摘要不同 → ``PlanConflict('plan_idempotency_conflict')``，
           不写任何行（CE5）；
        3. 都不存在 → 插入新行 ``status='draft'``。

        判定与插入在**同一个 writer 事务**内完成，所以并发同 key 请求不会双双
        通过"不存在"检查：``idempotency_key UNIQUE`` 会让后者插入失败，此时按
        情形 1/2 重新判定（由调用方在本方法内处理）。
        """
        plan_id = f"twplan_{uuid4().hex[:16]}"
        now = _utc_now_iso()

        async def work(session: Any) -> tuple[dict[str, Any], bool]:
            existing = await self._read_plan_by_key(session, key=idempotency_key)
            if existing is not None:
                # Older digests did not include episode_id. Never let an explicit
                # change of episode reuse an otherwise identical receipt.
                if fields.get("episode") and fields["episode"] != existing.get("episode_id"):
                    raise PlanConflict("plan_idempotency_conflict", "该幂等键已用于另一段判断。")
                return await self._resolve_replay(existing, digest=payload_digest)
            episode = await self._check_plan_judgment(
                session,
                opportunity_id=fields["oid"],
                snapshot_id=fields["snap"],
                instrument_id=fields["iid"],
                horizon=fields["hz"],
                view_key=fields["view_key"],
                episode_id=fields.get("episode") or None,
                validate_current=validate_new_plan,
            )
            await session.execute(
                text(
                    "INSERT INTO tw_plan (plan_id, idempotency_key, opportunity_id, "
                    "snapshot_id, instrument_id, market, episode_id, horizon, direction, "
                    "amount_text, entry_zone_low_text, entry_zone_high_text, "
                    "protective_stop_text, targets_json, costs_json, geometry_basis_json, "
                    "payload_sha256, expected_budget_version, budget_version, status, "
                    "created_at, updated_at) "
                    "VALUES (:plan_id, :key, :oid, :snap, :iid, :market, :episode, :hz, "
                    ":direction, :amount, :entry_low, :entry_high, :stop, :targets, :costs, "
                    ":basis, :digest, :expected, :budget, 'draft', :now, :now)"
                ),
                {
                    "plan_id": plan_id,
                    "key": idempotency_key,
                    "basis": fields.get("basis"),
                    **fields,
                    "episode": episode,
                    "digest": payload_digest,
                    "now": now,
                },
            )
            row = await self._read_plan_by_id(session, plan_id=plan_id)
            if row is None:  # pragma: no cover - 插入后立刻读必命中
                raise PublicationIntegrityError("plan row vanished right after insert")
            return plan_row_to_dict(row), False

        return await self._store._write(work)

    @staticmethod
    async def _resolve_replay(
        existing: Mapping[str, Any], *, digest: str
    ) -> tuple[dict[str, Any], bool]:
        """同 key 已存在：摘要相同则重放，不同则明确冲突（零副作用）。"""
        stored = existing.get("payload_sha256")
        if stored is None:
            # 升级前保存的老行没有摘要列：无法证明 payload 相同，按冲突处理而不是
            # 乐观重放——宁可让用户换 key 重新提交，也不静默吞掉新意图。
            raise PlanConflict(
                "plan_idempotency_conflict",
                "该幂等键对应的计划保存于几何冻结之前，无法核验 payload 是否一致；"
                "请换一个 idempotency_key 重新提交。",
            )
        if str(stored) != digest:
            raise PlanConflict(
                "plan_idempotency_conflict",
                "同 idempotency_key 但 payload 不同；必须换 key 提交新意图。",
            )
        return plan_row_to_dict(existing), True

    @staticmethod
    async def _read_plan_by_key(session: Any, *, key: str) -> Mapping[str, Any] | None:
        return (
            (
                await session.execute(
                    text("SELECT * FROM tw_plan WHERE idempotency_key = :key"), {"key": key}
                )
            )
            .mappings()
            .first()
        )

    @staticmethod
    async def _read_plan_by_id(session: Any, *, plan_id: str) -> Mapping[str, Any] | None:
        return (
            (
                await session.execute(
                    text("SELECT * FROM tw_plan WHERE plan_id = :pid"), {"pid": plan_id}
                )
            )
            .mappings()
            .first()
        )

    async def read_plan(
        self, plan_id: str, *, include_budget_entries: bool = False
    ) -> dict[str, Any] | None:
        """Read saved values without migrating old tables or inferring a reservation."""
        plan = None
        try:
            async with self.database.session() as session:
                row = await self._read_plan_by_id(session, plan_id=plan_id)
                if row is None:
                    return None
                plan = plan_row_to_dict(row)
                if "market" not in row:
                    plan["market"] = "crypto"  # Same pre-U2 default as the list.
                if include_budget_entries:
                    entries = await self._read_ledger(session, plan_id=plan_id)
                    plan["budget_entries"] = [
                        {
                            "entry_id": entry["entry_id"],
                            "kind": entry["kind"],
                            "risk_amount": entry["risk_amount_text"],
                            "margin_amount": entry["margin_amount_text"],
                            "occurred_at": entry["occurred_at"],
                        }
                        for entry in entries
                    ]
        except OperationalError as exc:
            if "no such table: tw_plan" in str(exc).lower() and plan is None:
                return None
            if (
                plan is None
                or not include_budget_entries
                or not any(msg in str(exc).lower() for msg in ("no such column", "no such table"))
            ):
                raise
            # Legacy plan available, but no independently verifiable ledger.
            plan["budget_entries"] = None
        return plan

    # -- 列表（只读；页面重载后发现已保存计划） ---------------------------
    #
    # 这个读方法**刻意不调用 ``ensure_schema()``**：列表是只读视图，建表/加列是
    # 保存与发布路径的职责（AGENTS §九.3「请求路径只读已发布快照」的同类约束）。
    # 表不存在不是错误，而是"确实没有可列出的计划"——返回空结果，让前端渲染
    # 诚实的空态，而不是 500 或伪造一条计划。
    #
    # 列清单显式列出，不用 ``SELECT *``：这样列表接口不会因为将来加列而自动
    # 泄漏新字段；退化路径（旧库缺 U2 列）也只需换一份列清单。

    #: 当前列集合（U2 之后）：几何列只用于派生 ``geometry_frozen``。
    _LIST_COLUMNS = (
        "plan_id, opportunity_id, snapshot_id, instrument_id, market, horizon, "
        "direction, amount_text, status, budget_version, created_at, updated_at, "
        "entry_zone_low_text, entry_zone_high_text, protective_stop_text"
    )
    #: U2 之前的列集合（``CREATE TABLE IF NOT EXISTS`` 时的原始列）。
    _LIST_LEGACY_COLUMNS = (
        "plan_id, opportunity_id, snapshot_id, instrument_id, horizon, direction, "
        "amount_text, status, budget_version, created_at, updated_at"
    )
    #: 摘要字段白名单：全部来自 ``plan_row_to_dict``，不新增对外键。
    _SUMMARY_KEYS = (
        "plan_id",
        "opportunity_id",
        "snapshot_id",
        "instrument_id",
        "market",
        "horizon",
        "direction",
        "amount",
        "geometry_frozen",
        "status",
        "budget_version",
        "created_at",
        "updated_at",
        # 研究计划不是实账订单：与单条 GET 一致地携带这两个硬约束标记。
        "research_only",
        "execution_authority",
    )

    @classmethod
    def plan_summary(cls, row: Mapping[str, Any]) -> dict[str, Any]:
        """``tw_plan`` 行 → 列表摘要。

        摘要**由 ``plan_row_to_dict`` 投影而来**，不是另一套字段拼装：单条 GET 与
        列表对同一 ``plan_id`` 的同名字段必须逐字段相同（含金额的 Decimal 文本
        原文），否则前端"发现计划"和"打开计划"会看到两个不同的值。
        """
        full = plan_row_to_dict(row)
        return {key: full[key] for key in cls._SUMMARY_KEYS}

    @classmethod
    def _legacy_plan_summary(cls, row: Mapping[str, Any]) -> dict[str, Any]:
        """旧库（U2 前）行的摘要：缺失列按 unknown 解释，市场按文档口径补 crypto。

        ``market`` 的默认值不是这里发明的：``_PLAN_ADDED_COLUMNS`` 里该列是
        ``TEXT NOT NULL DEFAULT 'crypto'``，且 ``reserve_plan`` 对老行同样用
        ``row.get("market") or "crypto"`` 解释。几何三列缺失 → ``geometry_frozen``
        保持 False（``plan_row_to_dict`` 已如此），不补 0 也不猜价位。
        """
        summary = cls.plan_summary(row)
        if not summary.get("market"):
            summary["market"] = "crypto"
        return summary

    async def list_plans(
        self,
        *,
        instrument_id: str,
        horizon: str,
        market: str | None = None,
        opportunity_id: str | None = None,
        status: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        """列出某作用域内的研究计划（**纯读**，最新在前）。

        作用域：``(instrument_id, horizon)`` 必选；``market`` / ``opportunity_id`` /
        ``status`` 可选且按等值过滤。``market`` 省略时不按市场过滤（标的目录里
        ``instrument_id`` 全局唯一，正常情况下市场已由标的决定）；显式给出时绝不
        跨市场返回。

        排序：``created_at DESC, plan_id DESC``。``plan_id`` 是主键，所以这个
        排序是全序——同一毫秒创建的多条计划顺序也稳定，重复调用结果一致。

        ``total`` 是**作用域内匹配总数**（不受 ``limit`` 截断），``plans`` 最多
        ``limit`` 条：调用方据此判断"还有更多计划被截断"，而不是把截断当成全部。

        降级：表不存在 → 空结果；旧库缺 U2 列（``no such column``）→ 退化为旧列
        集合，几何列按 unknown 解释（``geometry_frozen=False``，不猜价位、不补 0）。
        本方法在任何路径上都不写库、不建表、不加列。
        """
        iid = str(instrument_id or "").strip()
        hz = str(horizon or "").strip()
        market_value = str(market or "").strip().lower()
        opp_value = str(opportunity_id or "").strip()
        status_value = str(status or "").strip().lower()
        # 防御性上限：端点已用 Query(ge=1, le=100) 约束，这里再夹一次，
        # 避免将来别的调用方传入无界 limit 把整表读进内存。
        bounded_limit = max(1, min(int(limit), 100))

        clauses: list[str] = ["instrument_id = :iid", "horizon = :hz"]
        filter_params: dict[str, Any] = {"iid": iid, "hz": hz}
        if opp_value:
            clauses.append("opportunity_id = :oid")
            filter_params["oid"] = opp_value
        if status_value:
            clauses.append("status = :status")
            filter_params["status"] = status_value
        base_where = " AND ".join(clauses)

        async def _read(columns: str, *, market_filter: str | None) -> tuple[list[Any], int]:
            """同一只读事务里取 (总匹配数, 受 limit 截断的页)。

            ``total`` 用独立 COUNT：``LIMIT`` 只截断返回页，不改变"作用域内还有
            多少条"——前端据此决定是否提示"还有更多"。
            """
            where = base_where
            query_params = dict(filter_params)
            if market_filter:
                where = f"{where} AND market = :market"
                query_params["market"] = market_filter
            async with self.database.session() as session:
                total = (
                    await session.execute(
                        text(f"SELECT COUNT(*) FROM tw_plan WHERE {where}"), query_params
                    )
                ).scalar()
                rows = (
                    (
                        await session.execute(
                            text(
                                f"SELECT {columns} FROM tw_plan WHERE {where} "
                                "ORDER BY created_at DESC, plan_id DESC LIMIT :limit OFFSET :offset"
                            ),
                            {**query_params, "limit": bounded_limit, "offset": max(0, offset)},
                        )
                    )
                    .mappings()
                    .all()
                )
            return list(rows), int(total or 0)

        try:
            rows, total = await _read(self._LIST_COLUMNS, market_filter=market_value or None)
        except OperationalError as exc:
            message = str(exc).lower()
            if "no such table" in message:
                # 从未初始化（或极老库）：没有可列出的计划，不是服务器错误。
                return {"plans": [], "total": 0}
            if "no such column" not in message:
                raise
            # 旧库（U2 加列前）：只读旧列集合。旧表没有 market 列，而 U2 的加列
            # 语句会把历史行一律填成 'crypto'，所以此处按"旧行都是 crypto"精确
            # 处理——要 crypto 就不额外过滤，要其他市场则必然没有匹配行。
            if market_value and market_value != "crypto":
                return {"plans": [], "total": 0}
            rows, total = await _read(self._LIST_LEGACY_COLUMNS, market_filter=None)
            return {"plans": [self._legacy_plan_summary(row) for row in rows], "total": total}
        return {"plans": [self.plan_summary(row) for row in rows], "total": total}

    # -- 预留 / 释放 -------------------------------------------------------

    async def reserve_plan(
        self,
        *,
        plan_id: str,
        expected_budget_version: str | None = None,
        view_key: str,
        validate_current: Callable[[Any, str], Awaitable[None]],
        risk_amount: Any,
        margin_amount: Any,
    ) -> dict[str, Any]:
        """预留：``draft → reserved`` + 写一条 append-only ``reserve`` 事实。

        幂等与守恒：
        - 已 ``reserved`` 且已有 reserve 事实 → 重放原行（``replayed=True``），
          **不**再写第二条事实，所以不会双扣；
        - 已 ``released`` → 明确拒绝（释放后不得"重新预留"制造第二条事实）；
        - 预算口径（``budget_version``）与当前口径或调用方期望不符 → 拒绝，
          且因为检查发生在写事实之前，**没有任何副作用**；
        - 可用额度不足 → ``PlanBudgetExhausted``，同样零副作用（不部分预留）。
        """
        risk = _plan_decimal(risk_amount, field="risk_amount")
        margin = _plan_decimal(margin_amount, field="margin_amount")
        if risk < 0 or margin < 0:
            raise PlanConflict("plan_amount_invalid", "预留的 risk/margin 不能为负。")

        from app.services.trading_workspace.budget import BUDGET_VERSION

        async def work(session: Any) -> dict[str, Any]:
            row = await self._read_plan_by_id(session, plan_id=plan_id)
            if row is None:
                raise PlanConflict("plan_not_found", f"无计划 {plan_id}。")
            status = str(row["status"])
            scope_key = _plan_scope_key(str(row["horizon"]), str(row.get("market") or "crypto"))
            if status == "reserved":
                # 幂等重放：只有真的存在 reserve 事实才算"已预留"。
                ledger = await self._read_ledger(session, plan_id=plan_id)
                if any(str(item["kind"]) == "reserve" for item in ledger):
                    return {**plan_row_to_dict(row), "replayed": True}
                raise PlanConflict(
                    "plan_state_inconsistent",
                    "计划标为 reserved 但缺少预留事实，需人工核对（不自动补写）。",
                )
            if status == "released":
                raise PlanConflict(
                    "plan_state_conflict", "计划已释放，不能重新预留；如仍有效请新建计划。"
                )
            if status != "draft":
                raise PlanConflict("plan_state_conflict", f"计划状态 {status} 不能预留。")
            if str(row["budget_version"] or "") != BUDGET_VERSION:
                raise PlanConflict(
                    "plan_budget_version_mismatch",
                    f"预算口径已更新（当前 {BUDGET_VERSION}），请按新口径重建计划。",
                    current_budget_version=BUDGET_VERSION,
                )
            expected_matches = (
                expected_budget_version is None or str(expected_budget_version) == BUDGET_VERSION
            )
            if not expected_matches:
                raise PlanConflict(
                    "plan_budget_version_mismatch",
                    f"预算口径已更新（当前 {BUDGET_VERSION}），请按新口径重算后重试。",
                    current_budget_version=BUDGET_VERSION,
                )
            budget = await self._budget_state_in(
                session,
                scope_key=scope_key,
                horizon=str(row["horizon"]),
                market=str(row.get("market") or "crypto"),
            )
            if budget is None:
                raise PlanConflict(
                    "plan_budget_undeclared",
                    f"作用域 {scope_key} 尚未声明研究预算，不能预留；请先声明总额。",
                )
            if budget.budget_version != BUDGET_VERSION:
                raise PlanConflict(
                    "plan_budget_version_mismatch",
                    f"作用域预算口径 {budget.budget_version} 与当前 {BUDGET_VERSION} 不一致。",
                    current_budget_version=BUDGET_VERSION,
                )
            await self._check_plan_judgment(
                session,
                opportunity_id=row["opportunity_id"],
                snapshot_id=row["snapshot_id"],
                instrument_id=row["instrument_id"],
                horizon=row["horizon"],
                view_key=view_key,
                episode_id=row.get("episode_id") or "",
                validate_current=validate_current,
            )
            # Lowering the declaration may leave an existing deficit. Keep the
            # original reservation releasable; never fund new drafts out of it.
            if budget.available_risk < 0 or budget.available_margin < 0:
                raise PlanBudgetExhausted(
                    "plan_budget_exhausted",
                    "已有预留超出当前预算，请先核对已有占用。",
                    blocked_reasons=["existing_reservations_exceed_budget"],
                    available_risk=str(budget.available_risk),
                    available_margin=str(budget.available_margin),
                    requested_risk=str(risk),
                    requested_margin=str(margin),
                )
            ledger = await self._read_scope_ledger(session, scope_key=scope_key)
            # Use enough places for exact additions and differences in the book.
            # Non-negative active amounts cannot have a finer scale than their sum.
            amounts = (budget.total, budget.reserved_risk, budget.reserved_margin, risk, margin)
            with localcontext() as ctx:
                ctx.prec = max(
                    60,
                    max(x.adjusted() for x in amounts)
                    - min(x.as_tuple().exponent for x in amounts)
                    + 3,
                )
                book = _build_scope_book(
                    budget.total,
                    horizon=str(row["horizon"]),
                    market=str(row.get("market") or "crypto"),
                    ledger=ledger,
                )
                if (
                    book.global_risk_remaining() != budget.available_risk
                    or book.global_margin_remaining() != budget.available_margin
                ):
                    raise PlanConflict(
                        "plan_state_inconsistent", "可用额与预留流水不一致，未新增占用。"
                    )
                decision = book.reserve(
                    plan_id=plan_id,
                    episode_id=str(row.get("episode_id") or ""),
                    horizon=str(row["horizon"]),
                    market=str(row.get("market") or "crypto"),
                    risk_amount=risk,
                    margin_amount=margin,
                )
            if not decision.granted:
                raise PlanBudgetExhausted(
                    "plan_budget_exhausted",
                    "预算不足，未预留任何额度。",
                    blocked_reasons=list(decision.blocked_reasons),
                    available_risk=str(budget.available_risk),
                    available_margin=str(budget.available_margin),
                    requested_risk=str(risk),
                    requested_margin=str(margin),
                )
            if decision.reused:
                # plan_id 已在事实流里预留过 —— 与上面的 status 检查互补，
                # 这里再挡一次，保证不会写第二条 reserve 事实。
                return {**plan_row_to_dict(row), "replayed": True}
            now = _utc_now_iso()
            updated = await session.execute(
                text(
                    "UPDATE tw_plan SET status = 'reserved', budget_version = :bv, "
                    "updated_at = :now WHERE plan_id = :pid AND status = 'draft'"
                ),
                {"bv": BUDGET_VERSION, "now": now, "pid": plan_id},
            )
            if int(updated.rowcount or 0) != 1:
                # 条件更新落空 = 并发方先改了状态；不写事实，按冲突返回。
                raise PlanConflict("plan_state_conflict", "计划状态已被并发修改，请重读后重试。")
            await self._append_ledger(
                session,
                plan_id=plan_id,
                scope_key=scope_key,
                kind="reserve",
                horizon=str(row["horizon"]),
                market=str(row.get("market") or "crypto"),
                episode_id=str(row.get("episode_id") or ""),
                risk=risk,
                margin=margin,
                budget_revision=await self._next_revision(session, scope_key=scope_key),
                occurred_at=now,
            )
            fresh = await self._read_plan_by_id(session, plan_id=plan_id)
            if fresh is None:  # pragma: no cover
                raise PublicationIntegrityError("plan row vanished right after reserve")
            return {**plan_row_to_dict(fresh), "replayed": False}

        return await self._store._write(work)

    async def release_plan(self, *, plan_id: str) -> dict[str, Any]:
        """释放：``reserved → released`` + 写一条 append-only ``release`` 事实。

        幂等与守恒：
        - 已 ``released`` → 重放原行（``replayed=True``），**不**再写第二条事实，
          所以不会双退；
        - ``draft``（从未预留）→ 明确拒绝，不"平账"出一条无来源的退还；
        - 退还金额**精确等于**该计划已记的 reserve 事实（从事实流读回，不用入参），
          因此 release 永远不可能退多或退少。
        """

        async def work(session: Any) -> dict[str, Any]:
            row = await self._read_plan_by_id(session, plan_id=plan_id)
            if row is None:
                raise PlanConflict("plan_not_found", f"无计划 {plan_id}。")
            status = str(row["status"])
            if status == "released":
                return {**plan_row_to_dict(row), "replayed": True}
            if status != "reserved":
                raise PlanConflict("plan_state_conflict", "未预留的计划不能释放。")
            ledger = await self._read_ledger(session, plan_id=plan_id)
            reserved = [item for item in ledger if str(item["kind"]) == "reserve"]
            if not reserved:
                raise PlanConflict(
                    "plan_state_inconsistent",
                    "计划标为 reserved 但缺少预留事实，不能凭空释放。",
                )
            if any(str(item["kind"]) == "release" for item in ledger):
                # 已有 release 事实但状态不是 released：状态与事实不一致，不重复退。
                raise PlanConflict(
                    "plan_state_inconsistent",
                    "已有释放事实但计划状态不是 released，需人工核对（不重复退还）。",
                )
            source = reserved[0]
            now = _utc_now_iso()
            updated = await session.execute(
                text(
                    "UPDATE tw_plan SET status = 'released', updated_at = :now "
                    "WHERE plan_id = :pid AND status = 'reserved'"
                ),
                {"now": now, "pid": plan_id},
            )
            if int(updated.rowcount or 0) != 1:
                raise PlanConflict("plan_state_conflict", "计划状态已被并发修改，请重读后重试。")
            await self._append_ledger(
                session,
                plan_id=plan_id,
                scope_key=str(source["scope_key"]),
                kind="release",
                horizon=str(source["horizon"]),
                market=str(source["market"]),
                episode_id=str(source["episode_id"]),
                # 退还原额（不是重新计算、不是入参），保证守恒。
                risk=_plan_decimal(source["risk_amount_text"], field="risk_amount_text"),
                margin=_plan_decimal(source["margin_amount_text"], field="margin_amount_text"),
                budget_revision=await self._next_revision(
                    session, scope_key=str(source["scope_key"])
                ),
                occurred_at=now,
            )
            fresh = await self._read_plan_by_id(session, plan_id=plan_id)
            if fresh is None:  # pragma: no cover
                raise PublicationIntegrityError("plan row vanished right after release")
            return {**plan_row_to_dict(fresh), "replayed": False}

        return await self._store._write(work)

    @staticmethod
    async def _read_ledger(session: Any, *, plan_id: str) -> list[Mapping[str, Any]]:
        return list(
            (
                await session.execute(
                    text(
                        "SELECT entry_id, plan_id, scope_key, kind, horizon, market, "
                        "episode_id, risk_amount_text, margin_amount_text, budget_revision, "
                        "occurred_at FROM tw_plan_ledger WHERE plan_id = :pid "
                        "ORDER BY budget_revision"
                    ),
                    {"pid": plan_id},
                )
            )
            .mappings()
            .all()
        )

    @staticmethod
    async def _read_scope_ledger(session: Any, *, scope_key: str) -> list[Mapping[str, Any]]:
        """读一个作用域的全部事实（重建 ``BudgetBook`` 用，按预算修订号排序）。"""
        return list(
            (
                await session.execute(
                    text(
                        "SELECT entry_id, plan_id, scope_key, kind, horizon, market, "
                        "episode_id, risk_amount_text, margin_amount_text, budget_revision, "
                        "occurred_at FROM tw_plan_ledger WHERE scope_key = :scope "
                        "ORDER BY budget_revision"
                    ),
                    {"scope": scope_key},
                )
            )
            .mappings()
            .all()
        )

    @staticmethod
    async def _next_revision(session: Any, *, scope_key: str) -> int:
        current = (
            await session.execute(
                text("SELECT MAX(budget_revision) FROM tw_plan_ledger WHERE scope_key = :scope"),
                {"scope": scope_key},
            )
        ).scalar()
        return int(current or 0) + 1

    @staticmethod
    async def _append_ledger(
        session: Any,
        *,
        plan_id: str,
        scope_key: str,
        kind: str,
        horizon: str,
        market: str,
        episode_id: str,
        risk: Decimal,
        margin: Decimal,
        budget_revision: int,
        occurred_at: str,
    ) -> None:
        """追加一条预算事实（append-only；``UNIQUE (plan_id, kind)`` 兜底重放）。"""
        await session.execute(
            text(
                "INSERT INTO tw_plan_ledger (entry_id, plan_id, scope_key, kind, horizon, "
                "market, episode_id, risk_amount_text, margin_amount_text, budget_revision, "
                "occurred_at) VALUES (:entry_id, :plan_id, :scope, :kind, :hz, :market, "
                ":episode, :risk, :margin, :revision, :now)"
            ),
            {
                "entry_id": f"twplanentry_{uuid4().hex[:16]}",
                "plan_id": plan_id,
                "scope": scope_key,
                "kind": kind,
                "hz": horizon,
                "market": market,
                "episode": episode_id,
                "risk": str(risk),
                "margin": str(margin),
                "revision": budget_revision,
                "now": occurred_at,
            },
        )


# ---------------------------------------------------------------------------
# J1 后台追踪（C67）：已闭合 K 线 → 触发 / 过期 / 失效 / 目标 / 止损事实
# ---------------------------------------------------------------------------
#
# 为什么是**追加式事实 + 游标**，而不是改写判断行：
#
# - 判断（``tw_judgment``）是发布时冻结的**历史事实**，改它等于篡改当初为什么
#   这样判断；C67 明确要求"绝不覆盖过去条件"。
# - 后果（trigger / expired / invalidated / target_hit / stop_hit）是**新发生
#   的事实**，只追加。幂等靠数据库：``UNIQUE (judgment_id, bar_open_ms)`` 让
#   「同一判断 + 同一根 K 线」最多一条事实；重复轮询、重启重算、游标回退都
#   不可能双记。
# - 唯一可变的表是 ``tw_judgment_tracking``（游标 + 状态）。它不含任何条件，
#   丢了可以靠重放 K 线完全重建——所以"写游标"不是改写历史。
#
# 冲突口径（C67 明确禁止挑有利路径）：
#
# - **一根 K 线的 high/low 同时跨过止损与目标** ⇒ ``path_ambiguous``，附该 K 线
#   的 ``bar_open_at``～``bar_close_at`` 区间与两个价位。绝不因为"目标更远就先
#   记 target_hit"，也绝不因为"保守"就记 stop_hit——两者都是编造顺序。
# - 同一根 K 线先到达目标但止损也在同一根被触及，同样属于不可判定：日内顺序
#   需要更低周期的数据，而本版只用所属级别的已闭合 K 线。
#
# 期限口径：
#
# - ``expiry_bars`` 是「机会创建之后走过的所属级别 K 线根数」（与 lifecycle
#   A13 同一口径），到数仍未触发 ⇒ ``expired_no_trigger``。
# - 触发之后 ``expiry_bars`` 继续用于「观察窗口」判断；窗口用尽仍未到目标/止损
#   ⇒ ``observation_exhausted``（不是 target/stop，不编造结局）。
#
# 说明：本模块不复制 lifecycle 的状态机（那是 episode 的权威），只消费它的
# ``HORIZON_BAR_INTERVAL`` 与 ``timeline_parameters_for``；结果事实的 kind 是
# 追踪域自己的稳定词表（见 ``JUDGMENT_TRACK_KINDS``）。

#: 追踪事实 kind 的稳定词表（前端/审计直接引用；新增 kind 必须同时升版本）。
JUDGMENT_KIND_TRIGGERED = "triggered"
JUDGMENT_KIND_EXPIRED_NO_TRIGGER = "expired_no_trigger"
JUDGMENT_KIND_INVALIDATED = "invalidated"
JUDGMENT_KIND_TARGET_HIT = "target_hit"
JUDGMENT_KIND_STOP_HIT = "stop_hit"
JUDGMENT_KIND_PATH_AMBIGUOUS = "path_ambiguous"
JUDGMENT_KIND_OBSERVATION_EXHAUSTED = "observation_exhausted"

JUDGMENT_TRACK_KINDS: tuple[str, ...] = (
    JUDGMENT_KIND_TRIGGERED,
    JUDGMENT_KIND_EXPIRED_NO_TRIGGER,
    JUDGMENT_KIND_INVALIDATED,
    JUDGMENT_KIND_TARGET_HIT,
    JUDGMENT_KIND_STOP_HIT,
    JUDGMENT_KIND_PATH_AMBIGUOUS,
    JUDGMENT_KIND_OBSERVATION_EXHAUSTED,
)

#: 终态意图：一旦写入，该判断不再需要继续追踪（``path_ambiguous`` 与
#: ``observation_exhausted`` 是终态，因为本版没有更低周期数据可以消歧）。
JUDGMENT_TERMINAL_KINDS: frozenset[str] = frozenset(
    {
        JUDGMENT_KIND_INVALIDATED,
        JUDGMENT_KIND_TARGET_HIT,
        JUDGMENT_KIND_STOP_HIT,
        JUDGMENT_KIND_PATH_AMBIGUOUS,
        JUDGMENT_KIND_OBSERVATION_EXHAUSTED,
        JUDGMENT_KIND_EXPIRED_NO_TRIGGER,
    }
)

#: 追踪阶段（``tw_judgment_tracking.phase``）：只有三态，够表达"追什么"。
JUDGMENT_PHASE_WATCHING = "watching"
JUDGMENT_PHASE_TRIGGERED = "triggered"
JUDGMENT_PHASE_TERMINAL = "terminal"

#: 追踪状态（``tw_judgment_tracking.status``）：
#: pending = 尚未读过任何 K 线；running = 某次推进持租约；idle = 读过但无结论；
#: terminal = 已出终态结论；paused = 缺少可核验输入（缺口，不猜）。
JUDGMENT_STATUS_PENDING = "pending"
JUDGMENT_STATUS_RUNNING = "running"
JUDGMENT_STATUS_IDLE = "idle"
JUDGMENT_STATUS_TERMINAL = "terminal"
JUDGMENT_STATUS_PAUSED = "paused"

#: 追踪口径版本：改变判定口径（区间/顺序/过期）必须发新版本号。
JUDGMENT_TRACKING_VERSION = "tw-judgment-tracking-v1"

#: 租约时长：running 超过这个时间没有被更新，视为上一个进程已死，可重做。
JUDGMENT_LEASE_SECONDS = 120


def judgment_bar_interval(horizon: str) -> str | None:
    """交易级别 → 该级别原生 K 线周期（lifecycle 的同一张表；未知返 None）。"""
    from app.services.trading_workspace.lifecycle import HORIZON_BAR_INTERVAL

    return HORIZON_BAR_INTERVAL.get(horizon)


def judgment_bar_duration_ms(interval: str) -> int:
    """K 线周期 → 毫秒（唯一出处 ``BAR_INTERVAL_DURATION_MS``，不从数据反推）。"""
    from app.services.trading_workspace.history_assembly import BAR_INTERVAL_DURATION_MS

    duration = BAR_INTERVAL_DURATION_MS.get(interval)
    if duration is None:
        raise PublicationIntegrityError(
            f"judgment bar interval {interval!r} has no registered duration"
        )
    return int(duration)


@dataclass(frozen=True, slots=True)
class JudgmentBar:
    """一根**已闭合**的所属级别 K 线（追踪判定的唯一价格证据）。

    ``closed_at`` 由调用方按 ``bar_interval`` 显式推导；追踪层不假设固定时长
    （虽然本版只接 24x7 crypto，日历口径仍由调用方拥有）。
    """

    open_ms: int
    open_at: datetime
    close_at: datetime
    high: Decimal
    low: Decimal
    close: Decimal
    source: str | None = None


@dataclass(frozen=True, slots=True)
class JudgmentConditions:
    """一条留存判断**冻结**的判定条件（从 tw_judgment 列解析而来）。

    ``entry_low`` / ``entry_high`` / ``stop`` / ``targets`` 缺失即 None / 空列表：
    追踪必须把"没冻结"当成"不能判定"，而不是当成宽松通过。
    """

    direction: str
    entry_low: Decimal | None
    entry_high: Decimal | None
    stop: Decimal | None
    targets: tuple[Decimal, ...]
    expiry_bars: int | None

    @property
    def has_trigger_zone(self) -> bool:
        return self.entry_low is not None and self.entry_high is not None

    @property
    def primary_target(self) -> Decimal | None:
        """最近的目标（已按方向近到远排序；不做二次解释）。"""
        return self.targets[0] if self.targets else None


def _judgment_parse_decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        parsed = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, AttributeError):
        return None
    return parsed if parsed.is_finite() else None


def judgment_conditions_from_row(row: Mapping[str, Any]) -> JudgmentConditions:
    """``tw_judgment`` 行 → 判定条件（坏 JSON 视为缺字段，不猜默认值）。

    ``trigger_json`` / ``invalidation_json`` 是升级前就有的列；``targets_json``
    是 J1 新增列，老行可能为 NULL —— 那就是「未冻结目标」，追踪不得据此判
    target_hit（unknown ≠ 未达到）。
    """
    trigger: Mapping[str, Any] = {}
    invalidation: Mapping[str, Any] = {}
    raw_trigger = row.get("trigger_json")
    if raw_trigger:
        try:
            parsed = json.loads(str(raw_trigger))
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, Mapping):
            trigger = parsed
    raw_invalidation = row.get("invalidation_json")
    if raw_invalidation:
        try:
            parsed = json.loads(str(raw_invalidation))
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, Mapping):
            invalidation = parsed
    targets: list[Decimal] = []
    raw_targets = row.get("targets_json")
    if raw_targets is not None and str(raw_targets).strip() != "":
        try:
            parsed_targets = json.loads(str(raw_targets))
        except (TypeError, ValueError):
            parsed_targets = None
        if isinstance(parsed_targets, (list, tuple)):
            for value in parsed_targets:
                parsed_value = _judgment_parse_decimal(value)
                if parsed_value is not None:
                    targets.append(parsed_value)
    else:
        # 升级前留存的行（``targets_json`` 为 NULL）只有 ``trigger_json.target``。
        # 这一列缺失不等于"确知没有目标"，所以按老口径回退到 trigger 里的单值；
        # 而**显式空列表** ``[]`` 才是"冻结时确知无目标"（不回退）。
        legacy_target = _judgment_parse_decimal(trigger.get("target"))
        if legacy_target is not None:
            targets.append(legacy_target)
    expiry_raw = row.get("expiry_bars")
    try:
        expiry_bars = None if expiry_raw is None else int(expiry_raw)
    except (TypeError, ValueError):
        expiry_bars = None
    return JudgmentConditions(
        direction=str(row.get("direction") or "").strip().lower(),
        entry_low=_judgment_parse_decimal(trigger.get("entry_zone_low")),
        entry_high=_judgment_parse_decimal(trigger.get("entry_zone_high")),
        stop=_judgment_parse_decimal(invalidation.get("protective_stop")),
        targets=tuple(targets),
        expiry_bars=expiry_bars,
    )


@dataclass(frozen=True, slots=True)
class JudgmentBarOutcome:
    """一根 K 线对一条判断的判定结果（**纯函数输出，不写库**）。

    ``kind=None`` 表示这根 K 线没有产生任何结论（等待中、区间未触及）。
    ``detail`` 是可审计的解释数据（含 ambiguity 的区间与两个价位）。
    """

    kind: str | None
    phase: str
    detail: dict[str, Any]

    @property
    def terminal(self) -> bool:
        return self.kind in JUDGMENT_TERMINAL_KINDS


def evaluate_judgment_bar(
    conditions: JudgmentConditions,
    bar: JudgmentBar,
    *,
    phase: str,
    bars_since_publish: int,
) -> JudgmentBarOutcome:
    """一根已闭合 K 线 + 冻结条件 → 追踪结论（纯函数，可单测、可重放）。

    判定顺序与理由（顺序本身是口径的一部分，改它必须升版本）：

    1. **歧义优先**：同一根内止损与目标都被触及时先判 ``path_ambiguous``。
       不因为"目标是我们的希望"就先记 target_hit，也不因为"保守"就记 stop_hit。
    2. 已触发阶段：止损 → ``stop_hit``；目标 → ``target_hit``；观察窗口用尽
       → ``observation_exhausted``。
    3. 等待阶段：入场区间被**整根 K 线**触及（不是收盘价进入）→ ``triggered``；
       保护边界在触发前被触及 → ``invalidated``（与 setups 的"候选保护边界"
       同义：入场前被打掉即候选终止）。
    4. 等待窗口用尽仍未见区间 → ``expired_no_trigger``。

    long/short 的镜像关系逐项显式写出，不做"取负号"式的隐式镜像：方向写错
    一次就是全部判断的结局反了。

    缺条件时如实不判定：没有入场区就永远无法确认触发（返回 kind=None 并让
    调用方把 tracking 标成 paused / 继续保持 pending）；没有止损就不判
    invalidated/stop_hit；没有目标就不判 target_hit。
    """
    direction = conditions.direction
    if direction not in {_JUDGMENT_LONG, _JUDGMENT_SHORT}:
        return JudgmentBarOutcome(
            kind=None,
            phase=phase,
            detail={"reason": "direction_unknown", "direction": direction or None},
        )
    is_long = direction == _JUDGMENT_LONG
    stop = conditions.stop
    target = conditions.primary_target
    entry_low = conditions.entry_low
    entry_high = conditions.entry_high
    high, low = bar.high, bar.low
    if high < low:
        raise PublicationIntegrityError(f"bar {bar.open_ms}: high {high} < low {low}")

    ambiguous_interval = {
        "bar_open_at": bar.open_at.isoformat(),
        "bar_close_at": bar.close_at.isoformat(),
        "bar_open_ms": bar.open_ms,
        "bar_high": str(high),
        "bar_low": str(low),
    }

    # 0) 等待阶段但没有冻结入场区：触发永远不可确认。如实说"条件不全"，
    #    不能因为"价格后来涨了"就记 target_hit（那是没有仓位的收益幻想），
    #    也不能按期限记 expired（我们并不知道它有没有触发过）。
    if phase != JUDGMENT_PHASE_TRIGGERED and not conditions.has_trigger_zone:
        return JudgmentBarOutcome(
            kind=None,
            phase=JUDGMENT_PHASE_WATCHING,
            detail={
                **ambiguous_interval,
                "reason": "entry_zone_not_frozen",
                "note": "冻结时没有入场区，触发过程不可判定；保持未知，不猜结局。",
            },
        )

    # 1) 歧义优先：同根内止损与目标同时可达 ⇒ 顺序不可知。
    if stop is not None and target is not None:
        stop_touched = (low <= stop) if is_long else (high >= stop)
        target_touched = (high >= target) if is_long else (low <= target)
        if stop_touched and target_touched:
            return JudgmentBarOutcome(
                kind=JUDGMENT_KIND_PATH_AMBIGUOUS,
                phase=JUDGMENT_PHASE_TERMINAL,
                detail={
                    **ambiguous_interval,
                    "reason": "stop_and_target_in_same_bar",
                    "stop": str(stop),
                    "target": str(target),
                    "direction": direction,
                    "note": (
                        "同一根 K 线的最高/最低同时跨过止损与目标；本版没有更低周期"
                        "数据，拒绝挑有利路径。"
                    ),
                },
            )

    if phase == JUDGMENT_PHASE_TRIGGERED:
        # 2) 已触发：止损先于目标（先判风险，唯一确定的顺序）。
        if stop is not None and ((low <= stop) if is_long else (high >= stop)):
            return JudgmentBarOutcome(
                kind=JUDGMENT_KIND_STOP_HIT,
                phase=JUDGMENT_PHASE_TERMINAL,
                detail={**ambiguous_interval, "stop": str(stop), "direction": direction},
            )
        if target is not None and ((high >= target) if is_long else (low <= target)):
            return JudgmentBarOutcome(
                kind=JUDGMENT_KIND_TARGET_HIT,
                phase=JUDGMENT_PHASE_TERMINAL,
                detail={**ambiguous_interval, "target": str(target), "direction": direction},
            )
        expiry_bars = conditions.expiry_bars
        if expiry_bars is not None and bars_since_publish >= expiry_bars:
            return JudgmentBarOutcome(
                kind=JUDGMENT_KIND_OBSERVATION_EXHAUSTED,
                phase=JUDGMENT_PHASE_TERMINAL,
                detail={
                    **ambiguous_interval,
                    "expiry_bars": expiry_bars,
                    "bars_since_publish": bars_since_publish,
                },
            )
        return JudgmentBarOutcome(kind=None, phase=JUDGMENT_PHASE_TRIGGERED, detail={})

    # 3) 等待阶段：入场前保护边界被触及 ⇒ 候选失效（与 setups 同义）。
    if stop is not None and ((low <= stop) if is_long else (high >= stop)):
        return JudgmentBarOutcome(
            kind=JUDGMENT_KIND_INVALIDATED,
            phase=JUDGMENT_PHASE_TERMINAL,
            detail={**ambiguous_interval, "stop": str(stop), "direction": direction},
        )
    if conditions.has_trigger_zone:
        triggered = (
            (low <= entry_high and high >= entry_low)  # 区间被这根 K 线整根穿过/包含
            if is_long
            else (high >= entry_low and low <= entry_high)
        )
        if triggered:
            # 触发当根**只**记 triggered：同一根是否同时打到止损/目标是下一根
            # 才可判的顺序问题（本根内 entry→stop 与 entry→target 都可能）。
            return JudgmentBarOutcome(
                kind=JUDGMENT_KIND_TRIGGERED,
                phase=JUDGMENT_PHASE_TRIGGERED,
                detail={
                    **ambiguous_interval,
                    "entry_zone_low": None if entry_low is None else str(entry_low),
                    "entry_zone_high": None if entry_high is None else str(entry_high),
                    "direction": direction,
                },
            )
    expiry_bars = conditions.expiry_bars
    if expiry_bars is not None and bars_since_publish >= expiry_bars:
        return JudgmentBarOutcome(
            kind=JUDGMENT_KIND_EXPIRED_NO_TRIGGER,
            phase=JUDGMENT_PHASE_TERMINAL,
            detail={
                **ambiguous_interval,
                "expiry_bars": expiry_bars,
                "bars_since_publish": bars_since_publish,
                "reason": "expired_without_entry_zone_touch",
            },
        )
    return JudgmentBarOutcome(kind=None, phase=JUDGMENT_PHASE_WATCHING, detail={})


class JudgmentTracker:
    """J1 后台追踪存储：读已闭合 K 线 → 追加结果事实 → 推进游标。

    写路径全部走 :meth:`PublicationStore._write`（单写者门）。读取（``events`` /
    ``tracking``）走普通只读 session，**不写库**——GET 不能推进状态。

    幂等三重保障：

    1. 数据库：``tw_judgment_event`` 的 ``UNIQUE (judgment_id, bar_open_ms)``；
    2. 游标：只处理 ``bar_open_ms > cursor_bar_open_ms`` 的 K 线；
    3. 代码：``INSERT OR IGNORE`` + 只在插入成功时推进游标。
    """

    def __init__(self, store: PublicationStore) -> None:
        self._store = store

    @property
    def database(self) -> Any:
        return self._store.database

    async def ensure_schema(self) -> None:
        await self._store.ensure_schema()

    # -- 只读 -------------------------------------------------------------

    async def tracking(self, judgment_id: str) -> dict[str, Any] | None:
        async with self.database.session() as session:
            row = (
                (
                    await session.execute(
                        text("SELECT * FROM tw_judgment_tracking WHERE judgment_id = :jid"),
                        {"jid": judgment_id},
                    )
                )
                .mappings()
                .first()
            )
        return None if row is None else dict(row)

    async def events(self, judgment_id: str) -> list[dict[str, Any]]:
        """一条判断的全部结果事实（按 K 线时间升序；append-only）。"""
        async with self.database.session() as session:
            rows = (
                (
                    await session.execute(
                        text(
                            "SELECT * FROM tw_judgment_event WHERE judgment_id = :jid "
                            "ORDER BY COALESCE(bar_open_ms, 0), observed_at"
                        ),
                        {"jid": judgment_id},
                    )
                )
                .mappings()
                .all()
            )
        return [dict(row) for row in rows]

    async def events_for_opportunity(
        self, *, opportunity_id: str, instrument_id: str, horizon: str
    ) -> list[dict[str, Any]]:
        async with self.database.session() as session:
            rows = (
                (
                    await session.execute(
                        text(
                            "SELECT * FROM tw_judgment_event WHERE opportunity_id = :oid "
                            "AND instrument_id = :iid AND horizon = :hz "
                            "ORDER BY COALESCE(bar_open_ms, 0), observed_at"
                        ),
                        {"oid": opportunity_id, "iid": instrument_id, "hz": horizon},
                    )
                )
                .mappings()
                .all()
            )
        return [dict(row) for row in rows]

    async def pending_rows(
        self, *, limit: int = 200, after_id: str | None = None
    ) -> list[dict[str, Any]]:
        """需要推进的游标行（pending/idle）+ 对应冻结判断条件。"""
        async with self.database.session() as session:
            rows = (
                (
                    await session.execute(
                        text(
                            "SELECT t.*, j.trigger_json, j.invalidation_json, "
                            "j.targets_json, j.expiry_bars AS judgment_expiry_bars, "
                            "j.direction AS judgment_direction, j.as_of AS judgment_as_of "
                            "FROM tw_judgment_tracking t "
                            "JOIN tw_judgment j ON j.judgment_id = t.judgment_id "
                            "WHERE t.status IN ('pending', 'idle') "
                            "AND t.judgment_id > :after_id "
                            "ORDER BY t.judgment_id LIMIT :limit"
                        ),
                        {"limit": int(limit), "after_id": after_id or ""},
                    )
                )
                .mappings()
                .all()
            )
        return [dict(row) for row in rows]

    # -- 写路径 -----------------------------------------------------------

    async def recover_interrupted(self) -> int:
        """启动补偿：把上次进程遗留的 running 退回可重做状态。

        与 ``WorkspaceRefreshService.recover_interrupted`` 同一思路但**不同语义**：
        刷新任务在重启后无法续算（计算闭包丢了），所以判 failed；追踪可以重做
        （判定是 K 线的纯函数），所以退回 ``resume_status`` 而不是失败——重做是
        幂等的，已写过的事实靠唯一键挡住，不会双记。
        """
        await self.ensure_schema()

        async def work(session: Any) -> int:
            now = _utc_now_iso()
            result = await session.execute(
                text(
                    "UPDATE tw_judgment_tracking SET status = COALESCE(resume_status, 'idle'), "
                    "resume_status = NULL, lease_until = NULL, updated_at = :now "
                    "WHERE status = 'running'"
                ),
                {"now": now},
            )
            return int(result.rowcount or 0)

        return int(await self._store._write(work))

    async def ensure_tracking_rows(self) -> int:
        """老库补偿：给已留存的判断补游标行（升级前 tw_judgment 没有游标）。

        幂等（``INSERT OR IGNORE``），不改既有游标，不碰已终结的追踪。
        """
        await self.ensure_schema()

        async def work(session: Any) -> int:
            now = _utc_now_iso()
            result = await session.execute(
                text(
                    "INSERT OR IGNORE INTO tw_judgment_tracking ("
                    "judgment_id, opportunity_id, instrument_id, horizon, status, phase, "
                    "bars_processed, bar_interval, expiry_bars, expiry_rule, expires_at, "
                    "updated_at) SELECT j.judgment_id, j.opportunity_id, j.instrument_id, "
                    "j.horizon, 'pending', 'watching', 0, NULL, j.expiry_bars, "
                    "j.expiry_rule, j.expires_at, :now FROM tw_judgment j "
                    "WHERE NOT EXISTS (SELECT 1 FROM tw_judgment_tracking t "
                    "WHERE t.judgment_id = j.judgment_id)"
                ),
                {"now": now},
            )
            return int(result.rowcount or 0)

        return int(await self._store._write(work))

    async def track_judgment(
        self,
        judgment_id: str,
        bars: Sequence[JudgmentBar],
        *,
        price_source: str | None = None,
    ) -> dict[str, Any]:
        """推进一条判断：逐根回放 ``bars``（必须已闭合、按开盘时间升序）。

        返回本轮摘要 ``{judgment_id, applied_bars, events, phase, terminal_kind}``。
        重复调用（同一批 K 线）不新增事实：游标已到最新时直接返回
        ``applied_bars=0``。
        """
        await self.ensure_schema()

        async def work(session: Any) -> dict[str, Any]:
            row = (
                (
                    await session.execute(
                        text(
                            "SELECT t.*, j.trigger_json, j.invalidation_json, "
                            "j.targets_json, j.direction AS judgment_direction, "
                            "j.expiry_bars AS judgment_expiry_bars, "
                            "j.as_of AS judgment_as_of "
                            "FROM tw_judgment_tracking t "
                            "JOIN tw_judgment j ON j.judgment_id = t.judgment_id "
                            "WHERE t.judgment_id = :jid"
                        ),
                        {"jid": judgment_id},
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise PublicationIntegrityError(f"no tracking row for judgment {judgment_id!r}")
            cursor_ms = row["cursor_bar_open_ms"]
            cursor_ms = None if cursor_ms is None else int(cursor_ms)
            phase = str(row["phase"] or JUDGMENT_PHASE_WATCHING)
            bars_processed = int(row["bars_processed"] or 0)
            if phase == JUDGMENT_PHASE_TERMINAL:
                return {
                    "judgment_id": judgment_id,
                    "applied_bars": 0,
                    "events": [],
                    "phase": phase,
                    "terminal_kind": row["terminal_kind"],
                }
            conditions = judgment_conditions_from_row(
                {
                    "trigger_json": row["trigger_json"],
                    "invalidation_json": row["invalidation_json"],
                    "targets_json": row["targets_json"],
                    "direction": row["judgment_direction"],
                    "expiry_bars": row["judgment_expiry_bars"],
                }
            )
            # 不可追踪的判断（没有入场区，或方向不是 long/short）：触发过程
            # 永远无法确认。标 paused 并停止继续扫描，而不是每轮重读同一批
            # K 线、反复改写游标——那是"看起来在追踪，其实永远没有结论"。
            # paused 明确表示"缺可判定输入"，与"还在等"（idle）不同。
            if not conditions.has_trigger_zone or conditions.direction not in {
                _JUDGMENT_LONG,
                _JUDGMENT_SHORT,
            }:
                await session.execute(
                    text(
                        "UPDATE tw_judgment_tracking SET status = 'paused', "
                        "resume_status = NULL, lease_until = NULL, "
                        "last_checked_at = :now, updated_at = :now WHERE judgment_id = :jid"
                    ),
                    {"now": _utc_now_iso(), "jid": judgment_id},
                )
                return {
                    "judgment_id": judgment_id,
                    "applied_bars": 0,
                    "events": [],
                    "phase": phase,
                    "terminal_kind": row["terminal_kind"],
                    "paused_reason": (
                        "entry_zone_not_frozen"
                        if not conditions.has_trigger_zone
                        else "direction_unknown"
                    ),
                }
            # 发布时刻之前/等于的 K 线不是"后续行情"：即使之前没有游标也不回放，
            # 否则会把判断自己看到的那根当成事后证据。
            new_events: list[dict[str, Any]] = []
            applied = 0
            terminal_kind = row["terminal_kind"]
            # 2026-11-22（T05 真实样本追踪发现）：**已终态的 episode 不再接受任何
            # 价格证据**（lifecycle 合同原文）。此前只有"写 running"那一步被
            # ``phase != TERMINAL`` 挡住，而**推进循环在守卫之外**——于是已
            # ``stop_hit`` 的样本重启后又被推进到 ``invalidated``，终态被覆盖。
            # 实测：terminal_kind 从 stop_hit 变成 invalidated，bars_processed 83→84。
            if phase == JUDGMENT_PHASE_TERMINAL:
                return {
                    "judgment_id": judgment_id,
                    "applied_bars": 0,
                    "events": [],
                    "phase": phase,
                    "terminal_kind": terminal_kind,
                    "paused_reason": "terminal_state_no_revival",
                }
            published_as_of = (
                _parse_iso(str(row["judgment_as_of"])) if row.get("judgment_as_of") else None
            )
            lease_until = _parse_iso(_utc_now_iso()) + timedelta(seconds=JUDGMENT_LEASE_SECONDS)
            if phase != JUDGMENT_PHASE_TERMINAL and row["status"] in {"pending", "idle"}:
                # 先落 running + 租约：进程在推进中途被杀时，启动补偿能识别这段
                # 未完成工作（重做幂等，不会双记）。``resume_status`` 记的是**被
                # 打断前的状态**（idle/pending），phase 列独立保存，不丢。
                await session.execute(
                    text(
                        "UPDATE tw_judgment_tracking SET status = 'running', "
                        "resume_status = :resume, "
                        "lease_until = :lease, updated_at = :now WHERE judgment_id = :jid"
                    ),
                    {
                        "resume": str(row["status"]),
                        "lease": lease_until.isoformat(),
                        "now": _utc_now_iso(),
                        "jid": judgment_id,
                    },
                )
            for bar in bars:
                if published_as_of is not None and bar.close_at <= published_as_of:
                    continue
                if cursor_ms is not None and bar.open_ms <= cursor_ms:
                    continue
                applied += 1
                # 期限只数**发布之后**走过的已闭合 K 线：``bars_processed`` 只在
                # 通过 published_as_of 过滤后自增，与 lifecycle 的「创建当根不计入
                # 等待时钟」口径一致（当根 close_at <= as_of 已被跳过）。
                bars_processed += 1
                outcome = evaluate_judgment_bar(
                    conditions,
                    bar,
                    phase=phase,
                    bars_since_publish=bars_processed,
                )
                cursor_ms = bar.open_ms
                if outcome.kind is None:
                    continue
                event_id = f"twjdev_{judgment_id}#{bar.open_ms}"
                result = await session.execute(
                    text(
                        "INSERT OR IGNORE INTO tw_judgment_event ("
                        "event_id, judgment_id, opportunity_id, instrument_id, horizon, "
                        "kind, bar_open_at, bar_open_ms, bar_close_at, bar_high_text, "
                        "bar_low_text, bar_close_text, price_source, detail_json, "
                        "rule_version, observed_at) VALUES ("
                        ":event_id, :judgment_id, :opportunity_id, :instrument_id, :horizon, "
                        ":kind, :bar_open_at, :bar_open_ms, :bar_close_at, :bar_high_text, "
                        ":bar_low_text, :bar_close_text, :price_source, :detail_json, "
                        ":rule_version, :observed_at)"
                    ),
                    {
                        "event_id": event_id,
                        "judgment_id": judgment_id,
                        "opportunity_id": str(row["opportunity_id"]),
                        "instrument_id": str(row["instrument_id"]),
                        "horizon": str(row["horizon"]),
                        "kind": outcome.kind,
                        "bar_open_at": bar.open_at.isoformat(),
                        "bar_open_ms": bar.open_ms,
                        "bar_close_at": bar.close_at.isoformat(),
                        "bar_high_text": str(bar.high),
                        "bar_low_text": str(bar.low),
                        "bar_close_text": str(bar.close),
                        "price_source": price_source or bar.source,
                        "detail_json": _canonical_json(outcome.detail),
                        "rule_version": JUDGMENT_TRACKING_VERSION,
                        "observed_at": _utc_now_iso(),
                    },
                )
                if int(result.rowcount or 0):
                    new_events.append(
                        {
                            "event_id": event_id,
                            "kind": outcome.kind,
                            "bar_open_at": bar.open_at.isoformat(),
                            "detail": outcome.detail,
                        }
                    )
                if outcome.terminal:
                    phase = JUDGMENT_PHASE_TERMINAL
                    terminal_kind = outcome.kind
                    break
                phase = outcome.phase
            # 游标 + 状态：只在**提交成功**后可见（同一写事务）。
            terminal = phase == JUDGMENT_PHASE_TERMINAL
            await session.execute(
                text(
                    "UPDATE tw_judgment_tracking SET status = :status, phase = :phase, "
                    "resume_status = NULL, terminal_kind = :terminal_kind, "
                    "terminal_at = :terminal_at, outcome_kind = :terminal_kind, "
                    "cursor_bar_open_ms = :cursor_ms, bars_processed = :bars_processed, "
                    "price_source = COALESCE(:price_source, price_source), "
                    "lease_until = NULL, last_checked_at = :now, updated_at = :now "
                    "WHERE judgment_id = :jid"
                ),
                {
                    "status": JUDGMENT_STATUS_TERMINAL if terminal else JUDGMENT_STATUS_IDLE,
                    "phase": phase,
                    "terminal_kind": terminal_kind,
                    "terminal_at": _utc_now_iso() if terminal else row["terminal_at"],
                    "cursor_ms": cursor_ms,
                    "bars_processed": bars_processed,
                    "price_source": price_source,
                    "now": _utc_now_iso(),
                    "jid": judgment_id,
                },
            )
            return {
                "judgment_id": judgment_id,
                "applied_bars": applied,
                "events": new_events,
                "phase": phase,
                "terminal_kind": terminal_kind,
            }

        return dict(await self._store._write(work))


# ---------------------------------------------------------------------------
# 刷新任务（G-S01 去重 + 持久化回执）与 LKG 投影（G-S03）
# ---------------------------------------------------------------------------


class WorkspaceRefreshService:
    """去重刷新任务 + LKG 投影。

    进程内 ``asyncio.Lock`` 串行化"抢占/落回执"，数据库 partial unique index 是
    跨进程兜底。任务本身跑在进程内的 ``asyncio.Task`` 上——这是本模块唯一刻意
    不落库的状态。
    """

    def __init__(
        self,
        *,
        store: PublicationStore | None = None,
        database: Any | None = None,
        retry_attempts: int = WRITE_RETRY_ATTEMPTS,
        retry_delay_seconds: float = WRITE_RETRY_BASE_DELAY_SECONDS,
        fault_injector: Callable[[str], None] | None = None,
    ) -> None:
        self.store = store or PublicationStore(
            database=database,
            retry_attempts=retry_attempts,
            retry_delay_seconds=retry_delay_seconds,
            fault_injector=fault_injector,
        )
        self._jobs_lock = asyncio.Lock()
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self.stats: dict[str, int] = {
            "requests": 0,
            "joined_requests": 0,
            "claimed_jobs": 0,
            "completed_jobs": 0,
            "failed_jobs": 0,
        }

    @property
    def database(self) -> Any:
        return self.store.database

    async def ensure_schema(self) -> None:
        await self.store.ensure_schema()

    # -- 回执读写 ---------------------------------------------------------

    async def receipt(self, job_id: str, *, wait_ms: int = 0) -> WorkspaceRefreshReceipt | None:
        # Wait outside the database session. A disconnected reader or timeout
        # must never cancel the publisher. Only its persisted receipt is evidence.
        task = self._tasks.get(job_id) if wait_ms > 0 else None
        if task is not None:
            await asyncio.wait({task}, timeout=min(wait_ms, 1500) / 1000)
        async with self.database.session() as session:
            row = (
                (
                    await session.execute(
                        text(f"SELECT {_COLUMNS} FROM tw_refresh_job WHERE job_id = :job_id"),
                        {"job_id": job_id},
                    )
                )
                .mappings()
                .first()
            )
        return None if row is None else self._receipt_from_row(row)

    @staticmethod
    def _receipt_from_row(row: Mapping[str, Any]) -> WorkspaceRefreshReceipt:
        try:
            raw_dependencies = json.loads(str(row["dependencies_json"] or "[]"))
        except (TypeError, ValueError):
            raw_dependencies = []
        dependencies = tuple(
            DependencyStatus(
                name=str(item["name"]),
                ok=bool(item["ok"]),
                error_code=item.get("error_code"),
            )
            for item in raw_dependencies
        )
        return WorkspaceRefreshReceipt(
            job_id=str(row["job_id"]),
            dedupe_key=str(row["dedupe_key"]),
            view_key=str(row["view_key"]),
            status=str(row["status"]),
            phase=str(row["phase"]),
            progress=int(row["progress"]),
            input_version=str(row["input_version"]),
            input_sequence=int(row["input_sequence"]),
            snapshot_id=None if row["snapshot_id"] is None else str(row["snapshot_id"]),
            error_code=None if row["error_code"] is None else str(row["error_code"]),
            error=None if row["error"] is None else str(row["error"]),
            dependencies=dependencies,
            created_at=None if row["created_at"] is None else str(row["created_at"]),
            started_at=None if row["started_at"] is None else str(row["started_at"]),
            completed_at=None if row["completed_at"] is None else str(row["completed_at"]),
        )

    async def recover_interrupted(self) -> int:
        """把上次进程遗留的 queued/running 判成失败（发布头保持不动）。"""
        await self.ensure_schema()

        async def work(session: Any) -> int:
            result = await session.execute(
                text(
                    "UPDATE tw_refresh_job SET status = 'failed', phase = 'interrupted', "
                    "error_code = :code, error = :message, completed_at = :now, "
                    "updated_at = :now WHERE status IN ('queued', 'running')"
                ),
                {
                    "code": FailureCode.INTERRUPTED.value,
                    "message": "应用重启，刷新任务已中断",
                    "now": _utc_now_iso(),
                },
            )
            return int(result.rowcount or 0)

        return int(await self.store._write(work))

    # -- 入队（G-S01 去重） ----------------------------------------------

    async def request(
        self,
        scope: RefreshScope,
        compute: Callable[[], Awaitable[Any]],
        *,
        resume_job_id: str | None = None,
    ) -> WorkspaceRefreshReceipt:
        """返回回执（立即返回）；同 dedupe key 的活动任务只有 1 个。

        ``resume_job_id`` 用于"终态回执迟到"：调用方拿到的回执已经是终态时，
        再次请求必须返回**同一个**任务，不得新建任务。
        """
        await self.ensure_schema()
        self.stats["requests"] += 1
        if resume_job_id is not None:
            existing = await self.receipt(resume_job_id)
            if existing is not None and existing.is_terminal:
                self.stats["joined_requests"] += 1
                return replace(existing, joined=True)
        async with self._jobs_lock:
            active = await self._active_receipt(scope.dedupe_key)
            if active is not None:
                self.stats["joined_requests"] += 1
                return replace(active, joined=True)
            receipt, claimed = await self._claim(scope)
            if not claimed:
                # 另一进程（或未来多写者）抢到了同一 dedupe key：绝不在这里再起
                # 一份计算，只把它当作已有任务回执返回。
                self.stats["joined_requests"] += 1
                return replace(receipt, joined=True)
            self.stats["claimed_jobs"] += 1
        task = asyncio.create_task(
            self._run_job(scope, receipt.job_id, compute),
            name=f"trading-workspace-refresh:{scope.view_key}:{receipt.job_id[:8]}",
        )
        self._tasks[receipt.job_id] = task
        task.add_done_callback(lambda _task, job_id=receipt.job_id: self._tasks.pop(job_id, None))
        return receipt

    async def _active_receipt(self, dedupe_key: str) -> WorkspaceRefreshReceipt | None:
        async with self.database.session() as session:
            row = (
                (
                    await session.execute(
                        text(
                            f"SELECT {_COLUMNS} FROM tw_refresh_job "
                            "WHERE dedupe_key = :dedupe_key "
                            "AND status IN ('queued', 'running') ORDER BY created_at LIMIT 1"
                        ),
                        {"dedupe_key": dedupe_key},
                    )
                )
                .mappings()
                .first()
            )
        return None if row is None else self._receipt_from_row(row)

    async def _claim(self, scope: RefreshScope) -> tuple[WorkspaceRefreshReceipt, bool]:
        """尝试占用 dedupe key。

        返回 ``(receipt, claimed)``：``claimed=False`` 表示数据库里已存在同一
        dedupe key 的活动任务（并发抢占或另一个进程），调用方**不得**再起计算。
        """
        job_id = f"twjob_{uuid4().hex}"
        now = _utc_now_iso()

        async def work(session: Any) -> tuple[WorkspaceRefreshReceipt, bool]:
            inserted = await session.execute(
                text(
                    "INSERT OR IGNORE INTO tw_refresh_job ("
                    "job_id, dedupe_key, view_key, status, phase, progress, input_version, "
                    "input_sequence, snapshot_id, error_code, error, dependencies_json, "
                    "created_at, started_at, completed_at, updated_at) VALUES ("
                    ":job_id, :dedupe_key, :view_key, 'queued', 'queued', 0, :input_version, "
                    ":input_sequence, NULL, NULL, NULL, '[]', :now, NULL, NULL, :now)"
                ),
                {
                    "job_id": job_id,
                    "dedupe_key": scope.dedupe_key,
                    "view_key": scope.view_key,
                    "input_version": scope.input_version,
                    "input_sequence": scope.input_sequence,
                    "now": now,
                },
            )
            claimed = bool(inserted.rowcount)
            # 若并发者（或多进程）抢先占用同一 dedupe key，以数据库里的活动任务为准。
            row = (
                (
                    await session.execute(
                        text(
                            f"SELECT {_COLUMNS} FROM tw_refresh_job "
                            "WHERE dedupe_key = :dedupe_key "
                            "AND status IN ('queued', 'running') ORDER BY created_at LIMIT 1"
                        ),
                        {"dedupe_key": scope.dedupe_key},
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise PublicationError("failed to claim a refresh job for the dedupe key")
            receipt = self._receipt_from_row(row)
            # INSERT OR IGNORE 被忽略时 rowcount=0，但可能抢到的是别人刚写的行。
            if claimed and receipt.job_id != job_id:
                claimed = False
            return receipt, claimed

        return await self.store._write(work)

    # -- 任务执行 ---------------------------------------------------------

    async def _run_job(
        self,
        scope: RefreshScope,
        job_id: str,
        compute: Callable[[], Awaitable[Any]],
    ) -> None:
        try:
            started = await self._transition(job_id, status=JobStatus.RUNNING, phase="computing")
            if not started:
                # 任务已被别的执行者推进到终态（迟到回执/被抢占）：不得再发布，
                # 否则会覆盖更新的头。
                logger.info("refresh job %s is already terminal; skipping compute", job_id)
                return
            # 抓源/计算不得占写门（AGENTS §九.4 / T1）。
            _assert_no_ambient_writer(self.database)
            computed = await compute()
            if not isinstance(computed, ComputedWorkspace):
                computed = ComputedWorkspace(computed, scope.input_version, scope.input_sequence)
            draft = build_publication_draft(
                computed.result,
                input_version=computed.input_version,
                input_sequence=computed.input_sequence,
            )
            if computed.validate_inputs is None:
                outcome = await self.store.publish(draft, view_key=scope.view_key)
            else:
                outcome = await self.store.publish(
                    draft, view_key=scope.view_key, validate_inputs=computed.validate_inputs
                )
            await self._transition(
                job_id,
                status=JobStatus.SUCCESS,
                phase="completed",
                progress=100,
                snapshot_id=outcome.snapshot_id,
                input_version=computed.input_version,
                input_sequence=computed.input_sequence,
            )
            self.stats["completed_jobs"] += 1
        except asyncio.CancelledError:
            await self._fail_quietly(job_id, FailureCode.CANCELLED, "刷新任务已取消")
            raise
        except StalePublication as exc:
            # 晚响应：头保持更新版本，任务如实失败。
            await self._fail_quietly(job_id, FailureCode.LATE_RESPONSE, str(exc))
        except RefreshFailure as exc:
            await self._fail_quietly(job_id, exc.code, exc.message, dependencies=exc.dependencies)
        except PublicationIntegrityError as exc:
            await self._fail_quietly(job_id, FailureCode.PUBLICATION_MISMATCH, str(exc))
        except WriteContention as exc:
            await self._fail_quietly(job_id, FailureCode.WRITE_CONTENTION, str(exc))
        except Exception as exc:  # noqa: BLE001 — 任务失败必须落到回执，不能悬空
            # 装配层业务拒绝（缺身份/不可核验接收时刻/混源/无行情）：透出稳定
            # reason code，前端按缺口渲染，不冒充内部错误。
            from app.services.trading_workspace.history_assembly import HistoryAssemblyError

            if isinstance(exc, HistoryAssemblyError):
                await self._fail_quietly(job_id, exc.code, exc.detail or exc.code)
            else:
                await self._fail_quietly(job_id, FailureCode.INTERNAL_ERROR, str(exc))

    async def _fail_quietly(
        self,
        job_id: str,
        code: FailureCode | str,
        message: str,
        *,
        dependencies: Sequence[DependencyStatus] = (),
    ) -> None:
        code_value = code.value if isinstance(code, FailureCode) else str(code)
        try:
            await self._transition(
                job_id,
                status=JobStatus.FAILED,
                phase="failed",
                error_code=code_value,
                error=message,
                dependencies=dependencies,
            )
            self.stats["failed_jobs"] += 1
        except Exception:  # noqa: BLE001 — 数据库关闭期间不得掩盖原始失败
            logger.warning("trading workspace refresh receipt could not be marked failed")

    async def _transition(
        self,
        job_id: str,
        *,
        status: JobStatus,
        phase: str,
        progress: int | None = None,
        snapshot_id: str | None = None,
        input_version: str | None = None,
        input_sequence: int | None = None,
        error_code: str | None = None,
        error: str | None = None,
        dependencies: Sequence[DependencyStatus] = (),
    ) -> bool:
        """状态推进。设为终态的行不再接受任何更新（迟到回执不得复活任务）。

        返回 ``True`` 表示本次推进真的生效；``False`` 表示任务已是终态。
        """
        if isinstance(progress, bool) or (progress is not None and not 0 <= progress <= 100):
            raise ValueError("task progress must be an int in 0..100")
        if not phase or len(phase) > MAX_PHASE_LENGTH:
            raise ValueError("invalid refresh phase")
        now = _utc_now_iso()
        terminal = status in {JobStatus.SUCCESS, JobStatus.FAILED}
        # 只有真正开始执行的推进才写 started_at；queued → failed 不应伪造开始时间。
        started_at = now if status is JobStatus.RUNNING else None
        dependencies_json = _canonical_json([item.as_dict() for item in dependencies])

        async def work(session: Any) -> int:
            result = await session.execute(
                text(
                    "UPDATE tw_refresh_job SET status = :status, phase = :phase, "
                    "progress = CASE WHEN :progress IS NULL THEN progress ELSE :progress END, "
                    "snapshot_id = COALESCE(:snapshot_id, snapshot_id), "
                    # The dedupe key retains the request identity; a successful
                    # receipt identifies the archive actually computed/published.
                    "input_version = COALESCE(:input_version, input_version), "
                    "input_sequence = COALESCE(:input_sequence, input_sequence), "
                    "error_code = COALESCE(:error_code, error_code), "
                    "error = COALESCE(:error, error), "
                    "dependencies_json = CASE WHEN :set_dependencies = 1 "
                    "THEN :dependencies_json ELSE dependencies_json END, "
                    "started_at = COALESCE(started_at, :started_at), "
                    "completed_at = COALESCE(:completed_at, completed_at), "
                    "updated_at = :now "
                    "WHERE job_id = :job_id AND status IN ('queued', 'running')"
                ),
                {
                    "job_id": job_id,
                    "status": status.value,
                    "phase": phase,
                    "progress": progress,
                    "snapshot_id": snapshot_id,
                    "input_version": input_version,
                    "input_sequence": input_sequence,
                    "error_code": error_code,
                    "error": error,
                    "set_dependencies": 1 if dependencies else 0,
                    "dependencies_json": dependencies_json,
                    "started_at": started_at,
                    "completed_at": now if terminal else None,
                    "now": now,
                },
            )
            return int(result.rowcount or 0)

        rowcount = int(await self.store._write(work))
        if rowcount == 0:
            # 迟到回执：任务已是终态，忽略本次推进，也不新建任务。
            logger.info("late refresh receipt ignored for terminal job %s", job_id)
            return False
        return True

    async def await_job(
        self, job_id: str, *, timeout_seconds: float = 10.0
    ) -> WorkspaceRefreshReceipt:
        task = self._tasks.get(job_id)
        if task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout_seconds)
            except TimeoutError:
                pass
        receipt = await self.receipt(job_id)
        if receipt is None:
            raise PublicationError(f"unknown refresh job {job_id!r}")
        return receipt

    async def shutdown(self) -> None:
        """取消仍在跑的任务（进程退出前调用），不留下孤儿 task。"""
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()

    # -- G-S03：LKG 投影 --------------------------------------------------

    async def served_view_for(
        self, job_id: str, *, refresh_receipt: WorkspaceRefreshReceipt | None = None
    ) -> ServedWorkspaceView:
        """按任务回执 + 可核验发布头给出对外视图。

        - 任务成功：必须读到回执声明的 ``input_version`` / ``snapshot_id``；
          读不到就是 ``publication_mismatch``（不得把旧版本当成功）。
        - 任务失败：保留可核验 LKG 的市场态原文，系统态标 stale/unavailable。
        """
        receipt = refresh_receipt or await self.receipt(job_id)
        if receipt is None:
            raise PublicationError(f"unknown refresh job {job_id!r}")
        record: PublishedRecord | None
        integrity_error: str | None = None
        try:
            record = await self.store.read_published(receipt.view_key)
        except PublicationIntegrityError as exc:
            record = None
            integrity_error = str(exc)

        if receipt.status == JobStatus.SUCCESS.value:
            if record is None or integrity_error is not None:
                return self._no_lkg_view(
                    receipt,
                    code=FailureCode.PUBLICATION_MISMATCH.value,
                    message=integrity_error or "no published head after a successful refresh",
                )
            if (
                record.input_version != receipt.input_version
                or record.snapshot_id != receipt.snapshot_id
            ):
                return self._lkg_view(
                    receipt,
                    record,
                    state=SystemState.STALE,
                    code=FailureCode.PUBLICATION_MISMATCH.value,
                    message=(
                        "consumer re-read a different publication than the refresh produced "
                        f"(expected {receipt.snapshot_id}/{receipt.input_version}, "
                        f"got {record.snapshot_id}/{record.input_version})"
                    ),
                )
            return ServedWorkspaceView(
                view_key=receipt.view_key,
                market=record.body,
                snapshot_id=record.snapshot_id,
                published_at=record.published_at,
                system_state=SystemState.READY,
                served_from="live",
                job_id=receipt.job_id,
                job_status=receipt.status,
                lkg_seq=record.seq,
            )

        if record is None or integrity_error is not None:
            return self._no_lkg_view(
                receipt,
                code=(
                    FailureCode.CACHE_CORRUPT.value
                    if integrity_error is not None
                    else (receipt.error_code or FailureCode.CACHE_COLD.value)
                ),
                message=integrity_error or "no verifiable last-known-good publication",
                dependencies=receipt.dependencies,
            )
        all_failed = receipt.error_code == FailureCode.ALL_DEPENDENCIES_FAILED.value
        state = SystemState.UNAVAILABLE if all_failed else SystemState.STALE
        return self._lkg_view(
            receipt,
            record,
            state=state,
            code=receipt.error_code or FailureCode.CACHE_STALE.value,
            message=receipt.error or "refresh failed; serving the last known good publication",
            dependencies=receipt.dependencies,
        )

    async def served_view(self, view_key: str) -> ServedWorkspaceView:
        """无任务上下文地读取当前已发布视图（例如页面直接 GET）。

        缺表/空库属冷缺失（MISSING），不抛 500：验证精简库与首启实例
        可能尚未建 publication 表。
        """
        try:
            await self.store.ensure_schema()
            record = await self.store.read_published(view_key)
        except PublicationIntegrityError as exc:
            return ServedWorkspaceView(
                view_key=view_key,
                market=None,
                snapshot_id=None,
                published_at=None,
                system_state=SystemState.MISSING,
                served_from="none",
                error_code=FailureCode.CACHE_CORRUPT.value,
                error=str(exc),
            )
        except Exception as exc:  # noqa: BLE001 — 缺表/空库按冷缺失处理
            return ServedWorkspaceView(
                view_key=view_key,
                market=None,
                snapshot_id=None,
                published_at=None,
                system_state=SystemState.MISSING,
                served_from="none",
                error_code=FailureCode.CACHE_COLD.value,
                error=f"no published version for this scope ({type(exc).__name__})",
            )
        if record is None:
            return ServedWorkspaceView(
                view_key=view_key,
                market=None,
                snapshot_id=None,
                published_at=None,
                system_state=SystemState.MISSING,
                served_from="none",
                error_code=FailureCode.CACHE_COLD.value,
                error="no published version for this scope",
            )
        return ServedWorkspaceView(
            view_key=view_key,
            market=record.body,
            snapshot_id=record.snapshot_id,
            published_at=record.published_at,
            system_state=SystemState.READY,
            served_from="live",
            lkg_seq=record.seq,
            input_version=record.input_version,
        )

    def _lkg_view(
        self,
        receipt: WorkspaceRefreshReceipt,
        record: PublishedRecord,
        *,
        state: SystemState,
        code: str,
        message: str,
        dependencies: tuple[DependencyStatus, ...] = (),
    ) -> ServedWorkspaceView:
        return ServedWorkspaceView(
            view_key=receipt.view_key,
            market=record.body,
            snapshot_id=record.snapshot_id,
            published_at=record.published_at,
            system_state=state,
            served_from="lkg",
            error_code=code,
            error=message,
            dependencies=dependencies,
            job_id=receipt.job_id,
            job_status=receipt.status,
            lkg_seq=record.seq,
        )

    def _no_lkg_view(
        self,
        receipt: WorkspaceRefreshReceipt,
        *,
        code: str,
        message: str,
        dependencies: tuple[DependencyStatus, ...] = (),
    ) -> ServedWorkspaceView:
        state = (
            SystemState.UNAVAILABLE
            if receipt.error_code == FailureCode.ALL_DEPENDENCIES_FAILED.value
            else SystemState.MISSING
        )
        return ServedWorkspaceView(
            view_key=receipt.view_key,
            market=None,
            snapshot_id=None,
            published_at=None,
            system_state=state,
            served_from="none",
            error_code=code,
            error=message,
            dependencies=dependencies,
            job_id=receipt.job_id,
            job_status=receipt.status,
        )
