"""T1/I2 macro sync pipeline: bounded, cancellable, keep-old-snapshot.

Covers the two recovery-card problems (recovery-dispatch-20261116 card 4):

1. I2 timeout alignment (tech-debt-backlog I2): the browser client
   (``refreshMacro``) used to abort at 20s while the bounded server batch runs
   up to ``macro_sync_batch_timeout_seconds``. The client bound must now cover
   the server bound, and the worker's phase bound must match the batch bound.
2. Macro source fetching out of the SQLite writer gate: ``run_macro_sync``
   prepares every source with no writer held, publishes in short transactions
   that re-check input identities, and every failure path — slow source,
   cancellation, batch timeout — keeps the previous snapshot.
"""

from __future__ import annotations

import asyncio
import inspect
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import settings
from app.core.db import DatabaseManager
from app.db.models.market import (
    IndicatorDefinition,
    IndicatorMonitoringPolicy,
    IndicatorObservation,
    IndicatorRun,
    MacroEventCalendar,
)
from app.repositories.market_repository import MarketRepository
from app.services.indicator_monitoring import IndicatorMonitoringService
from app.services.macro.providers.base import MacroFetchResult
from app.services.macro.sync_pipeline import (
    DERIVED_SPREAD_KEY,
    FOMC_WINDOW_KEY,
    GLOBAL_COUNTRY_KEYS,
    NFP_KEY,
    prepare_macro_sync,
    publish_macro_sync,
    run_macro_sync,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
API_JS = REPO_ROOT / "app" / "static" / "core" / "api.js"


# ---------------------------------------------------------------------------
# I2 timeout alignment (static guards)
# ---------------------------------------------------------------------------


def test_client_timeout_covers_server_batch_bound():
    """客户端等待必须覆盖服务端整批上限（I2 超时对齐）。

    tech-debt-backlog I2：refreshMacro 曾用默认 20s POST 超时，而服务端整批
    有界超时为 macro_sync_batch_timeout_seconds（默认 180s）——客户端会在
    服务端正常收尾前误报超时。对齐后客户端等待 >= 服务端上限，且保留
    AbortSignal（可取消）与 options.timeoutMs 覆盖口。
    """
    api_js = API_JS.read_text(encoding="utf-8")
    match = re.search(r"const MACRO_SYNC_POST_TIMEOUT_MS = (\d+);", api_js)
    assert match, "api.js must define MACRO_SYNC_POST_TIMEOUT_MS (I2 timeout alignment)"
    client_bound_ms = int(match.group(1))
    server_bound_ms = settings.macro_sync_batch_timeout_seconds * 1000
    assert client_bound_ms >= server_bound_ms, (
        f"client bound {client_bound_ms}ms must cover server batch bound {server_bound_ms}ms"
    )
    start = api_js.index("refreshMacro(")
    block = api_js[start : api_js.index("refreshOnchain(", start)]
    assert "timeoutMs: options.timeoutMs ?? MACRO_SYNC_POST_TIMEOUT_MS" in block
    assert "signal: options.signal" in block, "refreshMacro must stay cancellable via AbortSignal"


def test_worker_phase_timeout_matches_batch_timeout():
    """宏观 worker 阶段兜底超时必须与整批超时同值，防止内外层口径漂移。"""
    from app.workers.indicator_monitor import MACRO_SYNC_PHASE_TIMEOUT_SECONDS

    assert MACRO_SYNC_PHASE_TIMEOUT_SECONDS == settings.macro_sync_batch_timeout_seconds


def test_classifier_literals_pinned_to_service_dispatch():
    """dispatch 漂移守卫：classify_kind 的字面量与 _sync_macro_definition 同步。

    sync_pipeline 模块注释承诺该静态测试；_sync_macro_definition 的分支顺序
    （CPI -> provider -> us_nfp -> 本地派生）变化时，这里必须同步复核。
    """
    src = inspect.getsource(IndicatorMonitoringService._sync_macro_definition)
    assert "definition.indicator_key in CPI_YEARLY_SOURCES" in src
    assert "us_10y_2y_spread" in src and "fomc_event_window" in src
    assert '{"dollar_index", "gold"}' in src or "{'dollar_index', 'gold'}" in src
    # dispatch order: the CPI branch must dispatch before the provider resolve.
    assert src.index("CPI_YEARLY_SOURCES") < src.index("macro_provider_registry.resolve")
    assert NFP_KEY == "us_nfp" and NFP_KEY in src
    assert DERIVED_SPREAD_KEY in src and FOMC_WINDOW_KEY in src
    assert GLOBAL_COUNTRY_KEYS == {"dollar_index", "gold"}


# ---------------------------------------------------------------------------
# Runtime fixtures and fakes
# ---------------------------------------------------------------------------


class FakeProvider:
    """Minimal MacroProvider stand-in with swappable fetch behaviour."""

    provider_key = "fake"

    def __init__(self, *, fetch_latest=None, fetch_history=None, supports_result=True):
        self._fetch_latest = fetch_latest
        self._fetch_history = fetch_history
        self._supports_result = supports_result

    def supports(self, source_provider: str, source_kind: str) -> bool:
        return self._supports_result

    async def fetch_latest(self, source_key: str):
        if self._fetch_latest is None:
            raise RuntimeError("fetch not configured")
        return await self._fetch_latest(source_key)

    async def fetch_history(self, source_key: str, *, lookback_points: int = 4):
        if self._fetch_history is None:
            raise RuntimeError("history not configured")
        return await self._fetch_history(source_key, lookback_points=lookback_points)

    async def healthcheck(self):
        return "healthy", None


class FakeRegistry:
    def __init__(self, provider):
        self._provider = provider

    def resolve(self, *, source_provider: str, source_kind: str):
        return self._provider

    def providers(self):
        return [self._provider]


@pytest.fixture()
async def macro_db(tmp_path, monkeypatch):
    monkeypatch.setattr(
        settings, "database_url", f"sqlite+aiosqlite:///{(tmp_path / 'macro.db').as_posix()}"
    )
    manager = DatabaseManager()
    await manager.connect()
    await manager.create_schema()
    try:
        yield manager
    finally:
        await manager.disconnect()


async def _seed_definition_policy(
    manager,
    *,
    indicator_key: str,
    symbol: str = "TEST",
    source_provider: str = "fake",
    source_kind: str = "raw_series",
    mode: str = "cron",
    release_key: str | None = None,
) -> None:
    async with manager.writer_session() as session:
        repo = MarketRepository(session)
        await repo.upsert_indicator_definition(
            IndicatorDefinition(
                indicator_key=indicator_key,
                display_name=indicator_key,
                category="macro",
                family="test",
                source_provider=source_provider,
                source_kind=source_kind,
                calc_engine="manual",
                calc_params_json={"external_symbol": symbol},
                supported_assets_json=[],
                supported_timeframes_json=[],
                output_fields_json=[],
                signal_states_json=[],
                default_thresholds_json={},
                use_cases_json=[],
                is_enabled=True,
            )
        )
        await repo.upsert_monitoring_policy(
            IndicatorMonitoringPolicy(
                policy_id=f"pol:{indicator_key}",
                indicator_key=indicator_key,
                scope_type="global",
                mode=mode,
                release_key=release_key,
                is_enabled=True,
            )
        )


async def _seed_observation(manager, indicator_key: str, *, value: str, age_days: float = 60):
    async with manager.writer_session() as session:
        repo = MarketRepository(session)
        service = IndicatorMonitoringService(repo)
        definition = await repo.get_indicator_definition(indicator_key)
        return await service._persist_observation(
            definition=definition,
            run_id="seed-run",
            observation_ts=datetime.now(timezone.utc) - timedelta(days=age_days),
            value_num=Decimal(value),
            value_json={"seed": True},
            signal_state="neutral",
            source_provider="fake",
            source_ref=f"fake:{indicator_key}",
            source_granularity="1d",
            country_code="US",
            timeframe="1d",
        )


def _result(symbol: str, value: str) -> MacroFetchResult:
    return MacroFetchResult(
        observation_ts=datetime.now(timezone.utc),
        value=Decimal(value),
        source_ref=f"fake:{symbol}",
        source_granularity="1d",
        metadata={},
    )


async def _observation_rows(manager, indicator_key: str) -> list[IndicatorObservation]:
    async with manager.session() as session:
        result = await session.execute(
            select(IndicatorObservation).where(IndicatorObservation.indicator_key == indicator_key)
        )
        return list(result.scalars().all())


async def _run_count(manager) -> int:
    async with manager.session() as session:
        return (await session.execute(select(func.count()).select_from(IndicatorRun))).scalar_one()


# ---------------------------------------------------------------------------
# 宏观取源出写锁 (network outside the writer gate)
# ---------------------------------------------------------------------------


async def test_fetch_runs_outside_writer_and_publishes(macro_db, monkeypatch):
    monkeypatch.setattr(IndicatorMonitoringService, "seed_defaults", AsyncMock())
    await _seed_definition_policy(macro_db, indicator_key="test_metric")
    writer_depths: list[int] = []

    async def fetch(symbol):
        writer_depths.append(getattr(macro_db, "_writer_depth", 0))
        return _result(symbol, "7")

    provider = FakeProvider(fetch_latest=fetch)
    results = await run_macro_sync(database=macro_db, registry=FakeRegistry(provider))
    assert [item.status for item in results] == ["succeeded"]
    assert results[0].rows_written == 1
    assert writer_depths == [0], "宏观取源必须在 writer 会话之外执行（§九.4）"
    async with macro_db.session() as session:
        obs = await MarketRepository(session).latest_observation("test_metric")
    assert obs is not None and obs.value_num == Decimal("7")


async def test_run_macro_sync_refuses_held_writer(macro_db):
    async with macro_db.writer_session():
        with pytest.raises(RuntimeError, match="writer"):
            await run_macro_sync(database=macro_db)


# ---------------------------------------------------------------------------
# 慢来源 / 取消 / 整批超时 -> 保旧快照 (I2 acceptance: slow source, cancel, old snapshot)
# ---------------------------------------------------------------------------


async def test_slow_source_keeps_previous_snapshot_while_fast_source_publishes(
    macro_db, monkeypatch
):
    monkeypatch.setattr(IndicatorMonitoringService, "seed_defaults", AsyncMock())
    monkeypatch.setattr(settings, "macro_sync_task_timeout_seconds", 0.05)
    monkeypatch.setattr(settings, "macro_sync_batch_timeout_seconds", 10)
    await _seed_definition_policy(macro_db, indicator_key="slow_metric", symbol="SLOW")
    await _seed_definition_policy(macro_db, indicator_key="fast_metric", symbol="FAST")
    slow_old = await _seed_observation(macro_db, "slow_metric", value="42")

    async def dispatch(symbol):
        if symbol == "SLOW":
            await asyncio.sleep(30)
        return _result(symbol, "7")

    provider = FakeProvider(fetch_latest=dispatch)
    results = await run_macro_sync(database=macro_db, registry=FakeRegistry(provider))
    by_key = {item.indicator_key: item for item in results}
    assert set(by_key) == {"slow_metric", "fast_metric"}
    # slow source degraded to keep-old; the fast source still published.
    assert by_key["slow_metric"].rows_written == 1
    assert by_key["fast_metric"].rows_written == 1
    async with macro_db.session() as session:
        repo = MarketRepository(session)
        slow = await repo.latest_observation("slow_metric")
        fast = await repo.latest_observation("fast_metric")
        health = await repo.list_macro_source_health(provider_key="macro_sync")
    assert slow.observation_id == slow_old.observation_id and slow.value_num == Decimal("42")
    assert fast is not None and fast.value_num == Decimal("7")
    assert any(row.message == "macro_source_timeout" for row in health)


async def test_cancellation_writes_nothing(macro_db, monkeypatch):
    monkeypatch.setattr(IndicatorMonitoringService, "seed_defaults", AsyncMock())
    monkeypatch.setattr(settings, "macro_sync_task_timeout_seconds", 30)
    monkeypatch.setattr(settings, "macro_sync_batch_timeout_seconds", 30)
    await _seed_definition_policy(macro_db, indicator_key="test_metric")
    old = await _seed_observation(macro_db, "test_metric", value="42")
    started = asyncio.Event()

    async def hanging(symbol):
        started.set()
        await asyncio.sleep(30)

    provider = FakeProvider(fetch_latest=hanging)
    task = asyncio.create_task(run_macro_sync(database=macro_db, registry=FakeRegistry(provider)))
    await asyncio.wait_for(started.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    rows = await _observation_rows(macro_db, "test_metric")
    assert [row.observation_id for row in rows] == [old.observation_id]
    assert await _run_count(macro_db) == 0, "取消不得留下任何发布记录"


async def test_batch_timeout_keeps_all_previous_snapshots(macro_db, monkeypatch):
    monkeypatch.setattr(IndicatorMonitoringService, "seed_defaults", AsyncMock())
    monkeypatch.setattr(settings, "macro_sync_task_timeout_seconds", 5)
    monkeypatch.setattr(settings, "macro_sync_batch_timeout_seconds", 0.05)
    await _seed_definition_policy(macro_db, indicator_key="first_metric", symbol="A")
    await _seed_definition_policy(macro_db, indicator_key="second_metric", symbol="B")
    old_a = await _seed_observation(macro_db, "first_metric", value="42")
    old_b = await _seed_observation(macro_db, "second_metric", value="43")

    async def slow(symbol):
        await asyncio.sleep(0.04)
        return _result(symbol, "7")

    provider = FakeProvider(fetch_latest=slow)
    with pytest.raises(TimeoutError):
        await run_macro_sync(database=macro_db, registry=FakeRegistry(provider))
    rows_a = await _observation_rows(macro_db, "first_metric")
    rows_b = await _observation_rows(macro_db, "second_metric")
    assert [row.observation_id for row in rows_a] == [old_a.observation_id]
    assert [row.observation_id for row in rows_b] == [old_b.observation_id]
    assert await _run_count(macro_db) == 0, "整批超时（端点映射 503）不写入任何来源"


# ---------------------------------------------------------------------------
# 事务内重查 (publish-time identity re-check)
# ---------------------------------------------------------------------------


async def test_publish_rechecks_identity_and_keeps_concurrent_snapshot(macro_db):
    await _seed_definition_policy(macro_db, indicator_key="test_metric")
    old = await _seed_observation(macro_db, "test_metric", value="42")

    async def fetch(symbol):
        return _result(symbol, "7")

    registry = FakeRegistry(FakeProvider(fetch_latest=fetch))
    batch = await prepare_macro_sync(macro_db, registry=registry)
    # A concurrent publish lands between prepare and publish.
    newer = await _seed_observation(macro_db, "test_metric", value="99", age_days=0)
    async with macro_db.writer_session() as session:
        service = IndicatorMonitoringService(MarketRepository(session))
        service.macro_provider_registry = registry
        results = await publish_macro_sync(service, batch)
    assert results[0].status == "failed"
    assert results[0].rows_written == 0
    rows = await _observation_rows(macro_db, "test_metric")
    assert {row.observation_id for row in rows} == {old.observation_id, newer.observation_id}
    async with macro_db.session() as session:
        latest = await MarketRepository(session).latest_observation("test_metric")
    assert latest.observation_id == newer.observation_id, "重查失败必须保留并发写入的新快照"


# ---------------------------------------------------------------------------
# NFP 历史失败回退（核对半成品发现的顺序偏差，按旧行为 + 保旧快照修正）
# ---------------------------------------------------------------------------


async def _seed_nfp(macro_db):
    await _seed_definition_policy(
        macro_db,
        indicator_key="us_nfp",
        symbol="PAYEMS",
        source_provider="fred",
        release_key="us_nfp",
    )


def _nfp_registry():
    async def failing_history(symbol, *, lookback_points: int = 4):
        raise RuntimeError("history unavailable")

    return FakeRegistry(FakeProvider(fetch_history=failing_history, supports_result=False))


async def test_nfp_history_failure_publishes_released_event_actual(macro_db, monkeypatch):
    monkeypatch.setattr(IndicatorMonitoringService, "seed_defaults", AsyncMock())
    await _seed_nfp(macro_db)
    await _seed_observation(macro_db, "us_nfp", value="42")
    now = datetime.now(timezone.utc)
    async with macro_db.writer_session() as session:
        await MarketRepository(session).upsert_macro_event(
            MacroEventCalendar(
                event_id="evt:nfp",
                provider_key="fred",
                event_key="us_nfp",
                title="US Nonfarm Payrolls",
                scheduled_at=now - timedelta(days=30),
                actual_value_num=Decimal("150"),
                status="released",
                source_ref="fred:PAYEMS",
                # verified_schedule + verified_field("actual") 门禁要求可核验
                # 来源与时间戳，日历事实才能作为已发布证据参与回退。
                payload_json={
                    "provenance": {
                        "schedule_verified": True,
                        "schedule_source": "https://www.bls.gov/news.release/empsit.nr0.htm",
                        "verified_at": (now - timedelta(days=35)).isoformat(),
                        "actual": {
                            "verified": True,
                            "source": "https://www.bls.gov/news.release/empsit.nr0.htm",
                            "available_at": (now - timedelta(days=29)).isoformat(),
                        },
                    },
                },
            )
        )
    results = await run_macro_sync(database=macro_db, registry=_nfp_registry())
    assert results[0].status == "succeeded"
    rows = await _observation_rows(macro_db, "us_nfp")
    async with macro_db.session() as session:
        latest = await MarketRepository(session).latest_observation("us_nfp")
    # 日历已发布实际值是可核验证据，按旧行为入账；旧快照行保留（append-only）。
    assert latest.value_num == Decimal("150")
    assert latest.source_provider == "fred"
    assert len(rows) == 2


async def test_nfp_history_failure_keeps_snapshot_without_release(macro_db, monkeypatch):
    monkeypatch.setattr(IndicatorMonitoringService, "seed_defaults", AsyncMock())
    await _seed_nfp(macro_db)
    old = await _seed_observation(macro_db, "us_nfp", value="42")
    results = await run_macro_sync(database=macro_db, registry=_nfp_registry())
    assert results[0].status == "succeeded"
    rows = await _observation_rows(macro_db, "us_nfp")
    # 无可发布日历事件：保留旧快照，不追加 pending_release 空标记
    # （AGENTS.md §九.1 / I2 保旧快照）。
    assert [row.observation_id for row in rows] == [old.observation_id]
    async with macro_db.session() as session:
        latest = await MarketRepository(session).latest_observation("us_nfp")
    assert latest.observation_id == old.observation_id


async def test_nfp_history_failure_without_prior_records_pending_release(macro_db, monkeypatch):
    monkeypatch.setattr(IndicatorMonitoringService, "seed_defaults", AsyncMock())
    await _seed_nfp(macro_db)
    await run_macro_sync(database=macro_db, registry=_nfp_registry())
    rows = await _observation_rows(macro_db, "us_nfp")
    # 首次运行没有旧快照可保：按旧行为写入 pending_release 标注而不是空返回。
    assert [row.value_text for row in rows] == ["pending_release"]


# ---------------------------------------------------------------------------
# 端点接线：有界超时 -> 503 保旧快照合同；成功返回 runs
# ---------------------------------------------------------------------------


def _app_with_user():
    from app.api.dependencies import CurrentUser, get_current_user
    from app.main import create_app

    app = create_app(enable_lifespan=False)
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="u", tenant_id="t", username="test", roles=["analyst"], is_active=True
    )
    return app


@pytest.mark.parametrize("error", [TimeoutError("batch bound"), SQLAlchemyError("locked")])
async def test_macro_sync_endpoint_maps_failure_to_503(monkeypatch, error):
    from app.api.v1.endpoints import monitoring as monitoring_endpoints

    fake = AsyncMock(side_effect=error)
    monkeypatch.setattr(monitoring_endpoints, "run_macro_sync", fake)
    app = _app_with_user()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        response = await c.post("/api/v1/macro/sync")
    assert response.status_code == 503
    assert response.json()["detail"] == "macro_sync_unavailable"
    fake.assert_awaited_once()


async def test_macro_sync_endpoint_returns_runs_on_success(monkeypatch):
    from app.api.v1.endpoints import monitoring as monitoring_endpoints

    fake = AsyncMock(
        return_value=[
            SimpleNamespace(run_id="run:1", indicator_key="us_dff", rows_written=1),
        ]
    )
    monkeypatch.setattr(monitoring_endpoints, "run_macro_sync", fake)
    monkeypatch.setattr(monitoring_endpoints.precompute_service, "enqueue_hint", AsyncMock())
    app = _app_with_user()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        response = await c.post("/api/v1/macro/sync")
    assert response.status_code == 200
    assert response.json()["runs"] == [
        {"run_id": "run:1", "indicator_key": "us_dff", "rows_written": 1}
    ]
