"""Deferred write journal and pinned input identity for unified strategy rebuilds.

T5 统一策略写事务缩短（AGENTS §九.4）：策略重算的读取/计算在只读 session 完成，
writer 只做「输入身份重查 + 串行写入 + 发布」。本模块提供两件基础设施：

1. ``StrategyWriteJournal`` —— 重算期间产生的事实写入（setup 生命周期、setup/signal
   追加、派生快照缓存）不再当场写库，而是记录成有序 intent；writer 阶段
   ``apply()`` 逐条串行重放。每条 intent 自带「写入时重查」（存在性 / 当日去重），
   与旧行为一致。审计事实（strategy decision pair）单独经 ``record_audit()`` 记录，
   由调用方在独立 writer session 中落库（主发布与策略审计分属不同 session）。

2. ``InputIdentityRecorder`` —— 计算期对 ``get_page_snapshot_cache`` 的每次读取都
   固定输入身份（source_updated_at / snapshot_at / data_ts）。写入前
   ``verify_inputs_unchanged()`` 重查同一批缓存行：期间被并发写者改动过就以
   ``StrategyInputChanged`` 中止发布，保留已发布快照。

   每周期独立只读 session（AGENTS §九.3）下，同一重算的多个 recorder 通过共享
   ``InputIdentityLedger`` 汇总 pin：任一周期读到的输入都在重查面内。

边界条件：
- 首读定身份：同一缓存行在计算期内被读两次且身份漂移时，标记 drift 并让重查失败
  （「输入身份固定」）。
- 自产自行（bundle 重算覆盖的行、本 journal 将写入的行）不参与输入重查——
  它们是输出不是输入。
- ``btc_derivatives`` 全局发布仪表盘走 live service 自己的 session 读取，不在
  记录面内；共享 query cache 命中缓存的 context 派生读同样不会重复 pin。
  这两处是已知的重查盲区（见交付报告）。
- 记录面只代理 ``get_page_snapshot_cache``；直接 SQL 读（决策/结果表）不在
  输入重查范围内。
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import timezone
from typing import Any

logger = logging.getLogger(__name__)

# A write factory receives the writer-phase repository and performs one fact
# write (including its own re-check) against that repository's session.
WriteFactory = Callable[[Any], Awaitable[None]]


class StrategyInputChanged(RuntimeError):
    """A pinned input cache row changed between compute and write time."""


def _utc_iso(value: Any) -> str | None:
    if value is None:
        return None
    moment = value
    if getattr(moment, "tzinfo", None) is None:
        moment = moment.replace(tzinfo=timezone.utc)
    else:
        moment = moment.astimezone(timezone.utc)
    return moment.isoformat()


def input_identity(row: Any) -> tuple[str | None, str | None, str | None] | None:
    """Identity of one cached input row: None only when the row is missing.

    ``updated_at`` is excluded on purpose: the cache upsert refreshes it on
    every (even idempotent) republish, which would flag phantom input changes.
    """
    if row is None:
        return None
    return (
        _utc_iso(getattr(row, "source_updated_at", None)),
        _utc_iso(getattr(row, "snapshot_at", None)),
        _utc_iso(getattr(row, "data_ts", None)),
    )


@dataclass
class StrategyWriteJournal:
    """Ordered deferred writes plus the pinned input identity of one rebuild."""

    _writes: list[tuple[str, WriteFactory]] = field(default_factory=list)
    written_cache_keys: set[str] = field(default_factory=set)
    audit_request: dict[str, Any] | None = None

    def defer(self, kind: str, factory: WriteFactory) -> None:
        """Queue one fact write; replay order equals record order."""
        self._writes.append((kind, factory))

    def mark_cache_key(self, cache_key: str) -> None:
        """Declare a cache row as self-owned output (skip input re-check)."""
        self.written_cache_keys.add(cache_key)

    def record_audit(self, request: dict[str, Any]) -> None:
        """Pin the strategy audit request for the independent audit session."""
        if self.audit_request is not None:
            raise RuntimeError("strategy_audit_request_already_recorded")
        self.audit_request = dict(request)

    @property
    def pending_kinds(self) -> list[str]:
        return [kind for kind, _ in self._writes]

    async def apply(self, repository: Any) -> None:
        """Serially replay all deferred writes on the writer repository.

        The whole replay runs inside the caller's writer transaction: any
        failure rolls back every fact written so far together with the
        publication (整批回滚), preserving the previously published snapshot.
        """
        for kind, factory in self._writes:
            logger.debug("strategy_write_journal_apply: kind=%s", kind)
            await factory(repository)


class InputIdentityLedger:
    """Shared pin state for one rebuild across independent horizon sessions.

    ``InputIdentityRecorder`` 实例各代理一个只读 session 的 repository，但同一
    重算只能有一份 pin 面：写入前的 ``verify_inputs_unchanged`` 拿到的是所有
    周期 recorder 的并集。
    """

    def __init__(self) -> None:
        self._pinned: dict[str, tuple[str | None, str | None, str | None] | None] = {}
        self._drifted: set[str] = set()

    def record(
        self, cache_key: str, identity: tuple[str | None, str | None, str | None] | None
    ) -> None:
        if cache_key not in self._pinned:
            # 首读定身份：计算期内后续读到不同身份即视为输入漂移。
            self._pinned[cache_key] = identity
        elif self._pinned[cache_key] != identity:
            self._drifted.add(cache_key)

    @property
    def pinned_identity(self) -> dict[str, Any]:
        return dict(self._pinned)

    @property
    def drifted_cache_keys(self) -> set[str]:
        return set(self._drifted)


class InputIdentityRecorder:
    """Repository proxy that pins the identity of every cache row read.

    只代理读取面：``get_page_snapshot_cache`` 记录身份，其余属性/方法（包括
    ``session``）原样委托给内层 repository，因此取数与计算逻辑无需感知代理。
    传入共享 ``ledger`` 时（每周期独立 session），pin 汇入同一重算的身份面。
    """

    def __init__(self, inner: Any, ledger: InputIdentityLedger | None = None) -> None:
        self._inner = inner
        self.ledger = ledger if ledger is not None else InputIdentityLedger()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def get_page_snapshot_cache(self, cache_key: str) -> Any:
        row = await self._inner.get_page_snapshot_cache(cache_key)
        self.ledger.record(cache_key, input_identity(row))
        return row

    @property
    def pinned_identity(self) -> dict[str, Any]:
        return self.ledger.pinned_identity

    @property
    def drifted_cache_keys(self) -> set[str]:
        return self.ledger.drifted_cache_keys


async def verify_inputs_unchanged(
    repository: Any,
    recorder: InputIdentityRecorder | InputIdentityLedger,
    *,
    skip_cache_keys: set[str] | None = None,
) -> None:
    """Re-read pinned inputs at write time and abort on any identity change.

    ``recorder`` may be any tracker exposing ``pinned_identity`` /
    ``drifted_cache_keys``（recorder 或共享 ledger 均可）。``skip_cache_keys``
    carries self-owned output rows (recomputed bundle rows, rows this journal
    will write): a concurrent republish of an output we are about to overwrite
    is not an input change.
    """
    skip = skip_cache_keys or set()
    drifted = recorder.drifted_cache_keys - skip
    if drifted:
        raise StrategyInputChanged(
            "strategy_input_changed_during_compute:" + ",".join(sorted(drifted))
        )
    for cache_key, pinned in recorder.pinned_identity.items():
        if cache_key in skip:
            continue
        current = input_identity(await repository.get_page_snapshot_cache(cache_key))
        if current != pinned:
            raise StrategyInputChanged(f"strategy_input_changed_before_write:{cache_key}")
