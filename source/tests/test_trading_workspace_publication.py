"""交易工作区发布与写事务边界守卫（P01.4 / G-S01—G-S04，2026-11-17）。

本文件是 P11 预检阻断项 #3 的四条门禁证据。每个测试直接断言门禁的数字结论，
不做"文案级"断言：

- **G-S01** 100 个同 scope 刷新请求 → 恰好 1 个活动任务（1 次计算、1 条回执行）；
  成功后消费方重读必须拿到回执声明的 ``snapshot_id`` + ``input_version``；
  终态回执迟到不得新建任务；不同 scope 互不合并；失败后同 key 可重新入队。
- **G-S02** 20 并发读者 × 10 轮串行写入：未恢复锁错误 0、写门泄漏 0、poisoned
  session 复用 0；写事务被锁错误中断后用**新** session 重试并最终成功。
- **G-S03** 缓存冷/旧/坏、超时、429、部分依赖失败、全依赖失败、晚响应组合下：
  已有可核验 LKG 保留 100%，错误回执成功化 0，市场态与系统态分离。
- **G-S04** 在写入 / flush / 发布头 / commit 四点注入故障后，当前头只能是完整
  旧版或完整新版；中间态 0；重启重放不重复事实；临时资源回收 100%。

并发 SQLite 结论只适用于**单进程**（AGENTS §九.4）。测试文件不启动后端、不触网。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import func, select, text

from app.core.config import settings
from app.core.db import DatabaseManager
from app.db.models.instrument import Instrument as InstrumentRow
from app.db.models.market import (
    IndicatorValue,
    MarketCandle,
    MarketEvent,
    StrategyDecision,
)
from app.schemas.trading_workspace import Instrument, Market
from app.services.trading_workspace.profiles import get_profile
from app.services.trading_workspace.projection import (
    PROJECTION_VERSION,
    build_published_view,
)
from app.services.trading_workspace.publication import (
    ACTIVE_JOB_STATUSES,
    CONTRACT_VERSION,
    PUBLICATION_SCHEMA_VERSION,
    ComputedWorkspace,
    DependencyStatus,
    FailureCode,
    JobStatus,
    PublicationDraft,
    PublicationIntegrityError,
    PublicationStore,
    RefreshFailure,
    RefreshScope,
    StalePublication,
    SystemState,
    WorkspaceRefreshService,
    build_publication_draft,
    recompute_snapshot_id,
)
from app.services.trading_workspace.service import WorkspaceResult, evaluate_workspace

AS_OF = datetime(2026, 11, 16, 8, 0, tzinfo=UTC)
SCOPE = RefreshScope(
    instrument_id="btc-usdt-perp",
    horizon="daily",
    product="okx-linear-perp",
    input_version="bars:2026-11-16T00:00:00Z",
    input_sequence=1_763_000_000_000,
)


# ---------------------------------------------------------------------------
# fixtures / helpers
# ---------------------------------------------------------------------------


@pytest.fixture
async def database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> DatabaseManager:
    """独立临时 SQLite（WAL + busy_timeout 与生产同一路径）。"""
    db_path = tmp_path / "publication.db"
    monkeypatch.setattr(settings, "database_url", f"sqlite+aiosqlite:///{db_path.as_posix()}")
    manager = DatabaseManager()
    await manager.connect()
    await manager.create_schema()
    try:
        yield manager
    finally:
        await manager.disconnect()


def _instrument() -> Instrument:
    return Instrument(
        instrument_id="btc-usdt-perp",
        market=Market.CRYPTO,
        asset="BTC",
        venue="okx",
        product="linear_perp",
        quote_currency="USDT",
        settle_currency="USDT",
        multiplier=Decimal("0.01"),
        tick_size=Decimal("0.1"),
        lot_size=Decimal("1"),
        calendar_id="crypto-24x7",
        valid_from=datetime(2026, 1, 1, tzinfo=UTC),
        shortable=True,
    )


def _candles(count: int = 120, *, start_price: str = "100.0") -> list[dict]:
    base = Decimal(start_price)
    rows = []
    for index in range(count):
        close = base + Decimal(index) * Decimal("0.5")
        rows.append(
            {
                "ts_open": AS_OF - timedelta(days=count - index),
                "open": close,
                "high": close + Decimal("0.3"),
                "low": close - Decimal("0.3"),
                "close": close,
            }
        )
    return rows


def _workspace(
    *, start_price: str = "100.0", level: str = "120.0", bars: int = 120
) -> WorkspaceResult:
    return evaluate_workspace(
        instrument=_instrument(),
        profile=get_profile("crypto_daily"),
        as_of=AS_OF,
        candles=_candles(bars, start_price=start_price),
        trend="up",
        levels=[
            {
                "kind": "support",
                "price": Decimal(level),
                "bar_index": 40,
                "confirmed_at_index": 41,
                "label": "fixture-support",
            }
        ],
    )


def _draft(*, level: str = "120.0", input_version: str | None = None) -> PublicationDraft:
    return build_publication_draft(
        _workspace(level=level),
        input_version=input_version or SCOPE.input_version,
        input_sequence=SCOPE.input_sequence,
    )


async def _count(database: DatabaseManager, sql: str, **params) -> int:
    async with database.session() as session:
        return int((await session.execute(text(sql), params)).scalar() or 0)


async def _head(database: DatabaseManager, view_key: str = SCOPE.view_key) -> dict | None:
    async with database.session() as session:
        row = (
            (
                await session.execute(
                    text(
                        "SELECT h.pub_id, h.seq, h.input_version, h.input_sequence, "
                        "p.snapshot_id, p.body_json "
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
    return None if row is None else dict(row)


def _assert_complete_publication_rows(database_rows: list[dict]) -> None:
    """每一行都必须是完整版本（无中间态：字段齐全 + 内容自洽）。"""
    for row in database_rows:
        assert row["snapshot_id"].startswith("tw-")
        body = json.loads(row["body_json"])
        assert body["snapshot_id"] == row["snapshot_id"]
        assert body["published_view"]["snapshot_id"] == row["snapshot_id"]
        assert body["published_view"]["contract_version"] == CONTRACT_VERSION


async def _all_publication_rows(database: DatabaseManager) -> list[dict]:
    async with database.session() as session:
        rows = (
            (
                await session.execute(
                    text(
                        "SELECT pub_id, view_key, snapshot_id, contract_version, body_json, "
                        "body_sha256, identity_json, identity_sha256 "
                        "FROM tw_publication ORDER BY pub_id"
                    )
                )
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# G-S04 基础：发布头与投影层内容寻址一致
# ---------------------------------------------------------------------------


async def test_publish_head_snapshot_id_matches_projection_content_addressing(
    database: DatabaseManager,
) -> None:
    """发布头里的 snapshot_id 必须与 projection.build_published_view 同输入同 id。"""
    store = PublicationStore(database=database)
    await store.ensure_schema()
    draft = _draft()
    outcome = await store.publish(draft, view_key=SCOPE.view_key)

    assert outcome.changed is True
    assert outcome.seq == 1

    # 独立重算：直接走投影层，不经过 publication 的任何代码路径。
    result = _workspace()
    projection_view = build_published_view(
        evaluations=[
            (item, "btc-usdt-perp", "daily", str(item.setup.value)) for item in result.evaluations
        ],
        as_of=AS_OF,
    )
    assert draft.snapshot_id == projection_view.snapshot_id
    assert outcome.snapshot_id == projection_view.snapshot_id

    head = await _head(database)
    assert head is not None
    assert head["snapshot_id"] == projection_view.snapshot_id
    assert head["input_version"] == SCOPE.input_version
    assert head["seq"] == 1

    record = await store.read_published(SCOPE.view_key)
    assert record is not None
    assert record.snapshot_id == projection_view.snapshot_id
    assert record.body["published_view"]["opportunity_version"] == (
        projection_view.opportunity_version
    )


async def test_identity_rows_recompute_to_the_published_snapshot_id(
    database: DatabaseManager,
) -> None:
    """落库的身份行能重算出同一个 id——这是 LKG 可核验性的根。"""
    store = PublicationStore(database=database)
    await store.ensure_schema()
    draft = _draft()
    await store.publish(draft, view_key=SCOPE.view_key)
    record = await store.read_published(SCOPE.view_key)
    assert record is not None
    assert record.identity_rows
    assert recompute_snapshot_id(record.identity_rows, as_of=record.body["as_of"]) == (
        record.snapshot_id
    )
    # 身份行是 JSON 可序列化的事实，不含执行时间等非确定元数据。
    assert "published_at" not in json.dumps(record.identity_rows)
    assert record.identity_rows[0]["as_of"] == str(AS_OF)
    assert record.identity_rows[0]["profile_version"].startswith("crypto-daily-v")


async def test_unchanged_content_does_not_create_a_new_version(database: DatabaseManager) -> None:
    """无新业务内容时不强求新 snapshot_id：不推进 seq、不产生新版本行。"""
    store = PublicationStore(database=database)
    await store.ensure_schema()
    first = await store.publish(_draft(), view_key=SCOPE.view_key)
    second = await store.publish(_draft(), view_key=SCOPE.view_key)

    assert first.changed is True
    assert second.changed is False
    assert second.snapshot_id == first.snapshot_id
    assert second.seq == first.seq == 1
    assert await _count(database, "SELECT COUNT(*) FROM tw_publication") == 1
    assert store.stats["unchanged_publishes"] == 1

    changed = await store.publish(
        _draft(level="121.0", input_version="bars:2026-11-17T00:00:00Z"),
        view_key=SCOPE.view_key,
    )
    assert changed.changed is True
    assert changed.seq == 2
    assert changed.previous_seq == 1
    assert await _count(database, "SELECT COUNT(*) FROM tw_publication") == 2


async def test_late_response_cannot_overwrite_a_newer_head(database: DatabaseManager) -> None:
    """晚响应：输入时钟更旧的结果不得覆盖更新的头。"""
    store = PublicationStore(database=database)
    await store.ensure_schema()
    newer = await store.publish(
        _draft(level="121.5", input_version="bars:2026-11-17"),
        view_key=SCOPE.view_key,
    )
    assert newer.seq == 1

    stale_draft = build_publication_draft(
        _workspace(level="122.0"),
        input_version="bars:2026-11-15",
        input_sequence=SCOPE.input_sequence - 10_000,
    )
    with pytest.raises(StalePublication):
        await store.publish(stale_draft, view_key=SCOPE.view_key)

    head = await _head(database)
    assert head is not None
    assert head["pub_id"] == newer.pub_id
    assert head["seq"] == 1
    assert head["input_version"] == "bars:2026-11-17"


# ---------------------------------------------------------------------------
# G-S04 故障注入：写入 / flush / 发布头 / commit
# ---------------------------------------------------------------------------


class _InjectedFault(RuntimeError):
    """故障注入异常（与真实异常同类：都会让事务回滚）。"""


def _fault_at(point: str):
    def _inject(_point: str) -> None:
        if _point == point:
            raise _InjectedFault(f"injected fault at {point}")

    return _inject


@pytest.mark.parametrize("point", ["write", "flush", "head", "commit"])
async def test_fault_injection_keeps_head_on_complete_old_version(
    database: DatabaseManager, point: str
) -> None:
    """在四个故障点注入后，头只能是**完整旧版**；新版本一行都不得留下。"""
    seed_store = PublicationStore(database=database)
    await seed_store.ensure_schema()
    old = await seed_store.publish(_draft(), view_key=SCOPE.view_key)
    old_rows = await _all_publication_rows(database)
    assert len(old_rows) == 1

    faulty_store = PublicationStore(database=database, fault_injector=_fault_at(point))
    new_draft = build_publication_draft(
        _workspace(level="122.0"),
        input_version="bars:next",
        input_sequence=SCOPE.input_sequence + 60_000,
    )
    with pytest.raises(_InjectedFault):
        await faulty_store.publish(new_draft, view_key=SCOPE.view_key)

    # 头 = 完整旧版
    head = await _head(database)
    assert head is not None
    assert head["pub_id"] == old.pub_id
    assert head["seq"] == 1
    _assert_complete_publication_rows([head])

    # 没有半截新版本行（write 点注入前没写；flush/head/commit 点回滚了写入）
    rows_after = await _all_publication_rows(database)
    assert len(rows_after) == 1
    assert rows_after[0]["pub_id"] == old.pub_id
    _assert_complete_publication_rows(rows_after)

    # 写门必须已释放；随后的正常发布可成功，且内容完整
    assert database._writer_depth == 0
    assert database._ambient_writer_session is None
    assert database._writer_owner is None
    healthy = PublicationStore(database=database)
    outcome = await healthy.publish(new_draft, view_key=SCOPE.view_key)
    assert outcome.changed is True
    assert outcome.previous_seq == 1
    head = await _head(database)
    assert head is not None
    assert head["seq"] == 2
    assert head["snapshot_id"] == new_draft.snapshot_id
    _assert_complete_publication_rows(await _all_publication_rows(database))


async def test_commit_failure_rolls_back_the_head_pointer_not_just_the_row(
    database: DatabaseManager,
) -> None:
    """commit 点失败必须回滚**切头**本身——否则会出现"新头 + 无版本"。"""
    store = PublicationStore(database=database)
    await store.ensure_schema()
    await store.publish(_draft(), view_key=SCOPE.view_key)

    faulty = PublicationStore(database=database, fault_injector=_fault_at("commit"))
    with pytest.raises(_InjectedFault):
        await faulty.publish(_draft(level="123.0"), view_key=SCOPE.view_key)

    head = await _head(database)
    assert head is not None and head["seq"] == 1
    # 头的 pub_id 必须仍然能 join 到**完整**版本行（外键不变量）
    assert (
        await _count(
            database,
            "SELECT COUNT(*) FROM tw_publish_head h "
            "LEFT JOIN tw_publication p ON p.pub_id = h.pub_id AND p.view_key = h.view_key "
            "WHERE p.pub_id IS NULL",
        )
        == 0
    )
    record = await store.read_published(SCOPE.view_key)
    assert record is not None
    assert record.seq == 1


async def test_deferred_foreign_key_rejects_head_pointing_at_missing_version(
    database: DatabaseManager,
) -> None:
    """延迟外键把"头必须指向同 scope 的完整版本"变成 commit 级不变量。"""
    store = PublicationStore(database=database)
    await store.ensure_schema()
    await store.publish(_draft(), view_key=SCOPE.view_key)

    with pytest.raises(Exception):  # noqa: B017 — 驱动异常类型由 SQLAlchemy 决定
        async with database.writer_session() as session:
            await session.execute(
                text(
                    "UPDATE tw_publish_head SET pub_id = 'ghost', seq = 99 "
                    "WHERE view_key = :view_key"
                ),
                {"view_key": SCOPE.view_key},
            )
    head = await _head(database)
    assert head is not None and head["seq"] == 1
    record = await store.read_published(SCOPE.view_key)
    assert record is not None and record.seq == 1


async def test_restart_replay_does_not_duplicate_versions_or_heads(
    database: DatabaseManager,
) -> None:
    """重启后重放同一 draft：不重复事实，头仍是完整版本。"""
    store = PublicationStore(database=database)
    await store.ensure_schema()
    draft = _draft()
    await store.publish(draft, view_key=SCOPE.view_key)

    # 模拟重启：新实例、schema 重新 ensure（IF NOT EXISTS 幂等）
    restarted = PublicationStore(database=database)
    await restarted.ensure_schema()
    replay = await restarted.publish(draft, view_key=SCOPE.view_key)

    assert replay.changed is False
    assert replay.snapshot_id == draft.snapshot_id
    assert await _count(database, "SELECT COUNT(*) FROM tw_publication") == 1
    assert await _count(database, "SELECT COUNT(*) FROM tw_publish_head") == 1


async def test_interrupted_jobs_are_failed_without_touching_the_head(
    database: DatabaseManager,
) -> None:
    """重启：遗留 queued/running 判成 interrupted；发布头保持可服务。

    用 ``_fail_quietly`` 置空模拟"进程在写回执之前被杀"，此时数据库里仍是
    queued/running——这正是重启后必须被判成 interrupted 的真实状态。
    """
    service = WorkspaceRefreshService(database=database)
    await service.ensure_schema()
    store = PublicationStore(database=database)
    await store.publish(_draft(), view_key=SCOPE.view_key)

    async def never_finishes() -> WorkspaceResult:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    receipt = await service.request(SCOPE, never_finishes)
    await asyncio.sleep(0.05)

    # 模拟进程被杀：取消任务但故意不写回执。
    async def _no_receipt(*_args, **_kwargs) -> None:
        return None

    service._fail_quietly = _no_receipt  # type: ignore[method-assign]
    await service.shutdown()

    pending = await service.receipt(receipt.job_id)
    assert pending is not None
    assert pending.status in ACTIVE_JOB_STATUSES

    recovered = await service.recover_interrupted()
    assert recovered >= 1
    after = await service.receipt(receipt.job_id)
    assert after is not None
    assert after.status == JobStatus.FAILED.value
    assert after.error_code == FailureCode.INTERRUPTED.value

    # 重启后的读取仍拿到完整 LKG（系统态由调用方标注，市场态原文不变）
    served = await service.served_view(SCOPE.view_key)
    assert served.market is not None
    assert served.snapshot_id == _draft().snapshot_id


async def test_schema_is_additive_and_versioned(database: DatabaseManager) -> None:
    """migration 思维：只新增 tw_* 表，不触碰既有表；结构版本可追踪。"""
    store = PublicationStore(database=database)
    await store.ensure_schema()
    await store.ensure_schema()  # 幂等

    async with database.session() as session:
        tables = set(
            (
                await session.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))
            ).scalars()
        )
    assert {"tw_publication", "tw_publish_head", "tw_refresh_job"} <= tables
    # 既有业务表仍在且未被本模块改动
    assert "market_candles" in tables
    assert PUBLICATION_SCHEMA_VERSION == "tw-publication-v1"


# ---------------------------------------------------------------------------
# G-S01 去重任务
# ---------------------------------------------------------------------------


async def test_one_hundred_same_scope_requests_produce_exactly_one_active_job(
    database: DatabaseManager,
) -> None:
    """100 个同 scope 请求 → 1 个活动任务（1 次计算、1 条回执行）。"""
    service = WorkspaceRefreshService(database=database)
    await service.ensure_schema()
    release = asyncio.Event()
    calls = 0

    async def compute() -> WorkspaceResult:
        nonlocal calls
        calls += 1
        await release.wait()
        return _workspace()

    receipts = await asyncio.gather(*(service.request(SCOPE, compute) for _ in range(100)))
    job_ids = {item.job_id for item in receipts}
    assert len(job_ids) == 1
    assert sum(1 for item in receipts if not item.joined) == 1
    assert sum(1 for item in receipts if item.joined) == 99
    assert calls == 1

    active = await _count(
        database,
        "SELECT COUNT(*) FROM tw_refresh_job WHERE status IN ('queued','running')",
    )
    assert active == 1
    assert await _count(database, "SELECT COUNT(*) FROM tw_refresh_job") == 1

    release.set()
    completed = await service.await_job(next(iter(job_ids)))
    assert completed.status == JobStatus.SUCCESS.value
    assert completed.snapshot_id is not None
    assert completed.input_version == SCOPE.input_version
    assert (
        await _count(
            database,
            "SELECT COUNT(*) FROM tw_refresh_job WHERE status IN ('queued','running')",
        )
        == 0
    )


async def test_consumer_rereads_the_expected_new_input_version(
    database: DatabaseManager,
) -> None:
    """成功后消费方重读：必须是回执声明的新输入版本（100%，读旧版即失败）。"""
    service = WorkspaceRefreshService(database=database)
    await service.ensure_schema()

    first = await service.request(SCOPE, lambda: _await(_workspace()))
    await service.await_job(first.job_id)

    newer_scope = replace(
        SCOPE,
        input_version="bars:2026-11-17T00:00:00Z",
        input_sequence=1_763_100_000_000,
    )
    second = await service.request(newer_scope, lambda: _await(_workspace(level="121.0")))
    completed = await service.await_job(second.job_id)
    assert completed.status == JobStatus.SUCCESS.value
    assert completed.input_version == newer_scope.input_version

    served = await service.served_view_for(second.job_id)
    assert served.is_success is True
    assert served.served_from == "live"
    assert served.system_state is SystemState.READY
    assert served.snapshot_id == completed.snapshot_id
    assert served.market is not None
    record = await service.store.read_published(SCOPE.view_key)
    assert record is not None
    assert record.input_version == newer_scope.input_version
    assert record.snapshot_id == completed.snapshot_id
    assert record.snapshot_id != _draft().snapshot_id  # 输入真变了就换 id


async def test_different_scopes_do_not_share_a_job(database: DatabaseManager) -> None:
    """不同 scope（级别/标的/输入身份）各自独立任务。"""
    service = WorkspaceRefreshService(database=database)
    await service.ensure_schema()
    daily = SCOPE
    h4 = replace(SCOPE, horizon="h4")
    other_input = replace(SCOPE, input_version="bars:2026-11-18")

    a = await service.request(daily, lambda: _await(_workspace()))
    b = await service.request(h4, lambda: _await(_workspace()))
    c = await service.request(other_input, lambda: _await(_workspace()))

    assert len({a.job_id, b.job_id, c.job_id}) == 3
    assert await _count(database, "SELECT COUNT(*) FROM tw_refresh_job") == 3
    for receipt in (a, b, c):
        await service.await_job(receipt.job_id)


async def test_refresh_receipt_records_computed_input_and_keeps_request_dedupe_key(
    database: DatabaseManager,
) -> None:
    """Acquisition may advance the input after a cold request was queued."""
    service = WorkspaceRefreshService(database=database)
    await service.ensure_schema()
    computed = ComputedWorkspace(_workspace(), "bars:acquired", SCOPE.input_sequence + 60_000)
    requested = await service.request(SCOPE, lambda: _await(computed))
    completed = await service.await_job(requested.job_id)
    assert completed.status == JobStatus.SUCCESS.value
    assert completed.input_version == computed.input_version
    assert completed.input_sequence == computed.input_sequence
    assert completed.dedupe_key == SCOPE.dedupe_key
    record = await service.store.read_published(SCOPE.view_key)
    assert record is not None
    assert record.input_version == completed.input_version
    assert record.input_sequence == completed.input_sequence
    served = await service.served_view_for(requested.job_id)
    assert served.is_success
    assert served.error_code is None


async def test_same_bar_late_revision_is_rejected_inside_writer_and_preserves_lkg(
    database: DatabaseManager,
) -> None:
    """An older revision cannot replace a newer head with the same bar clock."""
    service = WorkspaceRefreshService(database=database)
    await service.ensure_schema()
    async with database.writer_session() as session:
        await session.execute(text("CREATE TABLE revision_probe (version TEXT NOT NULL)"))
        await session.execute(text("INSERT INTO revision_probe VALUES ('old')"))

    old_started = asyncio.Event()
    release_old = asyncio.Event()
    validated = []

    def validator(expected):
        async def validate(session):
            assert database._writer_depth > 0
            assert database._ambient_writer_session is session
            actual = (
                await session.execute(text("SELECT version FROM revision_probe"))
            ).scalar_one()
            validated.append((expected, actual))
            if actual != expected:
                raise StalePublication("archive revision changed before publication")

        return validate

    async def old_compute():
        result = _workspace(level="130.0")
        old_started.set()
        await release_old.wait()
        return ComputedWorkspace(result, "bars:old", SCOPE.input_sequence, validator("old"))

    old = await service.request(replace(SCOPE, input_version="bars:old"), old_compute)
    try:
        await asyncio.wait_for(old_started.wait(), timeout=5)
        async with database.writer_session() as session:
            await session.execute(text("UPDATE revision_probe SET version = 'new'"))
        newer = ComputedWorkspace(
            _workspace(level="121.0"), "bars:new", SCOPE.input_sequence, validator("new")
        )
        fresh = await service.request(
            replace(SCOPE, input_version="bars:new"), lambda: _await(newer)
        )
        published = await service.await_job(fresh.job_id)
        assert published.status == JobStatus.SUCCESS.value
        release_old.set()
        rejected = await service.await_job(old.job_id)
        assert rejected.status == JobStatus.FAILED.value
        assert rejected.error_code == FailureCode.LATE_RESPONSE.value
        assert validated == [("new", "new"), ("old", "new")]
        assert await _count(database, "SELECT COUNT(*) FROM tw_publication") == 1
        served = await service.served_view_for(old.job_id)
        assert served.served_from == "lkg"
        assert served.system_state is SystemState.STALE
        assert served.snapshot_id == published.snapshot_id
        assert served.error_code == FailureCode.LATE_RESPONSE.value
        assert database._writer_depth == 0
    finally:
        release_old.set()
        await service.shutdown()


async def test_failed_job_frees_the_dedupe_key_for_a_retry(database: DatabaseManager) -> None:
    """失败任务不占 dedupe key：同 key 可重新入队，且新任务独立编号。"""
    service = WorkspaceRefreshService(database=database)
    await service.ensure_schema()

    async def failing() -> WorkspaceResult:
        raise RefreshFailure(
            FailureCode.PROVIDER_RATE_LIMITED.value,
            "429 from provider",
            dependencies=(DependencyStatus("candles", False, "429"),),
        )

    first = await service.request(SCOPE, failing)
    done = await service.await_job(first.job_id)
    assert done.status == JobStatus.FAILED.value
    assert done.error_code == FailureCode.PROVIDER_RATE_LIMITED.value
    assert done.dependencies == (DependencyStatus("candles", False, "429"),)
    assert (
        await _count(
            database, "SELECT COUNT(*) FROM tw_refresh_job WHERE status IN ('queued','running')"
        )
        == 0
    )

    retry = await service.request(SCOPE, lambda: _await(_workspace()))
    assert retry.job_id != first.job_id
    assert retry.joined is False
    assert (await service.await_job(retry.job_id)).status == JobStatus.SUCCESS.value


async def test_cross_process_claim_contention_does_not_start_a_second_compute(
    database: DatabaseManager,
) -> None:
    """数据库已占用同一 dedupe key 时（模拟另一进程），本进程不得再起计算。"""
    service = WorkspaceRefreshService(database=database)
    await service.ensure_schema()

    # 模拟"另一个进程"已经写入的活动任务
    foreign_job_id = "twjob_foreign_process"
    async with database.writer_session() as session:
        await session.execute(
            text(
                "INSERT INTO tw_refresh_job ("
                "job_id, dedupe_key, view_key, status, phase, progress, input_version, "
                "input_sequence, dependencies_json, created_at, updated_at) VALUES ("
                ":job_id, :dedupe_key, :view_key, 'running', 'computing', 10, "
                ":input_version, :input_sequence, '[]', :now, :now)"
            ),
            {
                "job_id": foreign_job_id,
                "dedupe_key": SCOPE.dedupe_key,
                "view_key": SCOPE.view_key,
                "input_version": SCOPE.input_version,
                "input_sequence": SCOPE.input_sequence,
                "now": "2026-11-17T00:00:00+00:00",
            },
        )

    calls = 0

    async def compute() -> WorkspaceResult:
        nonlocal calls
        calls += 1
        return _workspace()

    joined = await service.request(SCOPE, compute)
    assert joined.job_id == foreign_job_id
    assert joined.joined is True
    assert calls == 0
    assert service.stats["claimed_jobs"] == 0
    assert await _count(database, "SELECT COUNT(*) FROM tw_refresh_job") == 1
    assert await _count(database, "SELECT COUNT(*) FROM tw_publication") == 0


async def test_late_terminal_receipt_never_creates_a_new_job(database: DatabaseManager) -> None:
    """终态回执迟到：再请求返回同一任务，不新建任务、不复活终态。"""
    service = WorkspaceRefreshService(database=database)
    await service.ensure_schema()
    receipt = await service.request(SCOPE, lambda: _await(_workspace()))
    completed = await service.await_job(receipt.job_id)
    assert completed.is_terminal

    resumed = await service.request(
        SCOPE, lambda: _await(_workspace(level="130.0")), resume_job_id=receipt.job_id
    )
    assert resumed.job_id == receipt.job_id
    assert resumed.status == completed.status
    assert resumed.joined is True
    assert await _count(database, "SELECT COUNT(*) FROM tw_refresh_job") == 1

    # 即便不传 resume_job_id，旧 dedupe key 的有效任务也不会被"续命"
    again = await service.receipt(receipt.job_id)
    assert again is not None and again.status == JobStatus.SUCCESS.value
    assert again.completed_at is not None


async def test_active_job_can_be_observed_while_running(database: DatabaseManager) -> None:
    """活动任务可被跟踪：queued/running 有 phase/progress，且 100 请求仍只有 1 个。"""
    service = WorkspaceRefreshService(database=database)
    await service.ensure_schema()
    release = asyncio.Event()

    async def compute() -> WorkspaceResult:
        await release.wait()
        return _workspace()

    receipt = await service.request(SCOPE, compute)
    for _ in range(50):
        joined = await service.request(SCOPE, compute)
        assert joined.job_id == receipt.job_id
    snapshot = await service.receipt(receipt.job_id)
    assert snapshot is not None
    assert snapshot.status in ACTIVE_JOB_STATUSES
    assert snapshot.phase in {"queued", "computing"}
    assert 0 <= snapshot.progress <= 100

    release.set()
    done = await service.await_job(receipt.job_id)
    assert done.progress == 100
    assert done.phase == "completed"
    assert done.started_at is not None
    assert done.completed_at is not None
    # 终态回执不可被后续推进复活（迟到的 running 回执必须被丢弃）
    revived = await service._transition(receipt.job_id, status=JobStatus.RUNNING, phase="computing")
    assert revived is False
    final = await service.receipt(receipt.job_id)
    assert final is not None
    assert final.status == JobStatus.SUCCESS.value
    assert final.phase == "completed"


# ---------------------------------------------------------------------------
# G-S02 写事务边界：20 并发读者 × 10 轮串行写入
# ---------------------------------------------------------------------------


async def test_twenty_concurrent_readers_ten_write_rounds_zero_unrecovered_locks(
    database: DatabaseManager,
) -> None:
    """20 并发读者 + 10 轮串行写入：未恢复锁错误 0、poisoned session 复用 0。"""
    store = PublicationStore(database=database)
    await store.ensure_schema()
    await store.publish(_draft(), view_key=SCOPE.view_key)

    stop = asyncio.Event()
    read_errors: list[str] = []
    reads = 0
    seen_seq: set[int] = set()

    async def reader(index: int) -> None:
        nonlocal reads
        while not stop.is_set():
            try:
                record = await store.read_published(SCOPE.view_key)
                if record is None:
                    read_errors.append(f"reader {index}: no published head")
                else:
                    # 每次读到的都必须是**完整**版本（无撕裂：不出现半截 body）
                    assert record.snapshot_id.startswith("tw-")
                    assert record.body["snapshot_id"] == record.snapshot_id
                    assert record.body["published_view"]["snapshot_id"] == record.snapshot_id
                    assert record.seq >= 1
                    assert record.identity_rows
                    seen_seq.add(record.seq)
                    reads += 1
            except Exception as exc:  # noqa: BLE001 — 任何读者异常都是门禁失败
                read_errors.append(f"reader {index}: {type(exc).__name__}: {exc}")
                return
            await asyncio.sleep(0)

    # 同时让既有业务表也有写事务在跑（AGENTS §九.4 要求覆盖价格/事件/指标/发布头/审计）
    async def business_writer(round_index: int) -> None:
        async with database.writer_session() as session:
            session.add_all(
                [
                    # 价格
                    MarketCandle(
                        instrument_id="btc-usdt-perp",
                        timeframe="1d",
                        ts_open=AS_OF + timedelta(days=round_index),
                        open=Decimal("100"),
                        high=Decimal("101"),
                        low=Decimal("99"),
                        close=Decimal("100"),
                        volume=Decimal("1"),
                        source="publication-gate",
                    ),
                    # 事件
                    MarketEvent(
                        event_id=f"evt-gs02-{round_index}",
                        category="news",
                        title="publication gate",
                        source="test",
                        reliability="high",
                        ts_event=AS_OF + timedelta(minutes=round_index),
                    ),
                    # 指标
                    IndicatorValue(
                        instrument_id="btc-usdt-perp",
                        timeframe="1d",
                        indicator_name="sma_50",
                        params_hash="gate",
                        ts_value=AS_OF + timedelta(days=round_index),
                        value_json={"value": str(Decimal("100") + round_index)},
                    ),
                    # 审计（append-only 事实）
                    StrategyDecision(
                        decision_id=f"audit-gs02-{round_index}",
                        instrument_id="btc-usdt-perp",
                        timeframe="1d",
                        decision_ts=AS_OF + timedelta(minutes=round_index),
                        action="HOLD",
                        direction="NEUTRAL",
                        model_version="publication-gate",
                        config_version="publication-gate",
                        input_hash=f"hash-{round_index}",
                        evidence_json=[],
                        conflict_json=[],
                        action_plan_json={},
                        payload_json={},
                    ),
                ]
            )
            await session.flush()

    async with database.writer_session() as session:
        session.add(
            InstrumentRow(
                instrument_id="btc-usdt-perp",
                venue="okx",
                symbol="BTC-USDT-SWAP",
                asset_class="crypto",
                base_ccy="BTC",
                quote_ccy="USDT",
                settle_ccy="USDT",
                tick_size=Decimal("0.1"),
                lot_size=Decimal("1"),
                contract_multiplier=Decimal("0.01"),
                margin_model="LINEAR",
                metadata_json={},
            )
        )

    readers = [asyncio.create_task(reader(index)) for index in range(20)]
    writes = 0
    try:
        for round_index in range(10):
            draft = build_publication_draft(
                _workspace(bars=120 + round_index),
                input_version=f"bars:round-{round_index}",
                input_sequence=SCOPE.input_sequence + round_index * 1000,
            )
            await store.publish(draft, view_key=SCOPE.view_key)
            await business_writer(round_index)
            writes += 1
            await asyncio.sleep(0.01)
    finally:
        stop.set()
        await asyncio.gather(*readers, return_exceptions=True)

    assert read_errors == []
    assert writes == 10
    assert reads > 0
    # 读者没有看到中间态：只在 commit 之后才观察到新的 seq
    assert seen_seq and max(seen_seq) <= 10
    # writer lock 覆盖完整事务边界，因此 20 读者 + 串行写连一次锁错误都不该出现：
    # 既没有"未恢复"，也没有需要重试的原始 database is locked。
    assert store.stats["unrecovered"] == 0
    assert store.stats["lock_errors"] == 0
    assert store.stats["retried"] == 0
    assert store.stats["gate_leaks"] == 0
    assert store.stats["published_versions"] == 10
    assert database._writer_depth == 0
    assert database._ambient_writer_session is None
    assert database._writer_owner is None
    assert not database._write_lock.locked()

    # 终态：头是最新一轮的完整版本，且既有的价格/事件/指标/审计写入真的落库
    head = await _head(database)
    assert head is not None and head["seq"] == 10
    _assert_complete_publication_rows([head])
    async with database.session() as session:
        assert await session.scalar(select(func.count()).select_from(MarketCandle)) == 10
        assert await session.scalar(select(func.count()).select_from(MarketEvent)) == 10
        assert await session.scalar(select(func.count()).select_from(IndicatorValue)) == 10
        assert await session.scalar(select(func.count()).select_from(StrategyDecision)) == 10


async def test_lock_error_retries_with_a_fresh_session_and_leaves_no_poison(
    database: DatabaseManager,
) -> None:
    """写事务遇锁错误 → 用**新** session 重试成功；旧 session 不得复用。"""
    store = PublicationStore(database=database, retry_attempts=3, retry_delay_seconds=0)
    await store.ensure_schema()

    sessions_seen: list[object] = []
    original_writer_session = database.writer_session
    failures_left = 1

    class _SessionProxy:
        """只是在第一次写事务里伪造一次 OperationalError，其余委托真实 session。"""

        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        async def execute(self, *args, **kwargs):
            nonlocal failures_left
            if failures_left:
                failures_left -= 1
                from sqlalchemy.exc import OperationalError

                raise OperationalError("SELECT 1", {}, Exception("database is locked"))
            return await self._inner.execute(*args, **kwargs)

        async def flush(self):
            return await self._inner.flush()

        async def commit(self):
            return await self._inner.commit()

        async def rollback(self):
            return await self._inner.rollback()

        async def close(self):
            return await self._inner.close()

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def flaky_writer_session():
        async with original_writer_session() as session:
            sessions_seen.append(session)
            yield _SessionProxy(session)

    database.writer_session = flaky_writer_session
    try:
        outcome = await store.publish(_draft(), view_key=SCOPE.view_key)
    finally:
        database.writer_session = original_writer_session

    assert outcome.changed is True
    assert store.stats["lock_errors"] == 1
    assert store.stats["retried"] == 1
    assert store.stats["unrecovered"] == 0
    assert store.stats["gate_leaks"] == 0
    # 两次独立 writer session：第一次失败的那个没有被继续使用
    assert len(sessions_seen) == 2
    assert sessions_seen[0] is not sessions_seen[1]
    head = await _head(database)
    assert head is not None and head["seq"] == 1
    record = await store.read_published(SCOPE.view_key)
    assert record is not None and record.snapshot_id == outcome.snapshot_id


async def test_write_contention_is_reported_not_swallowed(database: DatabaseManager) -> None:
    """重试用尽 → WriteContention（记为未恢复锁错误），不返回伪成功。"""
    from contextlib import asynccontextmanager

    from sqlalchemy.exc import OperationalError

    store = PublicationStore(database=database, retry_attempts=2, retry_delay_seconds=0)
    await store.ensure_schema()
    original_writer_session = database.writer_session
    attempts = 0

    @asynccontextmanager
    async def always_locked():
        nonlocal attempts
        attempts += 1
        async with original_writer_session() as session:

            class _Locked:
                def __getattr__(self, name):
                    return getattr(session, name)

                async def execute(self, *args, **kwargs):
                    raise OperationalError("SELECT 1", {}, Exception("database is locked"))

            yield _Locked()

    database.writer_session = always_locked
    try:
        with pytest.raises(Exception) as error:
            await store.publish(_draft(), view_key=SCOPE.view_key)
    finally:
        database.writer_session = original_writer_session

    from app.services.trading_workspace.publication import WriteContention

    assert isinstance(error.value, WriteContention)
    assert attempts == 3  # 1 次 + 2 次重试
    assert store.stats["unrecovered"] == 1
    assert database._writer_depth == 0
    assert not database._write_lock.locked()
    # 失败后没有留下任何版本/头
    assert await _count(database, "SELECT COUNT(*) FROM tw_publication") == 0
    assert await _count(database, "SELECT COUNT(*) FROM tw_publish_head") == 0


async def test_compute_never_holds_the_writer_gate(database: DatabaseManager) -> None:
    """抓源/计算阶段不得持写门（T1 回归守卫）。"""
    service = WorkspaceRefreshService(database=database)
    await service.ensure_schema()
    observed: list[tuple[int, bool]] = []

    async def compute() -> WorkspaceResult:
        observed.append(
            (
                getattr(database, "_writer_depth", 0),
                database._write_lock.locked(),
            )
        )
        return _workspace()

    receipt = await service.request(SCOPE, compute)
    await service.await_job(receipt.job_id)
    assert observed == [(0, False)]


# ---------------------------------------------------------------------------
# G-S03 LKG 投影：五类失败组合
# ---------------------------------------------------------------------------

LKG_FAILURE_CASES = [
    # (case name, error code, dependencies, expected system state)
    (
        "cache_cold",
        FailureCode.CACHE_COLD.value,
        (DependencyStatus("candles", False, "cache_cold"),),
    ),
    (
        "cache_stale",
        FailureCode.CACHE_STALE.value,
        (DependencyStatus("candles", False, "cache_stale"),),
    ),
    (
        "corrupt",
        FailureCode.CACHE_CORRUPT.value,
        (DependencyStatus("candles", False, "payload_unparseable"),),
    ),
    (
        "timeout",
        FailureCode.TIMEOUT.value,
        (DependencyStatus("candles", False, "timeout"),),
    ),
    (
        "rate_limited",
        FailureCode.PROVIDER_RATE_LIMITED.value,
        (DependencyStatus("candles", False, "429"),),
    ),
    (
        "partial_dependency",
        FailureCode.PARTIAL_DEPENDENCY.value,
        (
            DependencyStatus("candles", True),
            DependencyStatus("structure", False, "structure_unavailable"),
        ),
    ),
    (
        "all_dependencies_failed",
        FailureCode.ALL_DEPENDENCIES_FAILED.value,
        (
            DependencyStatus("candles", False, "timeout"),
            DependencyStatus("structure", False, "timeout"),
            DependencyStatus("funding", False, "429"),
            DependencyStatus("options", False, "provider_unavailable"),
        ),
    ),
]

LKG_FAILURE_IDS = [case[0] for case in LKG_FAILURE_CASES]


@pytest.mark.parametrize(
    ("case_name", "error_code", "dependencies"), LKG_FAILURE_CASES, ids=LKG_FAILURE_IDS
)
async def test_lkg_is_preserved_verbatim_across_every_failure_class(
    database: DatabaseManager,
    case_name: str,
    error_code: str,
    dependencies: tuple[DependencyStatus, ...],
) -> None:
    """7 类失败（含冷/旧/坏/超时/429/部分/全失败）：LKG 保留 100%，系统态不成功化。"""
    service = WorkspaceRefreshService(database=database)
    await service.ensure_schema()

    good = await service.request(SCOPE, lambda: _await(_workspace()))
    published = await service.await_job(good.job_id)
    assert published.status == JobStatus.SUCCESS.value
    good_view = await service.served_view_for(good.job_id)
    assert good_view.market is not None
    lkg_market = json.dumps(good_view.market, sort_keys=True)
    lkg_snapshot = good_view.snapshot_id
    assert lkg_snapshot == published.snapshot_id

    async def failing() -> WorkspaceResult:
        raise RefreshFailure(error_code, f"{case_name} fixture", dependencies=dependencies)

    failed = await service.request(
        replace(SCOPE, input_version=f"bars:{case_name}"),
        failing,
    )
    failed_receipt = await service.await_job(failed.job_id)
    assert failed_receipt.status == JobStatus.FAILED.value
    assert failed_receipt.error_code == error_code
    assert failed_receipt.snapshot_id is None  # 失败回执不能带"成功快照"

    served = await service.served_view_for(failed.job_id)
    assert served.is_success is False
    assert served.served_from == "lkg"
    assert served.error_code == error_code
    assert served.market is not None
    # LKG 原文逐字节保留（含市场态与快照自身的历史可用性口径）
    assert json.dumps(served.market, sort_keys=True) == lkg_market
    assert served.snapshot_id == lkg_snapshot
    assert served.lkg_seq == 1
    # 系统态与市场态分离：失败时系统态绝不 ready
    assert served.system_state is not SystemState.READY
    assert served.dependencies == dependencies
    if error_code == FailureCode.ALL_DEPENDENCIES_FAILED.value:
        assert served.system_state is SystemState.UNAVAILABLE
    else:
        assert served.system_state is SystemState.STALE

    # 市场态里那条快照自己的可用性口径没有被系统态改写
    assert served.market["availability"] == "ready"  # type: ignore[index]


async def test_lkg_survives_a_corrupted_publication_row(database: DatabaseManager) -> None:
    """缓存坏（body 字节被篡改）→ 无可用 LKG，但也绝不返回坏数据。"""
    store = PublicationStore(database=database)
    await store.ensure_schema()
    await store.publish(_draft(), view_key=SCOPE.view_key)

    async with database.writer_session() as session:
        await session.execute(
            text("UPDATE tw_publication SET body_json = :body"),
            {"body": '{"snapshot_id": "tw-deadbeef"}'},
        )

    with pytest.raises(PublicationIntegrityError):
        await store.read_published(SCOPE.view_key)
    served = await WorkspaceRefreshService(database=database).served_view(SCOPE.view_key)
    assert served.market is None
    assert served.system_state is SystemState.MISSING
    assert served.error_code == FailureCode.CACHE_CORRUPT.value


async def test_cold_cache_never_renders_as_a_market_conclusion(database: DatabaseManager) -> None:
    """冷缓存属于系统可用性：market=None + 明确 error code，不伪造价格/方向。"""
    service = WorkspaceRefreshService(database=database)
    await service.ensure_schema()
    cold = await service.served_view(SCOPE.view_key)
    assert cold.market is None
    assert cold.system_state is SystemState.MISSING
    assert cold.error_code == FailureCode.CACHE_COLD.value
    assert cold.is_success is False


async def test_successful_job_that_cannot_reread_its_publication_is_not_a_success(
    database: DatabaseManager,
) -> None:
    """成功后读不到声明的版本 → publication_mismatch，不把旧版当成功。"""
    service = WorkspaceRefreshService(database=database)
    await service.ensure_schema()

    old = await service.request(SCOPE, lambda: _await(_workspace()))
    old_receipt = await service.await_job(old.job_id)
    assert old_receipt.status == JobStatus.SUCCESS.value

    # 构造一个"声称成功但声明了不同 snapshot"的回执
    forged = replace(
        old_receipt,
        input_version="bars:forged",
        snapshot_id="tw-00000000000000000000000000000000",
    )
    served = await service.served_view_for(old.job_id, refresh_receipt=forged)
    assert served.is_success is False
    assert served.error_code == FailureCode.PUBLICATION_MISMATCH.value
    assert served.system_state is SystemState.STALE
    assert served.market is not None  # 仍返回可核验 LKG
    assert served.served_from == "lkg"


# ---------------------------------------------------------------------------
# 与投影层/服务层的接线不变式
# ---------------------------------------------------------------------------


async def test_draft_rejects_service_projection_drift(database: DatabaseManager) -> None:
    """服务层 snapshot_id 与投影重算不一致时必须硬失败（不发布自称 id）。"""
    result = _workspace()
    tampered = replace(result, snapshot_id="tw-drifted")
    with pytest.raises(PublicationIntegrityError, match="projection recomputation"):
        build_publication_draft(tampered, input_version="bars:x")


async def test_draft_requires_evaluations_and_provenance(database: DatabaseManager) -> None:
    empty = WorkspaceResult(
        snapshot_id="tw-empty",
        as_of=AS_OF,
        opportunities=(),
        published_view=build_published_view(
            evaluations=[
                (
                    _workspace().evaluations[0],
                    "btc-usdt-perp",
                    "daily",
                    "trend_pullback",
                )
            ],
            as_of=AS_OF,
        ),
        evaluations=(),
    )
    with pytest.raises(PublicationIntegrityError, match="no evaluations"):
        build_publication_draft(empty, input_version="bars:x")


async def test_identity_json_is_stable_across_runs(database: DatabaseManager) -> None:
    """同输入两次构建：身份行与 snapshot id 逐字节一致（可回放）。"""
    first = _draft()
    second = _draft()
    assert first.snapshot_id == second.snapshot_id
    assert json.dumps(list(first.identity_rows), sort_keys=True) == json.dumps(
        list(second.identity_rows), sort_keys=True
    )
    digest = hashlib.sha256(
        json.dumps(list(first.identity_rows), sort_keys=True).encode("utf-8")
    ).hexdigest()
    assert (
        digest
        == hashlib.sha256(
            json.dumps(list(second.identity_rows), sort_keys=True).encode("utf-8")
        ).hexdigest()
    )
    assert PROJECTION_VERSION in first.body["published_view"]["opportunity_version"]


async def test_publish_rejects_a_draft_from_another_scope(database: DatabaseManager) -> None:
    """把别的标的/级别的载荷写进这个 scope 的头 → 硬拒绝（扫描/详情不串标的）。"""
    store = PublicationStore(database=database)
    await store.ensure_schema()
    draft = _draft()
    with pytest.raises(PublicationIntegrityError, match="does not match publish scope"):
        await store.publish(draft, view_key="eth-usdt-perp|daily|okx-linear-perp")
    with pytest.raises(PublicationIntegrityError, match="does not match publish scope"):
        await store.publish(draft, view_key="btc-usdt-perp|h4|okx-linear-perp")
    with pytest.raises(PublicationIntegrityError, match="invalid view_key"):
        await store.publish(draft, view_key="btc-usdt-perp|daily")
    assert await _count(database, "SELECT COUNT(*) FROM tw_publication") == 0


async def test_late_response_is_recorded_as_a_failure_not_a_success(
    database: DatabaseManager,
) -> None:
    """G-S03 晚响应：更旧输入时钟的结果被判 late_response，头保持新版。"""
    service = WorkspaceRefreshService(database=database)
    await service.ensure_schema()

    newer_scope = replace(
        SCOPE,
        input_version="bars:newer",
        input_sequence=SCOPE.input_sequence + 5000,
    )
    first = await service.request(newer_scope, lambda: _await(_workspace(level="121.0")))
    published = await service.await_job(first.job_id)
    assert published.status == JobStatus.SUCCESS.value

    old_scope = replace(SCOPE, input_version="bars:older", input_sequence=SCOPE.input_sequence)
    late = await service.request(old_scope, lambda: _await(_workspace(level="130.0")))
    late_receipt = await service.await_job(late.job_id)
    assert late_receipt.status == JobStatus.FAILED.value
    assert late_receipt.error_code == FailureCode.LATE_RESPONSE.value

    served = await service.served_view_for(late.job_id)
    assert served.is_success is False
    assert served.served_from == "lkg"
    assert served.system_state is SystemState.STALE
    assert served.snapshot_id == published.snapshot_id  # 旧结果没有覆盖新版
    assert served.error_code == FailureCode.LATE_RESPONSE.value


async def test_cancelled_refresh_keeps_lkg_and_shows_cancelled(database: DatabaseManager) -> None:
    """中断/离页：任务取消后 LKG 保留，回执标 cancelled，不留下活动任务。"""
    service = WorkspaceRefreshService(database=database)
    await service.ensure_schema()

    good = await service.request(SCOPE, lambda: _await(_workspace()))
    published = await service.await_job(good.job_id)
    assert published.status == JobStatus.SUCCESS.value

    started = asyncio.Event()

    async def hangs() -> WorkspaceResult:
        started.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    pending = await service.request(replace(SCOPE, input_version="bars:cancelled"), hangs)
    await asyncio.wait_for(started.wait(), timeout=5)
    await service.shutdown()

    cancelled = await service.receipt(pending.job_id)
    assert cancelled is not None
    assert cancelled.status == JobStatus.FAILED.value
    assert cancelled.error_code == FailureCode.CANCELLED.value
    assert (
        await _count(
            database, "SELECT COUNT(*) FROM tw_refresh_job WHERE status IN ('queued','running')"
        )
        == 0
    )

    served = await service.served_view_for(pending.job_id)
    assert served.market is not None
    assert served.served_from == "lkg"
    assert served.snapshot_id == published.snapshot_id
    assert served.system_state is SystemState.STALE
    assert served.is_success is False


async def test_unchanged_content_aligns_head_input_version_for_consumer_reread(
    database: DatabaseManager,
) -> None:
    """无新业务内容：不新建版本，但消费方重读仍能看到回执声明的输入版本。"""
    service = WorkspaceRefreshService(database=database)
    await service.ensure_schema()

    first = await service.request(SCOPE, lambda: _await(_workspace()))
    first_receipt = await service.await_job(first.job_id)
    assert first_receipt.snapshot_id is not None

    same_content_scope = replace(SCOPE, input_version="bars:same-content-new-clock")
    second = await service.request(same_content_scope, lambda: _await(_workspace()))
    second_receipt = await service.await_job(second.job_id)
    assert second_receipt.status == JobStatus.SUCCESS.value
    assert second_receipt.snapshot_id == first_receipt.snapshot_id  # 业务内容未变

    record = await service.store.read_published(SCOPE.view_key)
    assert record is not None
    assert record.seq == 1  # 没有推进版本号
    assert await _count(database, "SELECT COUNT(*) FROM tw_publication") == 1
    # 头的输入身份已对齐到最新一次可核验输入
    assert record.input_version == "bars:same-content-new-clock"
    # 版本本身的输入身份仍是第一次算出来的那条（审计可追溯）
    assert record.body_input_version == SCOPE.input_version
    # 因此消费方重读仍然是成功的
    served = await service.served_view_for(second.job_id)
    assert served.is_success is True


# ---------------------------------------------------------------------------
# helper：把同步结果包成 awaitable（保持 compute 签名统一）
# ---------------------------------------------------------------------------


async def _await(value):
    return value


async def test_assembly_rejection_is_recorded_with_stable_reason_code(
    database: DatabaseManager,
) -> None:
    """装配业务拒绝（缺行情/不可核验/混源）透出稳定 reason code，不冒充内部错误。

    C71 发布读模型：后台任务失败回执的 error_code 就是装配层 code，
    前端按缺口渲染。
    """
    from app.services.trading_workspace.history_assembly import HistoryAssemblyError

    service = WorkspaceRefreshService(database=database)
    await service.ensure_schema()

    async def no_data() -> WorkspaceResult:
        raise HistoryAssemblyError("no_closed_candles", "后台任务仍无已闭合 K 线")

    receipt = await service.request(SCOPE, no_data)
    done = await service.await_job(receipt.job_id)
    assert done.status == JobStatus.FAILED.value
    assert done.error_code == "no_closed_candles"
    assert done.error == "后台任务仍无已闭合 K 线"


async def test_publish_records_judgments_idempotently(
    database: DatabaseManager,
) -> None:
    """J1 留存（C67）：发布成功同事务写 tw_judgment，每条机会一条；
    同一快照重复发布不 duplicat（修订追加新快照行）。
    """
    service = WorkspaceRefreshService(database=database)
    await service.ensure_schema()

    receipt = await service.request(SCOPE, lambda: _await(_workspace()))
    done = await service.await_job(receipt.job_id)
    assert done.status == JobStatus.SUCCESS.value
    assert done.snapshot_id is not None

    first = await _count(
        database,
        "SELECT COUNT(*) FROM tw_judgment WHERE snapshot_id = :snap",
        snap=done.snapshot_id,
    )
    assert first >= 1

    # 同一输入重复请求：去重复用同一任务，不新增 judgment 行。
    again = await service.request(SCOPE, lambda: _await(_workspace()))
    again_done = await service.await_job(again.job_id)
    assert again_done.snapshot_id == done.snapshot_id
    second = await _count(
        database,
        "SELECT COUNT(*) FROM tw_judgment WHERE snapshot_id = :snap",
        snap=done.snapshot_id,
    )
    assert second == first
