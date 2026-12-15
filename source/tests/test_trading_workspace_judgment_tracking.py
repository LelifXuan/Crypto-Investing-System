"""J1 判断留存 + 后台追踪 + 演变（C67 零手填复盘）。

本文件钉住的是**合同**，不是实现细节：

1. **自动留存**：发布成功即在同事务内落 ``tw_judgment``（不需要用户打开页面、
   也不需要用户点保存）。
2. **幂等**：同快照同机会只一条；重复发布/重复追踪不双记。
3. **修订链**：跨快照的实质修订追加新行并用 ``prior_judgment_id`` 链接；条件
   未变的重发布标 ``republished`` 且保留前版链接。
4. **冻结完整**：目标、到期（按级别 K 线根数）、规则版本、费用/数量的 unknown
   原因、证据、数据新鲜度都在留存时固化——**未知必须带原因**，不阻塞追踪，
   也不编造金额 PnL。
5. **后台追踪**：触发 / 过期未触发 / 失效 / 目标 / 止损全部由后续**已闭合**
   K 线推进；页面关闭不影响（worker 是独立任务），重启后从游标恢复。
6. **歧义不挑有利路径**：一根 K 线同时跨过止损与目标 ⇒ ``path_ambiguous``，
   绝不记 ``target_hit``。
7. **GET 只读**：演变查询不写任何行（行数与游标在调用前后一致）。
8. **零手填**：不存在任何要求用户补录系统已知字段的代码路径（静态断言）。
"""

from __future__ import annotations

import inspect
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import text

from app.core.config import settings
from app.core.db import DatabaseManager
from app.schemas.trading_workspace import Instrument, Market
from app.services.trading_workspace.profiles import get_profile
from app.services.trading_workspace.publication import (
    JUDGMENT_KIND_EXPIRED_NO_TRIGGER,
    JUDGMENT_KIND_INVALIDATED,
    JUDGMENT_KIND_PATH_AMBIGUOUS,
    JUDGMENT_KIND_STOP_HIT,
    JUDGMENT_KIND_TARGET_HIT,
    JUDGMENT_KIND_TRIGGERED,
    JUDGMENT_SCHEMA_VERSION,
    JUDGMENT_TRACK_KINDS,
    JUDGMENT_TRACKING_VERSION,
    JudgmentBar,
    JudgmentConditions,
    JudgmentTracker,
    PublicationStore,
    RefreshScope,
    WorkspaceRefreshService,
    evaluate_judgment_bar,
    freeze_judgment_payload,
    judgment_conditions_from_row,
)
from app.services.trading_workspace.service import WorkspaceResult, evaluate_workspace

AS_OF = datetime(2026, 11, 16, 8, 0, tzinfo=UTC)
ECHO_SCOPE = RefreshScope(
    instrument_id="btc-usdt-perp",
    horizon="daily",
    product="okx-linear-perp",
    input_version="bars:2026-11-16T00:00:00Z",
    input_sequence=1_763_000_000_000,
)


# ---------------------------------------------------------------------------
# fixtures / 构造器
# ---------------------------------------------------------------------------


@pytest.fixture
async def database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> DatabaseManager:
    """独立临时 SQLite（WAL + busy_timeout 与生产同一路径）。"""
    db_path = tmp_path / "judgment.db"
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


