"""Macro failures must not reuse a poisoned SQLite transaction."""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.core.config import settings
from app.core.db import DatabaseManager
from app.db.models.market import IndicatorMonitoringPolicy
from app.services.indicator_monitoring import IndicatorMonitoringService
from app.services.monitoring_dashboard import MonitoringDashboardService


def policy(key="example"):
    return IndicatorMonitoringPolicy(
        policy_id=f"policy:{key}", indicator_key=key, scope_type="global", mode="cron"
    )


def database_error():
    return OperationalError("write", None, Exception("database is locked"))


@pytest.mark.asyncio
async def test_provider_failure_records_health_in_the_existing_transaction(monkeypatch):
    repo = SimpleNamespace(list_monitoring_policies=AsyncMock(return_value=[policy()]))
    service = IndicatorMonitoringService(repo)
    monkeypatch.setattr(
        service, "run_policy", AsyncMock(side_effect=ValueError("source unavailable"))
    )
    health = AsyncMock()
    monkeypatch.setattr(service, "_record_macro_source_health", health)
    monkeypatch.setattr(service, "_refresh_macro_source_health", AsyncMock())
    from app.core.db import db_manager

    def forbidden_session():
        raise AssertionError("a new writer connection would contend with the active transaction")

    monkeypatch.setattr(db_manager, "session", forbidden_session)
    assert await service.sync_macro() == []
    assert health.await_count == 1
    assert health.await_args.kwargs["status"] == "error"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["database", "timeout"])
async def test_failure_rolls_back_and_releases_writer_before_next_transaction(
    tmp_path, monkeypatch, kind
):
    monkeypatch.setattr(settings, "database_url", f"sqlite+aiosqlite:///{tmp_path / 'macro.db'}")
    monkeypatch.setattr(settings, "macro_sync_task_timeout_seconds", 0.05)
    manager = DatabaseManager()
    await manager.connect()
    try:
        async with manager.engine.begin() as connection:
            await connection.execute(text("CREATE TABLE probe (value TEXT NOT NULL)"))
        repo = SimpleNamespace(list_monitoring_policies=AsyncMock(return_value=[policy()]))
        service = IndicatorMonitoringService(repo)
        health = AsyncMock()
        monkeypatch.setattr(service, "_record_macro_source_health", health)
        monkeypatch.setattr(service, "_refresh_macro_source_health", AsyncMock())
        with pytest.raises(OperationalError if kind == "database" else TimeoutError):
            async with manager.writer_session() as session:

                async def failing_run(*args, **kwargs):
                    await session.execute(text("INSERT INTO probe VALUES ('uncommitted')"))
                    if kind == "database":
                        raise database_error()
                    await asyncio.sleep(10)

                monkeypatch.setattr(service, "run_policy", failing_run)
                await service.sync_macro()
        health.assert_not_awaited()
        async with manager.writer_session() as session:
            await session.execute(text("INSERT INTO probe VALUES ('next')"))
            rows = (await session.execute(text("SELECT value FROM probe"))).scalars().all()
            assert rows == ["next"]
    finally:
        await manager.disconnect()


@pytest.mark.asyncio
async def test_database_failure_does_not_attempt_to_finish_a_poisoned_run(monkeypatch):
    repo = SimpleNamespace(
        get_indicator_definition=AsyncMock(return_value=object()),
        add_indicator_run=AsyncMock(return_value=SimpleNamespace(run_id="run")),
        finish_indicator_run=AsyncMock(),
    )
    service = IndicatorMonitoringService(repo)
    monkeypatch.setattr(service, "_sync_definition", AsyncMock(side_effect=database_error()))
    with pytest.raises(OperationalError):
        await service.run_policy(policy())
    repo.finish_indicator_run.assert_not_awaited()


@pytest.mark.asyncio
async def test_total_batch_timeout_bounds_several_individually_fast_policies(monkeypatch):
    monkeypatch.setattr(settings, "macro_sync_task_timeout_seconds", 1)
    monkeypatch.setattr(settings, "macro_sync_batch_timeout_seconds", 0.07)
    repo = SimpleNamespace(
        list_monitoring_policies=AsyncMock(return_value=[policy("a"), policy("b"), policy("c")])
    )
    service = IndicatorMonitoringService(repo)
    health = AsyncMock()
    monkeypatch.setattr(service, "_record_macro_source_health", health)

    async def short_policy(*args, **kwargs):
        await asyncio.sleep(0.04)
        return SimpleNamespace(rows_written=0)

    monkeypatch.setattr(service, "run_policy", short_policy)
    with pytest.raises(TimeoutError):
        await service.sync_macro()
    health.assert_not_awaited()


@pytest.mark.asyncio
async def test_macro_provider_fallback_does_not_swallow_database_failure(monkeypatch):
    repo = SimpleNamespace(latest_observation=AsyncMock(return_value=None))
    service = IndicatorMonitoringService(repo)
    provider = SimpleNamespace(
        provider_key="fred",
        supports=lambda *args: True,
        fetch_latest=AsyncMock(
            return_value=SimpleNamespace(observation_ts=datetime.now(UTC), value=1)
        ),
    )
    monkeypatch.setattr(service.macro_provider_registry, "resolve", lambda **kwargs: provider)
    monkeypatch.setattr(
        service, "_record_macro_source_health", AsyncMock(side_effect=database_error())
    )
    definition = SimpleNamespace(
        indicator_key="example",
        source_provider="fred",
        source_kind="raw_series",
        calc_params_json={"external_symbol": "DGS10"},
    )
    with pytest.raises(OperationalError):
        await service._sync_macro_definition(definition, policy(), "run")
    assert provider.fetch_latest.await_count == 1


