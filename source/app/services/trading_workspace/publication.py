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

数据库变更策略（migration 思维，roadmap §6）：只**新增**表与索引，``CREATE TABLE
IF NOT EXISTS`` / ``CREATE INDEX IF NOT EXISTS``，不触碰任何既有表；旧版本代码可以
继续只读运行（它不认识这些表）。``PUBLICATION_SCHEMA_VERSION`` 是升级锚点。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import Enum
from typing import Any
from uuid import uuid4

from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError

from app.schemas.trading_workspace import CONTRACT_VERSION
from app.services.trading_workspace.projection import build_published_view

logger = logging.getLogger(__name__)

# 发布库结构版本。任何 DDL 变化都必须同时提升此版本并在本模块文档里写明迁移说明。
PUBLICATION_SCHEMA_VERSION = "tw-publication-v1"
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
        view = build_published_view(
            evaluations=_evaluations_from_identity_rows(identity_rows),
            as_of=as_of,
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
    # U2（PD1 计划闭环）：研究计划（非实账）。幂等键唯一，同 key 同 payload
    # 重放原回执（CE4）；同 key 不同 payload 冲突拒绝（CE5）；预留/释放只改
    # 状态机，不改写历史行。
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
)

_COLUMNS = (
    "job_id, dedupe_key, view_key, status, phase, progress, input_version, "
    "input_sequence, snapshot_id, error_code, error, dependencies_json, created_at, "
    "started_at, completed_at"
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
        """建表（只新增，幂等）。DDL 也走 writer 边界。"""
        if self._schema_ready:
            return
        async with self._schema_lock:
            if self._schema_ready:
                return

            async def work(session: Any) -> None:
                for statement in _SCHEMA_STATEMENTS:
                    await session.execute(text(statement))

            await self._write(work)
            self._schema_ready = True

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

    async def publish(self, draft: PublicationDraft, *, view_key: str) -> PublishOutcome:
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
    ) -> int:
        """J1 留存：发布体 opportunities → tw_judgment（同写事务，幂等）。

        instrument_id/horizon 从 view_key（instrument|horizon|product）解析；
        与 body 顶层 instrument_id 不一致时以后者为准（显式优于派生）。
        同一快照重复发布只记一条（INSERT OR IGNORE），修订追加新快照行。
        """
        opportunities = body.get("opportunities")
        if not isinstance(opportunities, (list, tuple)) or not opportunities:
            return 0
        parts = str(view_key).split("|")
        view_instrument = parts[0] if len(parts) > 0 else ""
        view_horizon = parts[1] if len(parts) > 1 else ""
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
            try:
                trigger_json = _canonical_json(dict(item.get("trigger") or {}))
                invalidation_json = _canonical_json(dict(item.get("invalidation") or {}))
            except (TypeError, ValueError):
                trigger_json = "{}"
                invalidation_json = "{}"
            result = await session.execute(
                text(
                    "INSERT OR IGNORE INTO tw_judgment ("
                    "judgment_id, snapshot_id, view_key, instrument_id, horizon, "
                    "opportunity_id, episode_id, direction, setup, state, "
                    "trigger_json, invalidation_json, as_of, published_at) VALUES ("
                    ":judgment_id, :snapshot_id, :view_key, :instrument_id, :horizon, "
                    ":opportunity_id, :episode_id, :direction, :setup, :state, "
                    ":trigger_json, :invalidation_json, :as_of, :published_at)"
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
                    "trigger_json": trigger_json,
                    "invalidation_json": invalidation_json,
                    "as_of": as_of,
                    "published_at": published_at,
                },
            )
            count += int(result.rowcount or 0)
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

    async def receipt(self, job_id: str) -> WorkspaceRefreshReceipt | None:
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
            result = await compute()
            draft = build_publication_draft(
                result,
                input_version=scope.input_version,
                input_sequence=scope.input_sequence,
            )
            outcome = await self.store.publish(draft, view_key=scope.view_key)
            await self._transition(
                job_id,
                status=JobStatus.SUCCESS,
                phase="completed",
                progress=100,
                snapshot_id=outcome.snapshot_id,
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