def _workspace(*, level: str = "120.0", structure: str = "up") -> WorkspaceResult:
    return evaluate_workspace(
        instrument=_instrument(),
        profile=get_profile("crypto_daily"),
        as_of=AS_OF,
        candles=_candles(),
        trend=structure,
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


def _workspace_at(as_of: datetime, *, level: str = "120.0") -> WorkspaceResult:
    """同条件、不同 ``as_of``（制造新快照 id 而不改变判定内容）。"""
    return evaluate_workspace(
        instrument=_instrument(),
        profile=get_profile("crypto_daily"),
        as_of=as_of,
        candles=_candles(),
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


async def _await(value):
    return value


async def _count(database: DatabaseManager, sql: str, **params) -> int:
    async with database.session() as session:
        return int((await session.execute(text(sql), params)).scalar() or 0)


async def _publish(
    service: WorkspaceRefreshService,
    *,
    level: str = "120.0",
    input_version: str | None = None,
    structure: str = "up",
) -> str:
    """跑一次完整刷新（发布 + 同事务留存判断），返回 snapshot_id。"""
    scope = (
        ECHO_SCOPE
        if input_version is None
        else RefreshScope(
            instrument_id=ECHO_SCOPE.instrument_id,
            horizon=ECHO_SCOPE.horizon,
            product=ECHO_SCOPE.product,
            input_version=input_version,
            input_sequence=ECHO_SCOPE.input_sequence + 1,
        )
    )
    receipt = await service.request(
        scope, lambda: _await(_workspace(level=level, structure=structure))
    )
    done = await service.await_job(receipt.job_id)
    assert done.status == "success", done.error
    assert done.snapshot_id is not None
    return done.snapshot_id


async def _judgment_rows(database: DatabaseManager, snapshot_id: str) -> list[dict]:
    async with database.session() as session:
        rows = (
            (
                await session.execute(
                    text("SELECT * FROM tw_judgment WHERE snapshot_id = :snap ORDER BY rowid"),
                    {"snap": snapshot_id},
                )
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


async def _insert_judgment(
    database: DatabaseManager,
    *,
    judgment_id: str = "snap-1#opp-1",
    direction: str = "long",
    trigger: str = '{"entry_zone_low": "100", "entry_zone_high": "101"}',
    invalidation: str = '{"protective_stop": "99"}',
    targets: str = '["110"]',
    expiry_bars: int = 20,
    state: str = "watching",
    as_of: datetime | None = None,
) -> None:
    """直接落一条留存判断 + 游标（绕开发布，专注追踪语义）。"""
    published_as_of = as_of or AS_OF
    async with database.writer_session() as session:
        await session.execute(
            text(
                "INSERT OR IGNORE INTO tw_judgment (judgment_id, snapshot_id, view_key, "
                "instrument_id, horizon, opportunity_id, episode_id, direction, setup, "
                "state, trigger_json, invalidation_json, as_of, published_at, "
                "targets_json, expiry_bars, expiry_rule, rules_version, "
                "timeline_version, projection_version, content_sha256) VALUES "
                "(:jid, :snapshot, 'btc-usdt-perp|daily|okx-linear-perp', 'btc-usdt-perp', "
                "'daily', 'opp-1', 'ep-1', :direction, 'trend_pullback', :state, "
                ":trigger, :invalidation, :as_of, :as_of, :targets, :expiry_bars, "
                "'explicit', 'rules-v1', 'timeline-v1', 'projection-v1', 'sha')"
            ),
            {
                "jid": judgment_id,
                "snapshot": judgment_id.split("#")[0],
                "direction": direction,
                "state": state,
                "trigger": trigger,
                "invalidation": invalidation,
                "targets": targets,
                "expiry_bars": expiry_bars,
                "as_of": published_as_of.isoformat(),
            },
        )
        await session.execute(
            text(
                "INSERT OR IGNORE INTO tw_judgment_tracking (judgment_id, opportunity_id, "
                "instrument_id, horizon, status, phase, bars_processed, bar_interval, "
                "expiry_bars, expiry_rule, updated_at) VALUES "
                "(:jid, 'opp-1', 'btc-usdt-perp', 'daily', 'pending', 'watching', 0, "
                "'1d', :expiry_bars, 'explicit', :as_of)"
            ),
            {
                "jid": judgment_id,
                "expiry_bars": expiry_bars,
                "as_of": published_as_of.isoformat(),
            },
        )


def _bars(specs: list[tuple[str, str, str, str]]) -> list[JudgmentBar]:
    """``specs`` 每项 = (日期, high, low, close)，日线，UTC。"""
    out: list[JudgmentBar] = []
    for day, high, low, close in specs:
        open_at = datetime.fromisoformat(day).replace(tzinfo=UTC)
        out.append(
            JudgmentBar(
                open_ms=int(open_at.timestamp() * 1000),
                open_at=open_at,
                close_at=open_at + timedelta(days=1),
                high=Decimal(high),
                low=Decimal(low),
                close=Decimal(close),
                source="okx:candles",
            )
        )
    return out


async def _events(database: DatabaseManager, judgment_id: str = "snap-1#opp-1") -> list[dict]:
    async with database.session() as session:
        rows = (
            (
                await session.execute(
                    text(
                        "SELECT * FROM tw_judgment_event WHERE judgment_id = :jid "
                        "ORDER BY bar_open_ms"
                    ),
                    {"jid": judgment_id},
                )
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# 1. 自动留存（无需用户动作）
# ---------------------------------------------------------------------------


async def test_publish_retains_judgments_without_user_action(
    database: DatabaseManager,
) -> None:
    """发布一次 → tw_judgment 自动出现（无 GET、无用户保存）。"""
    service = WorkspaceRefreshService(database=database)
    await service.ensure_schema()
    snapshot_id = await _publish(service)

    rows = await _judgment_rows(database, snapshot_id)
    assert len(rows) >= 1
    for row in rows:
        assert row["opportunity_id"]
        assert row["direction"] in {"long", "short"}
        assert row["trigger_json"]
        assert row["invalidation_json"]
        # 冻结列必须在同一事务里就位
        assert row["targets_json"] is not None
        assert row["expiry_bars"] == 20
        assert row["rules_version"] == "trading-workspace-setups-v1"
        assert row["content_sha256"]
    # 追踪游标同事务建好（后台 worker 才有东西可推进）
    async with database.session() as session:
        tracking = (
            (
                await session.execute(
                    text(
                        "SELECT judgment_id, status, phase FROM tw_judgment_tracking "
                        "WHERE opportunity_id IN "
                        "(SELECT opportunity_id FROM tw_judgment WHERE snapshot_id = :snap)"
                    ),
                    {"snap": snapshot_id},
                )
            )
            .mappings()
            .all()
        )
    assert len(tracking) == len(rows)
    for row in tracking:
        assert row["status"] in {"pending", "terminal"}


async def test_unknown_values_are_recorded_with_reason_not_blocking(
    database: DatabaseManager,
) -> None:
    """缺数量/费用规则 ⇒ 如实 unknown + 理由，判断照常留存（不阻塞、不编造 PnL）。"""
    service = WorkspaceRefreshService(database=database)
    await service.ensure_schema()
    snapshot_id = await _publish(service)

    rows = await _judgment_rows(database, snapshot_id)
    row = rows[0]
    import json as _json

    sizing = _json.loads(row["sizing_json"])
    costs = _json.loads(row["cost_assumptions_json"])
    freshness = _json.loads(row["data_freshness_json"])
    # 数量/杠杆缺失：complete=False + 明确原因；**没有**任何金额字段被补 0
    assert sizing["complete"] is False
    assert "sizing_unknown" in sizing["blocked_reasons"]
    assert sizing["quantity"] is None
    assert sizing["risk_budget"] is None
    # 费用规则缺失：不声称已校准，且禁止输出净收益
    assert costs["complete"] is False
    assert "costs_unknown" in costs["blocked_reasons"]
    # 未知原因集中记录（前端直接渲染）
    assert "sizing_unknown" in freshness["unknown_reasons"]
    assert "costs_unknown" in freshness["unknown_reasons"]
    # 没有任何净收益/金额字段
    assert "net_return" not in row
    assert "pnl" not in " ".join(k for k in row if k != "targets_json")


# ---------------------------------------------------------------------------
# 2. 幂等 + 修订链
# ---------------------------------------------------------------------------


async def test_same_snapshot_same_opportunity_yields_one_row(
    database: DatabaseManager,
) -> None:
    """同快照同机会：重复发布/重复请求只一行（UNIQUE + INSERT OR IGNORE）。"""
    service = WorkspaceRefreshService(database=database)
    await service.ensure_schema()
    snapshot_id = await _publish(service)
    first = await _judgment_rows(database, snapshot_id)

    # 同输入再请求：去重复用任务，不改历史
    before = await _count(
        database, "SELECT COUNT(*) FROM tw_judgment WHERE snapshot_id = :snap", snap=snapshot_id
    )
    again = await _publish(service)
    assert again == snapshot_id
    after = await _count(
        database, "SELECT COUNT(*) FROM tw_judgment WHERE snapshot_id = :snap", snap=snapshot_id
    )
    assert after == before == len(first)
    # 唯一约束在库层兜底：同 (snapshot, opportunity) 不可能两条
    duplicates = await _count(
        database,
        "SELECT COUNT(*) FROM (SELECT snapshot_id, opportunity_id, COUNT(*) AS n "
        "FROM tw_judgment GROUP BY snapshot_id, opportunity_id HAVING n > 1)",
    )
    assert duplicates == 0


async def test_substantive_revision_appends_and_links_prior(
    database: DatabaseManager,
) -> None:
    """实质修订（条件变化）⇒ 新行 + prior_judgment_id 指向上一版。"""
    from app.services.trading_workspace.publication import build_publication_draft

    store = PublicationStore(database=database)
    await store.ensure_schema()
    # 用 as_of 推进制造新快照（内容身份含 as_of），保持同一标的/机会集合：
    # 这样既有"新快照"，又能观察到机会级内容是否真的变了。
    first = await store.publish(
        build_publication_draft(_workspace(), input_version="bars:v1", input_sequence=1),
        view_key=ECHO_SCOPE.view_key,
    )
    second = await store.publish(
        build_publication_draft(
            _workspace_at(AS_OF + timedelta(days=1)), input_version="bars:v2", input_sequence=2
        ),
        view_key=ECHO_SCOPE.view_key,
    )
    assert second.snapshot_id != first.snapshot_id
    first_rows = {
        row["opportunity_id"]: row for row in await _judgment_rows(database, first.snapshot_id)
    }
    second_rows = await _judgment_rows(database, second.snapshot_id)
    assert second_rows

    for row in second_rows:
        prior = first_rows[row["opportunity_id"]]
        # 同机会必链到前版（链完整）；是否"实质"由内容摘要决定。
        assert row["prior_judgment_id"] == prior["judgment_id"]
        if row["content_sha256"] == prior["content_sha256"]:
            assert row["revision_kind"] == "republished"
        else:
            assert row["revision_kind"] == "substantive"
        # 历史行原样保留（append-only）
        assert prior["content_sha256"] == first_rows[row["opportunity_id"]]["content_sha256"]
    kinds = {row["revision_kind"] for row in second_rows}
    assert kinds <= {"substantive", "republished"}


async def test_conditions_unchanged_is_republished_not_substantive(
    database: DatabaseManager,
) -> None:
    """条件完全没变（只有 as_of 前进）⇒ 新快照行标 republished，不冒充实质修订。"""
    from app.services.trading_workspace.publication import build_publication_draft

    store = PublicationStore(database=database)
    await store.ensure_schema()
    first = await store.publish(
        build_publication_draft(_workspace(), input_version="bars:v1", input_sequence=1),
        view_key=ECHO_SCOPE.view_key,
    )
    second = await store.publish(
        build_publication_draft(
            _workspace_at(AS_OF + timedelta(minutes=5)),
            input_version="bars:v2",
            input_sequence=2,
        ),
        view_key=ECHO_SCOPE.view_key,
    )
    assert second.snapshot_id != first.snapshot_id
    rows = await _judgment_rows(database, second.snapshot_id)
    assert rows
    assert {row["revision_kind"] for row in rows} == {"republished"}
    assert all(row["prior_judgment_id"] for row in rows)


async def test_changed_zone_is_substantive_revision(
    database: DatabaseManager,
) -> None:
    """冻结几何真的变了（结构位移动）⇒ 新行标 substantive 且链到前版。"""
    from app.services.trading_workspace.publication import build_publication_draft

    store = PublicationStore(database=database)
    await store.ensure_schema()
    first = await store.publish(
        build_publication_draft(_workspace(), input_version="bars:v1", input_sequence=1),
        view_key=ECHO_SCOPE.view_key,
    )
    second = await store.publish(
        build_publication_draft(
            # 结构位从 120 移到 105：入场区随之移动（同一机会、条件真变了）。
            _workspace(level="105.0"),
            input_version="bars:v2",
            input_sequence=2,
        ),
        view_key=ECHO_SCOPE.view_key,
    )
    assert second.snapshot_id != first.snapshot_id
    first_rows = {
        row["opportunity_id"]: row for row in await _judgment_rows(database, first.snapshot_id)
    }
    second_rows = await _judgment_rows(database, second.snapshot_id)
    kinds = {row["revision_kind"] for row in second_rows}
    # 至少有一条真的变了；未变的仍然链到前版但标 republished。
    assert "substantive" in kinds
    for row in second_rows:
        prior = first_rows[row["opportunity_id"]]
        assert row["prior_judgment_id"] == prior["judgment_id"]
        if row["content_sha256"] != prior["content_sha256"]:
            assert row["revision_kind"] == "substantive"
        else:
            assert row["revision_kind"] == "republished"


async def test_prior_revision_history_is_never_overwritten(
    database: DatabaseManager,
) -> None:
    """三次发布后，最早一版的条件原封不动（不改写过去）。"""
    from app.services.trading_workspace.publication import build_publication_draft

    store = PublicationStore(database=database)
    await store.ensure_schema()
    snapshots = []
    for index in range(3):
        outcome = await store.publish(
            build_publication_draft(
                _workspace_at(AS_OF + timedelta(days=index)),
                input_version=f"bars:v{index}",
                input_sequence=index + 1,
            ),
            view_key=ECHO_SCOPE.view_key,
        )
        snapshots.append(outcome.snapshot_id)
    assert len(set(snapshots)) == 3

    async with database.session() as session:
        history = (
            (
                await session.execute(
                    text(
                        "SELECT judgment_id, snapshot_id, trigger_json, revision_kind, "
                        "prior_judgment_id FROM tw_judgment WHERE opportunity_id = :oid "
                        "ORDER BY published_at, rowid"
                    ),
                    {"oid": "opp:btc-usdt-perp:daily:trend_pullback:long"},
                )
            )
            .mappings()
            .all()
        )
    assert len(history) >= 3
    assert [row["snapshot_id"] for row in history[:3]] == snapshots
    # 第一版没有前版；之后每一版都指向紧邻的上一版（链连续，不跳版）
    assert history[0]["prior_judgment_id"] is None
    for previous, current in zip(history, history[1:], strict=False):
        assert current["prior_judgment_id"] == previous["judgment_id"]


# ---------------------------------------------------------------------------
# 3. 后台追踪：纯函数口径
# ---------------------------------------------------------------------------


def test_trigger_detected_from_later_closed_bar() -> None:
    conditions = JudgmentConditions(
        direction="long",
        entry_low=Decimal("100"),
        entry_high=Decimal("101"),
        stop=Decimal("99"),
        targets=(Decimal("110"),),
        expiry_bars=20,
    )
    bar = _bars([("2026-11-17", "101.5", "100.2", "100.8")])[0]
    outcome = evaluate_judgment_bar(conditions, bar, phase="watching", bars_since_publish=1)
    assert outcome.kind == JUDGMENT_KIND_TRIGGERED
    assert outcome.phase == "triggered"


def test_expiry_without_trigger() -> None:
    conditions = JudgmentConditions(
        direction="long",
        entry_low=Decimal("100"),
        entry_high=Decimal("101"),
        stop=Decimal("99"),
        targets=(Decimal("110"),),
        expiry_bars=5,
    )
    bar = _bars([("2026-11-17", "106", "103", "105")])[0]
    outcome = evaluate_judgment_bar(conditions, bar, phase="watching", bars_since_publish=5)
    assert outcome.kind == JUDGMENT_KIND_EXPIRED_NO_TRIGGER


def test_invalidation_before_entry() -> None:
    conditions = JudgmentConditions(
        direction="long",
        entry_low=Decimal("100"),
        entry_high=Decimal("101"),
        stop=Decimal("99"),
        targets=(Decimal("110"),),
        expiry_bars=20,
    )
    bar = _bars([("2026-11-17", "100", "98.5", "99")])[0]
    outcome = evaluate_judgment_bar(conditions, bar, phase="watching", bars_since_publish=3)
    assert outcome.kind == JUDGMENT_KIND_INVALIDATED


def test_target_hit_after_trigger() -> None:
    conditions = JudgmentConditions(
        direction="long",
        entry_low=Decimal("100"),
        entry_high=Decimal("101"),
        stop=Decimal("99"),
        targets=(Decimal("110"),),
        expiry_bars=20,
    )
    bar = _bars([("2026-11-19", "112", "105", "111")])[0]
    outcome = evaluate_judgment_bar(conditions, bar, phase="triggered", bars_since_publish=4)
    assert outcome.kind == JUDGMENT_KIND_TARGET_HIT


def test_stop_hit_after_trigger() -> None:
    conditions = JudgmentConditions(
        direction="long",
        entry_low=Decimal("100"),
        entry_high=Decimal("101"),
        stop=Decimal("99"),
        targets=(Decimal("110"),),
        expiry_bars=20,
    )
    bar = _bars([("2026-11-19", "104", "98.5", "99")])[0]
    outcome = evaluate_judgment_bar(conditions, bar, phase="triggered", bars_since_publish=4)
    assert outcome.kind == JUDGMENT_KIND_STOP_HIT


def test_ambiguous_bar_records_interval_not_favourable_path() -> None:
    """一根 K 线同时跨过止损与目标 ⇒ path_ambiguous + 区间，绝不记 target_hit。"""
    conditions = JudgmentConditions(
        direction="long",
        entry_low=Decimal("100"),
        entry_high=Decimal("101"),
        stop=Decimal("99"),
        targets=(Decimal("110"),),
        expiry_bars=20,
    )
    bar = _bars([("2026-11-19", "112", "98", "105")])[0]
    outcome = evaluate_judgment_bar(conditions, bar, phase="triggered", bars_since_publish=4)
    assert outcome.kind == JUDGMENT_KIND_PATH_AMBIGUOUS
    assert outcome.kind != JUDGMENT_KIND_TARGET_HIT
    assert outcome.terminal is True
    # 区间必须可审计：起止时刻 + 该根 high/low + 两个价位
    detail = outcome.detail
    assert detail["bar_open_at"].startswith("2026-11-19")
    assert detail["bar_close_at"].startswith("2026-11-20")
    assert detail["bar_high"] == "112"
    assert detail["bar_low"] == "98"
    assert detail["stop"] == "99"
    assert detail["target"] == "110"
    assert detail["reason"] == "stop_and_target_in_same_bar"


def test_short_direction_mirrors_long() -> None:
    conditions = JudgmentConditions(
        direction="short",
        entry_low=Decimal("100"),
        entry_high=Decimal("101"),
        stop=Decimal("102"),
        targets=(Decimal("90"),),
        expiry_bars=20,
    )
    trigger = _bars([("2026-11-17", "100.5", "99.5", "100")])[0]
    assert (
        evaluate_judgment_bar(conditions, trigger, phase="watching", bars_since_publish=1).kind
        == JUDGMENT_KIND_TRIGGERED
    )
    target = _bars([("2026-11-19", "95", "89", "90")])[0]
    assert (
        evaluate_judgment_bar(conditions, target, phase="triggered", bars_since_publish=3).kind
        == JUDGMENT_KIND_TARGET_HIT
    )
    stop = _bars([("2026-11-19", "103", "99", "102.5")])[0]
    assert (
        evaluate_judgment_bar(conditions, stop, phase="triggered", bars_since_publish=3).kind
        == JUDGMENT_KIND_STOP_HIT
    )


def test_missing_entry_zone_never_fabricates_an_outcome() -> None:
    """冻结时没有入场区 ⇒ 触发不可判定，绝不按价格走势补一个结局。"""
    conditions = JudgmentConditions(
        direction="long",
        entry_low=None,
        entry_high=None,
        stop=Decimal("99"),
        targets=(Decimal("110"),),
        expiry_bars=5,
    )
    bar = _bars([("2026-11-17", "112", "98", "111")])[0]
    outcome = evaluate_judgment_bar(conditions, bar, phase="watching", bars_since_publish=5)
    assert outcome.kind is None
    assert outcome.detail["reason"] == "entry_zone_not_frozen"


async def test_tracker_pauses_untrackable_judgment_instead_of_spinning(
    database: DatabaseManager,
) -> None:
    """没有冻结入场区 ⇒ 标 paused（缺可判定输入），不再每轮空转。"""
    store = PublicationStore(database=database)
    await store.ensure_schema()
    await _insert_judgment(
        database,
        trigger="{}",  # 没有入场区
        invalidation='{"protective_stop": "99"}',
    )
    tracker = JudgmentTracker(store)
    result = await tracker.track_judgment(
        "snap-1#opp-1",
        _bars([("2026-11-17", "112", "98", "111")]),
    )
    assert result["applied_bars"] == 0
    assert result["events"] == []
    assert result["paused_reason"] == "entry_zone_not_frozen"
    row = await tracker.tracking("snap-1#opp-1")
    assert row is not None
    assert row["status"] == "paused"
    # 不再出现在待推进集合里（否则 worker 会永久空转）
    assert await tracker.pending_rows() == []


# ---------------------------------------------------------------------------
# 4. 后台追踪：持久化、幂等、恢复
# ---------------------------------------------------------------------------


async def test_tracker_persists_trigger_event_from_closed_bars(
    database: DatabaseManager,
) -> None:
    """追踪器把触发动作为事实落库（含 K 线区间与价格来源）。"""
    store = PublicationStore(database=database)
    await store.ensure_schema()
    await _insert_judgment(database)
    tracker = JudgmentTracker(store)

    result = await tracker.track_judgment(
        "snap-1#opp-1",
        _bars([("2026-11-17", "101.5", "100.2", "100.8")]),
        price_source="okx:candles",
    )
    assert result["applied_bars"] == 1
    assert result["phase"] == "triggered"
    events = await _events(database)
    assert [event["kind"] for event in events] == [JUDGMENT_KIND_TRIGGERED]
    assert events[0]["bar_high_text"] == "101.5"
    assert events[0]["bar_low_text"] == "100.2"
    assert events[0]["bar_open_at"].startswith("2026-11-17")
    assert events[0]["price_source"] == "okx:candles"
    assert events[0]["rule_version"] == JUDGMENT_TRACKING_VERSION
    tracking = await tracker.tracking("snap-1#opp-1")
    assert tracking is not None
    assert tracking["phase"] == "triggered"
    assert tracking["cursor_bar_open_ms"] == events[0]["bar_open_ms"]
    assert tracking["bars_processed"] == 1


async def test_tracker_persists_expiry_without_trigger(
    database: DatabaseManager,
) -> None:
    """等待窗口用尽仍无触发 ⇒ 落 expired_no_trigger（终态，不再继续追）。"""
    store = PublicationStore(database=database)
    await store.ensure_schema()
    await _insert_judgment(database, expiry_bars=2)
    tracker = JudgmentTracker(store)
    result = await tracker.track_judgment(
        "snap-1#opp-1",
        _bars(
            [
                ("2026-11-17", "106", "103", "105"),  # 远离入场区
                ("2026-11-18", "107", "104", "106"),  # 第 2 根：等待窗口用尽
            ]
        ),
    )
    assert result["terminal_kind"] == JUDGMENT_KIND_EXPIRED_NO_TRIGGER
    events = await _events(database)
    assert [event["kind"] for event in events] == [JUDGMENT_KIND_EXPIRED_NO_TRIGGER]
    assert events[0]["bar_open_at"].startswith("2026-11-18")
    assert "expiry_bars" in events[0]["detail_json"]


async def test_tracker_persists_path_ambiguous_with_interval(
    database: DatabaseManager,
) -> None:
    """同根跨止损+目标 ⇒ 落 path_ambiguous（含区间），不落 target_hit。"""
    store = PublicationStore(database=database)
    await store.ensure_schema()
    await _insert_judgment(database)
    tracker = JudgmentTracker(store)
    result = await tracker.track_judgment(
        "snap-1#opp-1",
        _bars(
            [
                ("2026-11-17", "101.5", "100.2", "100.8"),  # trigger
                ("2026-11-18", "112", "98", "105"),  # 同根跨目标与止损
            ]
        ),
    )
    assert result["terminal_kind"] == JUDGMENT_KIND_PATH_AMBIGUOUS
    kinds = [event["kind"] for event in await _events(database)]
    assert kinds == [JUDGMENT_KIND_TRIGGERED, JUDGMENT_KIND_PATH_AMBIGUOUS]
    assert JUDGMENT_KIND_TARGET_HIT not in kinds
    events = await _events(database)
    ambiguous = [event for event in events if event["kind"] == JUDGMENT_KIND_PATH_AMBIGUOUS][0]
    import json as _json

    detail = _json.loads(ambiguous["detail_json"])
    assert detail["reason"] == "stop_and_target_in_same_bar"
    assert detail["bar_open_at"].startswith("2026-11-18")
    assert detail["bar_close_at"].startswith("2026-11-19")
    assert detail["bar_high"] == "112"
    assert detail["bar_low"] == "98"


async def test_tracker_is_idempotent_across_repeated_runs(
    database: DatabaseManager,
) -> None:
    """同一批 K 线跑两遍 ⇒ 一条事实（同 judgment + 同 bar 最多一条）。"""
    store = PublicationStore(database=database)
    await store.ensure_schema()
    await _insert_judgment(database)
    tracker = JudgmentTracker(store)
    bars = _bars(
        [
            ("2026-11-17", "101.5", "100.2", "100.8"),  # trigger
            ("2026-11-18", "112", "104", "111"),  # target
        ]
    )
    first = await tracker.track_judgment("snap-1#opp-1", bars)
    assert len(first["events"]) == 2
    second = await tracker.track_judgment("snap-1#opp-1", bars)
    assert second["applied_bars"] == 0
    assert second["events"] == []
    events = await _events(database)
    assert [event["kind"] for event in events] == [
        JUDGMENT_KIND_TRIGGERED,
        JUDGMENT_KIND_TARGET_HIT,
    ]
    assert await _count(database, "SELECT COUNT(*) FROM tw_judgment_event") == 2


async def test_tracker_stops_at_terminal_and_ignores_later_bars(
    database: DatabaseManager,
) -> None:
    """终态之后不再追加事实（不允许"复活"或二次结算）。"""
    store = PublicationStore(database=database)
    await store.ensure_schema()
    await _insert_judgment(database)
    tracker = JudgmentTracker(store)
    await tracker.track_judgment("snap-1#opp-1", _bars([("2026-11-17", "100", "98.5", "99")]))
    assert [event["kind"] for event in await _events(database)] == [JUDGMENT_KIND_INVALIDATED]
    result = await tracker.track_judgment(
        "snap-1#opp-1", _bars([("2026-11-18", "115", "108", "114")])
    )
    assert result["applied_bars"] == 0
    assert len(await _events(database)) == 1


async def test_tracker_ignores_bars_at_or_before_publish_as_of(
    database: DatabaseManager,
) -> None:
    """发布当根及更早的 K 线不是"后续行情"，不得被当作事后证据。"""
    store = PublicationStore(database=database)
    await store.ensure_schema()
    await _insert_judgment(database, targets='["110"]')
    tracker = JudgmentTracker(store)
    # AS_OF 是 2026-11-16T08:00Z；11-16 那根在 11-16T00:00 开盘、11-17 收盘，
    # close_at > AS_OF —— 属于"发布之后才闭合"，必须纳入。
    # 而 11-15 那根在 AS_OF 之前已闭合，必须忽略。
    result = await tracker.track_judgment(
        "snap-1#opp-1",
        _bars(
            [
                ("2026-11-15", "101", "100", "100.5"),  # 已被判断看到过 → 忽略
                ("2026-11-16", "101.5", "100.2", "100.8"),  # 发布后闭合 → 触发
            ]
        ),
    )
    assert result["applied_bars"] == 1
    events = await _events(database)
    assert len(events) == 1
    assert events[0]["bar_open_at"].startswith("2026-11-16")


async def test_restart_recovery_resumes_without_double_counting(
    database: DatabaseManager,
) -> None:
    """模拟中断：遗留 running 游标 → recover 后可重做，且不双记已写事实。"""
    store = PublicationStore(database=database)
    await store.ensure_schema()
    await _insert_judgment(database)
    tracker = JudgmentTracker(store)
    trigger_bar = _bars([("2026-11-17", "101.5", "100.2", "100.8")])
    await tracker.track_judgment("snap-1#opp-1", trigger_bar)
    assert len(await _events(database)) == 1

    # 模拟"进程在推进中途被杀"：游标停在 trigger 那根，状态却是 running，
    # ``resume_status`` 记的是被打断前的状态（不是 phase）。
    async with database.writer_session() as session:
        await session.execute(
            text(
                "UPDATE tw_judgment_tracking SET status = 'running', "
                "resume_status = 'idle', lease_until = :lease "
                "WHERE judgment_id = 'snap-1#opp-1'"
            ),
            {"lease": (datetime.now(UTC) + timedelta(seconds=60)).isoformat()},
        )

    recovered = await tracker.recover_interrupted()
    assert recovered == 1
    row = await tracker.tracking("snap-1#opp-1")
    assert row is not None
    assert row["status"] == "idle"
    assert row["phase"] == "triggered"  # 阶段没有丢失
    assert row["lease_until"] is None

    # 重做同一批 K 线（含已经写过的触发根）：不新增事实
    again = await tracker.track_judgment("snap-1#opp-1", trigger_bar)
    assert again["applied_bars"] == 0
    assert len(await _events(database)) == 1

    # 后续新 K 线仍能推进到目标
    target_run = await tracker.track_judgment(
        "snap-1#opp-1", _bars([("2026-11-18", "112", "104", "111")])
    )
    assert target_run["terminal_kind"] == JUDGMENT_KIND_TARGET_HIT
    assert [event["kind"] for event in await _events(database)] == [
        JUDGMENT_KIND_TRIGGERED,
        JUDGMENT_KIND_TARGET_HIT,
    ]


async def test_ensure_tracking_rows_backfills_legacy_judgments(
    database: DatabaseManager,
) -> None:
    """升级前留存的判断（没有游标行）在启动补偿时补齐，历史不改。"""
    store = PublicationStore(database=database)
    await store.ensure_schema()
    async with database.writer_session() as session:
        await session.execute(
            text(
                "INSERT INTO tw_judgment (judgment_id, snapshot_id, view_key, "
                "instrument_id, horizon, opportunity_id, direction, setup, state, "
                "trigger_json, invalidation_json, as_of, published_at) VALUES "
                "('legacy#1', 'legacy', 'btc-usdt-perp|daily|p', 'btc-usdt-perp', 'daily', "
                "'legacy-opp', 'long', 'trend_pullback', 'watching', "
                "'{\"entry_zone_low\": \"100\"}', '{}', :as_of, :as_of)"
            ),
            {"as_of": AS_OF.isoformat()},
        )
    tracker = JudgmentTracker(store)
    assert await tracker.ensure_tracking_rows() == 1
    assert await tracker.ensure_tracking_rows() == 0  # 幂等
    row = await tracker.tracking("legacy#1")
    assert row is not None
    assert row["status"] == "pending"
    # 老行冻结字段保持 NULL（不猜、不回填）
    async with database.session() as session:
        legacy = (
            (
                await session.execute(
                    text("SELECT * FROM tw_judgment WHERE judgment_id = 'legacy#1'")
                )
            )
            .mappings()
            .first()
        )
    assert legacy is not None
    assert legacy["targets_json"] is None
    assert legacy["content_sha256"] is None


@pytest.mark.parametrize("max_bars", [1, 500])
async def test_worker_run_once_advances_judgment_from_archived_candles(
    database: DatabaseManager, monkeypatch: pytest.MonkeyPatch, max_bars: int
) -> None:
    """worker 单轮：读归档已闭合 K 线 → 推进判断 → 写事实（不改判断行）。"""
    from app.db.models.instrument import Instrument as InstrumentRow
    from app.db.models.market import MarketCandle
    from app.workers.trading_judgment_tracker import TradingJudgmentTrackerWorker

    store = PublicationStore(database=database)
    await store.ensure_schema()
    # 发布时刻回到 11-01；用 11-03/11-04 两根已闭合日线（早于今天，必然闭合）。
    await _insert_judgment(database, as_of=datetime(2026, 11, 1, tzinfo=UTC))

    async with database.writer_session() as session:
        session.add(
            InstrumentRow(
                instrument_id="btc-usdt-perp",
                venue="OKX",
                symbol="BTC-USDT-SWAP",
                asset_class="PERP",
                base_ccy="BTC",
                quote_ccy="USDT",
                settle_ccy="USDT",
                tick_size=Decimal("0.1"),
                lot_size=Decimal("0.001"),
                contract_multiplier=Decimal("1"),
                margin_model="ISOLATED",
                metadata_json={},
            )
        )
        for index, (high, low, close) in enumerate(
            [("101.5", "100.2", "100.8"), ("112", "104", "111")]
        ):
            ts_open = datetime(2026, 11, 3, tzinfo=UTC) + timedelta(days=index)
            session.add(
                MarketCandle(
                    instrument_id="btc-usdt-perp",
                    timeframe="1d",
                    ts_open=ts_open,
                    created_at=ts_open + timedelta(hours=1 if index == 0 else 25),
                    open=Decimal(close),
                    high=Decimal(high),
                    low=Decimal(low),
                    close=Decimal(close),
                    volume=Decimal("1000"),
                    source="okx:candles",
                )
            )

    # worker 内部用 db_manager 读 K 线；测试注入同库的 manager。
    import app.workers.trading_judgment_tracker as worker_module

    monkeypatch.setattr(worker_module, "db_manager", database)
    worker = TradingJudgmentTrackerWorker(
        tracker=JudgmentTracker(store), max_bars_per_judgment=max_bars
    )
    # A later confirmed target cannot pass an earlier, unconfirmed entry bar.
    pending = await worker.run_once()
    assert pending["events"] == pending["advanced"] == 0
    tracking = await worker.tracker.tracking("snap-1#opp-1")
    assert tracking["cursor_bar_open_ms"] is None
    async with database.writer_session() as session:
        await session.execute(
            text(
                "UPDATE market_candles SET closed_confirmed_at = :confirmed "
                "WHERE date(ts_open) = '2026-11-03'"
            ),
            {"confirmed": datetime(2026, 11, 4, tzinfo=UTC)},
        )
    summary = await worker.run_once()
    assert summary["judgments"] == 1
    assert summary["advanced"] == 1
    emitted = summary["events"]
    if max_bars == 1:
        emitted += (await worker.run_once())["events"]
    assert emitted == 2
    events = await _events(database)
    assert [event["kind"] for event in events] == [
        JUDGMENT_KIND_TRIGGERED,
        JUDGMENT_KIND_TARGET_HIT,
    ]
    # 判断行未被改写（追加重建而非覆写）
    async with database.session() as session:
        judgment = (
            (
                await session.execute(
                    text("SELECT trigger_json, state FROM tw_judgment WHERE judgment_id = :jid"),
                    {"jid": "snap-1#opp-1"},
                )
            )
            .mappings()
            .first()
        )
    assert judgment is not None
    assert judgment["state"] == "watching"  # 留存时的状态原样保留


def test_continuous_series_waits_for_missing_bar_before_accepting_later_prices():
    from app.workers.trading_judgment_tracker import _confirmed_bars

    cursor = datetime(2026, 11, 1, tzinfo=UTC)
    now = cursor + timedelta(days=5)
    rows = [
        dict(
            ts_open=cursor + timedelta(days=i),
            high=Decimal("110"),
            low=Decimal("99"),
            close=Decimal("100"),
            source="gateio:futures.candlesticks",
            created_at=now,
        )
        for i in (1, 2, 3)
    ]

    def accepted(window, after=cursor, continuous=True):
        return [
            bar.open_at
            for bar in _confirmed_bars(
                window, interval="1d", now=now, after=after, continuous=continuous
            )
        ]

    assert accepted([{**rows[0], "created_at": None}]) == []
    assert accepted([{**rows[0], "created_at": now + timedelta(seconds=1)}]) == []
    assert accepted(rows[1:]) == []
    assert accepted([rows[0], rows[2]]) == [rows[0]["ts_open"]]
    assert accepted(rows[1:], after=rows[0]["ts_open"]) == [row["ts_open"] for row in rows[1:]]
    assert accepted(rows[1:], continuous=False) == [row["ts_open"] for row in rows[1:]]


async def test_worker_skips_unclosed_candle(
    database: DatabaseManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """未闭合 K 线不参与结局判定（partial bar 不能证明目标已到）。"""
    from app.db.models.instrument import Instrument as InstrumentRow
    from app.db.models.market import MarketCandle
    from app.workers.trading_judgment_tracker import TradingJudgmentTrackerWorker

    store = PublicationStore(database=database)
    await store.ensure_schema()
    await _insert_judgment(database)
    async with database.writer_session() as session:
        session.add(
            InstrumentRow(
                instrument_id="btc-usdt-perp",
                venue="OKX",
                symbol="BTC-USDT-SWAP",
                asset_class="PERP",
                base_ccy="BTC",
                quote_ccy="USDT",
                settle_ccy="USDT",
                tick_size=Decimal("0.1"),
                lot_size=Decimal("0.001"),
                contract_multiplier=Decimal("1"),
                margin_model="ISOLATED",
                metadata_json={},
            )
        )
        # 今天开盘的那根：尚未闭合
        today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        session.add(
            MarketCandle(
                instrument_id="btc-usdt-perp",
                timeframe="1d",
                ts_open=today,
                open=Decimal("111"),
                high=Decimal("112"),
                low=Decimal("110"),
                close=Decimal("111"),
                volume=Decimal("10"),
                source="okx:candles",
            )
        )

    import app.workers.trading_judgment_tracker as worker_module

    monkeypatch.setattr(worker_module, "db_manager", database)
    worker = TradingJudgmentTrackerWorker(tracker=JudgmentTracker(store))
    summary = await worker.run_once()
    assert summary["advanced"] == 0
    assert await _events(database) == []


# ---------------------------------------------------------------------------
# 5. GET 只读
# ---------------------------------------------------------------------------


async def test_get_evolution_does_not_write(database: DatabaseManager) -> None:
    """演变查询前后：判断行数、事实行数、游标值三者完全不变（GET 只读）。"""
    store = PublicationStore(database=database)
    await store.ensure_schema()
    service = WorkspaceRefreshService(store=store)
    snapshot_id = await _publish(service)
    rows = await _judgment_rows(database, snapshot_id)
    opportunity_id = rows[0]["opportunity_id"]
    judgment_id = rows[0]["judgment_id"]

    async def snapshot_state() -> tuple[int, int, str]:
        async with database.session() as session:
            judgments = (await session.execute(text("SELECT COUNT(*) FROM tw_judgment"))).scalar()
            events = (
                await session.execute(text("SELECT COUNT(*) FROM tw_judgment_event"))
            ).scalar()
            cursor = (
                await session.execute(
                    text(
                        "SELECT COALESCE(CAST(cursor_bar_open_ms AS TEXT), 'none'), "
                        "status, phase, bars_processed, updated_at "
                        "FROM tw_judgment_tracking WHERE judgment_id = :jid"
                    ),
                    {"jid": judgment_id},
                )
            ).first()
        return (
            int(judgments or 0),
            int(events or 0),
            "|".join(str(part) for part in (cursor or ())),
        )

    before = await snapshot_state()
    # 直接调内部读辅助（不经过 FastAPI 依赖），确保"纯读"是函数级性质
    from app.api.v1.endpoints.trading_workspace import _read_tracked_facts

    tracked = await _read_tracked_facts(
        store,
        judgments=rows,
        opportunity_id=opportunity_id,
        instrument_id="btc-usdt-perp",
        horizon="daily",
    )
    after = await snapshot_state()
    assert before == after
    assert tracked["availability"] == "ready"
    assert tracked["events"] == []
    assert tracked["backlog"]["unchecked_judgments"] == len(rows)


# ---------------------------------------------------------------------------
# 6. 结构 / 版本 / 零手填
# ---------------------------------------------------------------------------


async def test_schema_extension_is_additive_and_versioned(
    database: DatabaseManager,
) -> None:
    """tw_judgment 加列只增不改；老库升级与全新库走同一条 PRAGMA 路径。"""
    store = PublicationStore(database=database)
    await store.ensure_schema()
    await store.ensure_schema()  # 幂等
    async with database.session() as session:
        columns = {
            str(row[1])
            for row in (await session.execute(text("PRAGMA table_info(tw_judgment)"))).fetchall()
        }
    assert {
        "targets_json",
        "expires_at",
        "expiry_bars",
        "expiry_rule",
        "rules_version",
        "timeline_version",
        "projection_version",
        "cost_assumptions_json",
        "data_freshness_json",
        "supporting_json",
        "opposing_json",
        "sizing_json",
        "prior_judgment_id",
        "revision_kind",
        "content_sha256",
    } <= columns
    # 升级前的核心列仍在（没有重建/改名）
    assert {
        "judgment_id",
        "snapshot_id",
        "view_key",
        "instrument_id",
        "horizon",
        "opportunity_id",
        "trigger_json",
        "invalidation_json",
        "as_of",
        "published_at",
    } <= columns
    async with database.session() as session:
        tables = set(
            (
                await session.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))
            ).scalars()
        )
    assert {"tw_judgment", "tw_judgment_event", "tw_judgment_tracking"} <= tables
    assert JUDGMENT_SCHEMA_VERSION == "tw-judgment-v1"


async def test_legacy_table_missing_columns_gets_upgraded(
    database: DatabaseManager,
) -> None:
    """模拟升级前的老库：先建窄表再 ensure_schema ⇒ 补列成功且老行不丢。"""
    async with database.writer_session() as session:
        await session.execute(
            text(
                "CREATE TABLE tw_judgment ("
                "judgment_id TEXT PRIMARY KEY, snapshot_id TEXT NOT NULL, view_key TEXT NOT NULL, "
                "instrument_id TEXT NOT NULL, horizon TEXT NOT NULL, opportunity_id TEXT NOT NULL, "
                "episode_id TEXT, direction TEXT, setup TEXT, state TEXT, "
                "trigger_json TEXT NOT NULL DEFAULT '{}', "
                "invalidation_json TEXT NOT NULL DEFAULT '{}', as_of TEXT NOT NULL, "
                "published_at TEXT NOT NULL, UNIQUE (snapshot_id, opportunity_id))"
            )
        )
        await session.execute(
            text(
                "INSERT INTO tw_judgment (judgment_id, snapshot_id, view_key, instrument_id, "
                "horizon, opportunity_id, as_of, published_at) VALUES "
                "('old#1', 'old', 'btc-usdt-perp|daily|p', 'btc-usdt-perp', 'daily', 'old-opp', "
                "'2026-11-01T00:00:00+00:00', '2026-11-01T00:00:00+00:00')"
            )
        )
    store = PublicationStore(database=database)
    await store.ensure_schema()
    async with database.session() as session:
        row = (
            (await session.execute(text("SELECT * FROM tw_judgment WHERE judgment_id = 'old#1'")))
            .mappings()
            .first()
        )
    assert row is not None
    assert row["snapshot_id"] == "old"  # 老行原样保留
    assert row["targets_json"] is None  # 新列为 NULL（未冻结，不是空列表）


async def test_get_degrades_read_only_when_columns_not_upgraded(
    database: DatabaseManager,
) -> None:
    """GET 在未升级的旧库上只读旧列、显式标 schema_upgrade_pending，不 ALTER。"""
    from fastapi.testclient import TestClient

    from app.api.dependencies import get_db_session
    from app.api.v1.endpoints import trading_workspace as endpoint_module
    from app.main import create_app

    # 建一张窄表（J1 加列前形态）+ 一行老判断，再走真实端点。
    async with database.writer_session() as session:
        await session.execute(
            text(
                "CREATE TABLE tw_judgment ("
                "judgment_id TEXT PRIMARY KEY, snapshot_id TEXT NOT NULL, "
                "view_key TEXT NOT NULL, instrument_id TEXT NOT NULL, "
                "horizon TEXT NOT NULL, opportunity_id TEXT NOT NULL, "
                "episode_id TEXT, direction TEXT, setup TEXT, state TEXT, "
                "trigger_json TEXT NOT NULL DEFAULT '{}', "
                "invalidation_json TEXT NOT NULL DEFAULT '{}', as_of TEXT NOT NULL, "
                "published_at TEXT NOT NULL, UNIQUE (snapshot_id, opportunity_id))"
            )
        )
        await session.execute(
            text(
                "INSERT INTO tw_judgment (judgment_id, snapshot_id, view_key, "
                "instrument_id, horizon, opportunity_id, direction, as_of, published_at, "
                "trigger_json, invalidation_json) VALUES ('snap-1#opp-1', 'snap-1', "
                "'btc-usdt-perp|daily|p', 'btc-usdt-perp', 'daily', 'opp-1', 'long', "
                ':as_of, :as_of, \'{"entry_zone_low": "100"}\', '
                '\'{"protective_stop": "99"}\')'
            ),
            {"as_of": AS_OF.isoformat()},
        )

    store = PublicationStore(database=database)

    class _Service:
        pass

    service = _Service()
    service.store = store

    async def _dummy_db_session():
        yield None

    async def _no_candles(session, instrument_id, interval, limit):
        return []

    app = create_app(enable_lifespan=False)
    app.dependency_overrides[get_db_session] = _dummy_db_session
    original_override = endpoint_module._refresh_service_override
    original_loader = endpoint_module._load_candles
    endpoint_module._refresh_service_override = service
    endpoint_module._load_candles = _no_candles
    try:
        with TestClient(app) as client:
            response = client.get(
                "/api/v1/trading-workspace/opportunities/opp-1/judgments",
                params={"instrument_id": "btc-usdt-perp", "horizon": "daily"},
            )
    finally:
        endpoint_module._refresh_service_override = original_override
        endpoint_module._load_candles = original_loader

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["schema_upgrade_pending"] is True
    assert len(payload["judgments"]) == 1
    # 缺失字段不存在于行里（不是补 0 / 补空列表）
    assert "targets_json" not in payload["judgments"][0]
    # 旧库没有 tracking 表：明确 unavailable + 原因，不冒充"没有事实"
    assert payload["tracked"]["availability"] == "unavailable"
    assert payload["tracked"]["events"] == []


def test_zero_manual_review_fields_are_required_from_the_user() -> None:
    """零手填：发布与追踪路径不得要求用户输入系统已知的复盘字段。

    静态断言而不是行为断言：任何新增的必填 Query/Body 参数都会在这里暴露，
    提醒实现者"这个值系统应该自己算"。
    """
    from app.api.v1.endpoints import trading_workspace as module

    signature = inspect.signature(module.read_workspace_judgments)
    user_inputs = [
        name
        for name, parameter in signature.parameters.items()
        if name
        in {
            "entry_zone_low",
            "entry_zone_high",
            "protective_stop",
            "targets",
            "direction",
            "state",
            "outcome",
            "triggered",
            "target_hit",
            "stop_hit",
            "expiry_bars",
            "rules_version",
        }
        and parameter.default is inspect.Parameter.empty
    ]
    assert user_inputs == [], f"演变查询不得要求用户手填：{user_inputs}"
    # 查询参数只有身份与分页；判定/结果字段全部由系统派生
    query_params = {
        name
        for name, parameter in signature.parameters.items()
        if parameter.default is not inspect.Parameter.empty
        and parameter.default.__class__.__name__ == "Query"
    }
    assert query_params == {"instrument_id", "horizon", "limit", "snapshot_id"}
    # Optional identity copied from the saved plan. No manual review input.
    assert signature.parameters["snapshot_id"].default.default is None


def test_tracking_vocabulary_is_stable_and_complete() -> None:
    """结果词表稳定（前端/审计按码渲染），且歧义与终态关系正确。"""
    assert set(JUDGMENT_TRACK_KINDS) == {
        "triggered",
        "expired_no_trigger",
        "invalidated",
        "target_hit",
        "stop_hit",
        "path_ambiguous",
        "observation_exhausted",
    }
    from app.services.trading_workspace.publication import JUDGMENT_TERMINAL_KINDS

    assert "path_ambiguous" in JUDGMENT_TERMINAL_KINDS
    assert "triggered" not in JUDGMENT_TERMINAL_KINDS


def test_freeze_payload_never_emits_float_money() -> None:
    """冻结载荷里的价位一律 Decimal 字符串；float 直接拒绝。"""
    item = {
        "opportunity_id": "opp-1",
        "direction": "long",
        "setup": "trend_pullback",
        "state": "watching",
        "trigger": {"entry_zone_low": "100.5", "entry_zone_high": "101.5", "target": None},
        "invalidation": {"protective_stop": "99.25"},
        "targets": ["110.125"],
        "blocked_reasons": ["CONDITION_NOT_MET:confirmation_close_beyond_zone"],
    }
    frozen = freeze_judgment_payload(
        item,
        instrument_id="btc-usdt-perp",
        horizon="daily",
        as_of="2026-11-16T08:00:00+00:00",
        snapshot_id="snap-1",
        body={"availability": "ready", "gaps": []},
        versions={"setups": "rules-v1", "projection": "projection-v1"},
    )
    import json as _json

    trigger = _json.loads(frozen["trigger_json"])
    assert trigger["entry_zone_low"] == "100.5"
    assert isinstance(trigger["entry_zone_low"], str)
    assert _json.loads(frozen["targets_json"]) == ["110.125"]
    assert frozen["expiry_bars"] == 20  # daily 的 observe_bars

    from app.services.trading_workspace.publication import PublicationIntegrityError

    with pytest.raises(PublicationIntegrityError):
        freeze_judgment_payload(
            {
                **item,
                "trigger": {"entry_zone_low": 100.5, "entry_zone_high": 101.5, "target": None},
            },
            instrument_id="btc-usdt-perp",
            horizon="daily",
            as_of="2026-11-16T08:00:00+00:00",
            snapshot_id="snap-1",
            body={"availability": "ready"},
        )


def test_judgment_conditions_treats_missing_targets_as_unknown() -> None:
    """老行 ``targets_json`` 为 NULL ⇒ 目标未知，不得据此判 target_hit。"""
    conditions = judgment_conditions_from_row(
        {
            "direction": "long",
            "trigger_json": '{"entry_zone_low": "100", "entry_zone_high": "101"}',
            "invalidation_json": '{"protective_stop": "99"}',
            "targets_json": None,
            "expiry_bars": 20,
        }
    )
    assert conditions.targets == ()
    assert conditions.primary_target is None
    bar = _bars([("2026-11-18", "115", "104", "114")])[0]
    outcome = evaluate_judgment_bar(conditions, bar, phase="triggered", bars_since_publish=2)
    assert outcome.kind is None  # 没有目标 → 不判 target_hit


def test_terminal_episode_rejects_further_price_evidence():
    """已终态的判断不再接受任何价格证据（2026-11-22 T05 真实样本追踪发现）。

    实测缺陷：production 样本 2026-11-19 已 ``stop_hit``（83 根），进程重启后
    追踪循环**又**推进到 ``invalidated``（84 根），终态被静默覆盖。

    根因：只有"标记 running"那一步被 ``phase != TERMINAL`` 挡住，而**推进循环在
    守卫之外**。lifecycle 合同原文是"终态 episode 不再接受任何价格证据"，因此
    必须在循环之前短路。
    """
    import inspect

    from app.services.trading_workspace.publication import JudgmentTracker

    source = inspect.getsource(JudgmentTracker)
    advance = source.split("async def track_judgment", 1)[1]
    loop_at = advance.index("for bar in bars:")
    guard = advance[:loop_at]
    assert "if phase == JUDGMENT_PHASE_TERMINAL:" in guard
    assert '"terminal_state_no_revival"' in guard
    # 守卫必须在推进循环之前（否则又会把终态推进成新终态）
    assert guard.index("JUDGMENT_PHASE_TERMINAL") < loop_at


@pytest.mark.parametrize("unavailable", ["waiting", "failed"])
async def test_worker_rotates_past_waiting_rows_without_advancing_their_cursor(
    database, monkeypatch, unavailable
):
    from app.workers.trading_judgment_tracker import TradingJudgmentTrackerWorker

    store = PublicationStore(database=database)
    await store.ensure_schema()
    await _insert_judgment(database, judgment_id="a#opp-1")
    await _insert_judgment(database, judgment_id="b#opp-1", as_of=AS_OF + timedelta(hours=1))
    tracker = JudgmentTracker(store)
    worker = TradingJudgmentTrackerWorker(tracker=tracker, batch_limit=1)
    calls = []

    async def load(instrument_id, interval, after, *, now):
        calls.append(after)
        if after == AS_OF - timedelta(days=1):
            if unavailable == "failed":
                raise ValueError("test malformed record")
            return []
        return _bars(
            [("2026-11-17", "101.5", "100.2", "100.8"), ("2026-11-18", "112", "104", "111")]
        )

    monkeypatch.setattr(worker, "_load_bars", load)
    before = await tracker.tracking("a#opp-1")
    assert (await worker.run_once())["advanced"] == 0
    assert (await worker.run_once()) == {"judgments": 1, "advanced": 1, "events": 2}
    assert (await worker.run_once())["advanced"] == 0
    assert len(calls) == 3 and calls[0] == calls[2] != calls[1]
    assert await tracker.tracking("a#opp-1") == before
    assert (await tracker.tracking("b#opp-1"))["status"] == "terminal"
    assert [e["kind"] for e in await _events(database, "b#opp-1")] == [
        JUDGMENT_KIND_TRIGGERED,
        JUDGMENT_KIND_TARGET_HIT,
    ]


async def test_worker_retries_partial_startup_recovery(database, monkeypatch):
    import asyncio

    from app.workers.trading_judgment_tracker import TradingJudgmentTrackerWorker

    store = PublicationStore(database=database)
    await store.ensure_schema()
    await _insert_judgment(database)
    async with database.writer_session() as session:
        await session.execute(
            text("UPDATE tw_judgment_tracking SET status='running',resume_status='idle'")
        )
    tracker = JudgmentTracker(store)
    worker = TradingJudgmentTrackerWorker(tracker=tracker, poll_seconds=600)
    monkeypatch.setattr(settings, "worker_profile", "desktop_light")
    done = asyncio.Event()
    attempts = 0

    async def backfill():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("transient startup error")
        return 0

    async def empty(*args, **kwargs):
        done.set()
        return []

    monkeypatch.setattr(tracker, "ensure_tracking_rows", backfill)
    monkeypatch.setattr(worker, "_load_bars", empty)
    try:
        await worker.start()
        await asyncio.wait_for(done.wait(), timeout=5)
        await worker.run_once()
        assert attempts == 2 and worker.stats["recovered"] == 1
        assert worker.stats["failures"] == 1
        assert (await tracker.tracking("snap-1#opp-1"))["status"] == "idle"
    finally:
        await worker.stop()