@pytest.mark.asyncio
async def test_onchain_sync_propagates_database_failure(monkeypatch):
    from app.services.onchain import policy_adapter

    monkeypatch.setattr(
        policy_adapter, "ensure_defillama_definitions", AsyncMock(side_effect=database_error())
    )
    with pytest.raises(OperationalError):
        await IndicatorMonitoringService(object()).sync_onchain()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method",
    ["_load_cached_unified_row", "_load_cached_alerts_bundle", "_load_cached_strategy_bundle"],
)
async def test_dashboard_cache_read_propagates_database_failure(method):
    repo = SimpleNamespace(get_page_snapshot_cache=AsyncMock(side_effect=database_error()))
    service = MonitoringDashboardService(repo)
    args = ("btc-usdt-perp",) if method == "_load_cached_unified_row" else ("btc-usdt-perp", "1d")
    with pytest.raises(OperationalError):
        await getattr(service, method)(*args)


@pytest.mark.asyncio
async def test_dashboard_does_not_continue_after_macro_database_error(monkeypatch):
    service = MonitoringDashboardService(object())
    monkeypatch.setattr(service, "_category_is_stale", AsyncMock(return_value=True))
    overview = AsyncMock()
    monkeypatch.setattr(service, "_macro_overview_payload", overview)
    monkeypatch.setattr(
        IndicatorMonitoringService, "sync_macro", AsyncMock(side_effect=database_error())
    )
    with pytest.raises(OperationalError):
        await service.refresh_bundle("btc-usdt-perp", "1d")
    overview.assert_not_awaited()


@pytest.mark.asyncio
async def test_refresh_endpoint_returns_503_and_rolls_back_failed_session(tmp_path, monkeypatch):
    from app.api import dependencies
    from app.api.dependencies import CurrentUser, get_current_user
    from app.main import create_app

    monkeypatch.setattr(settings, "database_url", f"sqlite+aiosqlite:///{tmp_path / 'api.db'}")
    manager = DatabaseManager()
    await manager.connect()
    monkeypatch.setattr(dependencies, "db_manager", manager)
    try:
        async with manager.engine.begin() as connection:
            await connection.execute(text("CREATE TABLE probe (value TEXT NOT NULL)"))

        async def fail_after_write(service, *args, **kwargs):
            await service.repository.session.execute(
                text("INSERT INTO probe VALUES ('uncommitted')")
            )
            raise database_error()

        monkeypatch.setattr(MonitoringDashboardService, "refresh_bundle", fail_after_write)
        app = create_app(enable_lifespan=False)
        app.dependency_overrides[get_current_user] = lambda: CurrentUser(
            user_id="u", tenant_id="t", username="test", roles=["analyst"], is_active=True
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post("/api/v1/monitoring/dashboard/refresh")
            schema = (await client.get("/openapi.json")).json()
        assert response.status_code == 503
        assert response.json()["detail"] == "monitoring_refresh_unavailable"
        assert "503" in schema["paths"]["/api/v1/monitoring/dashboard/refresh"]["post"]["responses"]
        assert "503" in schema["paths"]["/api/v1/macro/sync"]["post"]["responses"]
        async with manager.writer_session() as session:
            assert (await session.execute(text("SELECT value FROM probe"))).scalars().all() == []
            await session.execute(text("INSERT INTO probe VALUES ('next')"))
    finally:
        await manager.disconnect()


@pytest.mark.asyncio
async def test_lightweight_macro_phase_timeout_releases_writer(tmp_path, monkeypatch, caplog):
    from app.workers import indicator_monitor

    monkeypatch.setattr(settings, "database_url", f"sqlite+aiosqlite:///{tmp_path / 'worker.db'}")
    manager = DatabaseManager()
    await manager.connect()
    monkeypatch.setattr(indicator_monitor, "db_manager", manager)
    monkeypatch.setattr(indicator_monitor, "MACRO_SYNC_PHASE_TIMEOUT_SECONDS", 0.05)

    class Repository:
        def __init__(self, session):
            self.session = session

        async def list_indicator_observations(self, *, category, limit):
            return (
                [] if category == "macro" else [SimpleNamespace(observation_ts=datetime.now(UTC))]
            )

    async def fake_run_macro_sync(*, database=None, registry=None):
        # 阶段边界的最坏情形：publish 侧短 writer 事务已写入后挂起；外层
        # wait_for 必须取消它，事务回滚且写锁释放（T1/I2 后宏观阶段经
        # run_macro_sync 管理自己的短写会话）。
        async with database.writer_session() as session:
            await session.execute(text("INSERT INTO probe VALUES ('uncommitted')"))
            await asyncio.sleep(10)

    monkeypatch.setattr(indicator_monitor, "MarketRepository", Repository)
    monkeypatch.setattr(indicator_monitor, "run_macro_sync", fake_run_macro_sync)
    monkeypatch.setattr(
        indicator_monitor.IndicatorMonitorWorker, "_stale_instruments", AsyncMock(return_value=[])
    )
    try:
        async with manager.engine.begin() as connection:
            await connection.execute(text("CREATE TABLE probe (value TEXT NOT NULL)"))
        await asyncio.wait_for(
            indicator_monitor.IndicatorMonitorWorker()._run_lightweight_refresh(), 2
        )
        assert "macro sync timed out" in caplog.text
        async with manager.writer_session() as session:
            assert (await session.execute(text("SELECT value FROM probe"))).scalars().all() == []
            await session.execute(text("INSERT INTO probe VALUES ('next')"))
    finally:
        await manager.disconnect()
