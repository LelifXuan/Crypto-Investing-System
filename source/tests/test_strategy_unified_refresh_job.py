"""Tracked rebuild jobs for /strategy/unified (2026-10-11, E9, AGENTS §九).

验收口径（tech-debt E9 + T5 写事务拆分）：
- 冷读返回稳定 job 回执，重复冷读对同一品种去重到同一活动任务；
- stale 先 LKG，再由后台任务重建，回执随 payload 下发；
- 强制刷新转后台，不再在 GET 内同步重算；
- 请求路径不碰 writer session；job 内重算出锁（只读 session + 输入身份固定），
  setup/signal 事实记入 journal，由 writer 短事务整批写入 + 发布（失败整批
  回滚保旧快照），策略审计对在独立 writer session 落库；
- job 失败有明确 error 回执，不静默；degraded 构建照常发布（cache_state=stale），
  与 precompute worker 的发布语义一致。

RefreshJobService 是进程内单例：fixture 清空其内存状态并停用持久化，
避免测试写回 runtime 目录；结束取消遗留任务。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app.api.dependencies import get_db_session, get_db_writer_session
from app.main import create_app
from app.services.refresh_jobs import refresh_job_service


async def _dummy_db_session():
    yield object()


@pytest.fixture()
def isolated_job_service():
    svc = refresh_job_service
    saved = (svc._jobs, svc._dedupe, svc._tasks, svc._state_path)
    svc._jobs, svc._dedupe, svc._tasks = {}, {}, {}
    svc._state_path = None
    yield svc
    for task in svc._tasks.values():
        task.cancel()
    svc._jobs, svc._dedupe, svc._tasks, svc._state_path = saved


def _stub_payload(instrument: str = "btc-usdt-perp") -> dict:
    return {
        "instrument_id": instrument,
        "status": "ready",
        "snapshot_key": f"{instrument}:hash-e9",
        "payload_hash": "hash-e9",
        "unified_state": {"code": "NEUTRAL", "permission": "conditional"},
        "opportunity_decisions": {tf: {"trade_timeframe": tf} for tf in ("1w", "1d", "4h")},
    }


class _StubDbManager:
    """Records session lifecycles so the test can pin read/writer separation."""

    def __init__(self, calls: list[str]) -> None:
        self._calls = calls

    class _Session:
        def __init__(self, calls: list[str], label: str) -> None:
            self._calls = calls
            self._label = label

        async def __aenter__(self):
            self._calls.append(f"open:{self._label}")
            return object()

        async def __aexit__(self, *exc):
            self._calls.append(f"close:{self._label}")
            return False

    def session(self):
        return self._Session(self._calls, "read")

    def writer_session(self):
        return self._Session(self._calls, "writer")


def _patch_rebuild_stubs(monkeypatch, *, calls: list[str], upserts: list[dict], build):
    from app.services.strategy_unified import rebuild_job

    class _StubRepo:
        def __init__(self, session) -> None:  # noqa: ANN001
            self.session = session

        async def upsert_page_snapshot_cache(self, **kwargs):  # noqa: ANN003
            upserts.append(kwargs)

    class _StubService:
        def __init__(self, repository, write_journal=None, session_source=None) -> None:  # noqa: ANN001
            self.repository = repository
            self.write_journal = write_journal

        async def build_unified_strategy(self, instrument, *, force=False):  # noqa: ANN001, ANN003
            return await build(instrument, force=force)

    async def prepare():
        calls.append("prepare_dependencies")

    monkeypatch.setattr(rebuild_job, "_prepare_dependencies", prepare)
    monkeypatch.setattr(rebuild_job, "_prepare_analysis_inputs", AsyncMock())
    monkeypatch.setattr(rebuild_job, "db_manager", _StubDbManager(calls))
    monkeypatch.setattr(rebuild_job, "MarketRepository", _StubRepo)
    monkeypatch.setattr(rebuild_job, "UnifiedStrategyService", _StubService)
    return rebuild_job


@pytest.mark.asyncio
async def test_rebuild_operation_computes_outside_writer_and_gates_facts_and_publication(
    monkeypatch,
) -> None:
    calls: list[str] = []
    upserts: list[dict] = []
    rebuild_job = _patch_rebuild_stubs(
        monkeypatch,
        calls=calls,
        upserts=upserts,
        build=lambda instrument, *, force=False: _async(_stub_payload(instrument)),
    )

    result = await rebuild_job._rebuild_operation("BTC-USDT-PERP", reason="test")

    # T5：重算在只读 session（出锁）；journal 事实与发布在一个 writer 事务
    # 整批提交（§九.4）；无审计请求时不额外开审计 session。
    assert calls == [
        "prepare_dependencies",
        "open:read",
        "close:read",
        "open:writer",
        "close:writer",
    ], f"unexpected session lifecycle: {calls}"
    assert result["snapshot_key"] == "btc-usdt-perp:hash-e9"
    assert len(upserts) == 1
    kwargs = upserts[0]
    assert kwargs["page_type"] == "strategy_unified"
    assert kwargs["status"] == "ready"
    assert kwargs["cache_state"] == "fresh"
    assert kwargs["meta_json"] == {"reason": "test", "lane": "refresh_job"}
    assert kwargs["cache_key"] == rebuild_job.strategy_unified_cache_key("btc-usdt-perp")


@pytest.mark.asyncio
async def test_degraded_build_publishes_with_stale_cache_state(monkeypatch) -> None:
    calls: list[str] = []
    upserts: list[dict] = []
    payload = _stub_payload()
    payload["status"] = "degraded"
    payload["snapshot_key"] = None
    rebuild_job = _patch_rebuild_stubs(
        monkeypatch,
        calls=calls,
        upserts=upserts,
        build=lambda instrument, *, force=False: _async(payload),
    )

    result = await rebuild_job._rebuild_operation("btc-usdt-perp", reason="cold")

    assert result["snapshot_key"] == ""
    assert upserts[0]["cache_state"] == "stale", (
        "degraded builds publish like the precompute worker does: cache_state=stale"
    )


async def _async(value):
    return value


@pytest.mark.asyncio
async def test_enqueue_dedupes_active_job_per_instrument(monkeypatch, isolated_job_service):
    calls: list[str] = []
    upserts: list[dict] = []
    rebuild_job = _patch_rebuild_stubs(
        monkeypatch,
        calls=calls,
        upserts=upserts,
        build=lambda instrument, *, force=False: _async(_stub_payload(instrument)),
    )

    first = rebuild_job.enqueue_unified_rebuild("btc-usdt-perp", reason="cold_read")
    second = rebuild_job.enqueue_unified_rebuild("btc-usdt-perp", reason="forced_rebuild")
    other = rebuild_job.enqueue_unified_rebuild("eth-usdt-perp", reason="cold_read")

    assert first.job_id == second.job_id, (
        "repeated cold/forced requests for the same instrument must join the "
        "same active job (stable dedupe key, §九.2)"
    )
    assert other.job_id != first.job_id
    assert first.scope == "strategy_unified"
    assert first.status in {"queued", "running"}

    final = await refresh_job_service.wait(first.job_id, timeout_seconds=5)
    assert final.status == "success"
    assert final.result_cache_key == rebuild_job.strategy_unified_cache_key("btc-usdt-perp")
    btc_upserts = [u for u in upserts if u["instrument_id"] == "btc-usdt-perp"]
    assert len(btc_upserts) == 1, "the deduped second request must not rebuild again"


@pytest.mark.asyncio
async def test_job_failure_records_error_receipt(monkeypatch, isolated_job_service):
    calls: list[str] = []
    upserts: list[dict] = []
    rebuild_job = _patch_rebuild_stubs(
        monkeypatch,
        calls=calls,
        upserts=upserts,
        build=_raise_build,
    )

    receipt = rebuild_job.enqueue_unified_rebuild("btc-usdt-perp", reason="cold_read")
    final = await refresh_job_service.wait(receipt.job_id, timeout_seconds=5)

    assert final.status == "failed"
    assert "upstream timeout" in (final.error or ""), (
        "job failures must carry the error text — no silent blank (§九.2)"
    )
    assert upserts == [], "a failed build must not publish anything"


async def _raise_build(instrument, *, force=False):  # noqa: ANN001, ARG001
    raise RuntimeError("upstream timeout")


def test_cold_read_returns_tracked_job_receipt(monkeypatch, isolated_job_service) -> None:
    calls: list[str] = []
    upserts: list[dict] = []
    _patch_rebuild_stubs(
        monkeypatch,
        calls=calls,
        upserts=upserts,
        build=lambda instrument, *, force=False: _async(_stub_payload(instrument)),
    )

    async def no_cached_snapshot(self, cache_key):  # noqa: ANN001, ARG001
        return None

    monkeypatch.setattr(
        "app.repositories.market_repository.MarketRepository.get_page_snapshot_cache",
        no_cached_snapshot,
    )

    app = create_app(enable_lifespan=False)
    app.dependency_overrides[get_db_session] = _dummy_db_session
    app.dependency_overrides[get_db_writer_session] = _forbidden_writer_session
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get(
            "/api/v1/strategy/unified",
            params={"instrument_id": "btc-usdt-perp"},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "degraded"
    receipt = payload["refresh_job"]
    assert receipt["scope"] == "strategy_unified"
    assert receipt["status"] in {"queued", "running"}
    assert refresh_job_service.status(receipt["job_id"]).status in {
        "queued",
        "running",
        "success",
    }


def test_stale_read_serves_lkg_and_attaches_active_receipt(
    monkeypatch, isolated_job_service
) -> None:
    """stale 先 LKG（§九.2）：完整旧快照照常返回，回执附在其上供面板轮询。"""
    from datetime import UTC, datetime, timedelta

    calls: list[str] = []
    upserts: list[dict] = []
    _patch_rebuild_stubs(
        monkeypatch,
        calls=calls,
        upserts=upserts,
        build=lambda instrument, *, force=False: _async(_stub_payload(instrument)),
    )
    now = datetime.now(UTC)
    stale_row = SimpleNamespace(
        cache_key="strategy_unified:btc-usdt-perp:v3",
        payload_json={
            "instrument_id": "btc-usdt-perp",
            "status": "ready",
            "snapshot_key": "btc-usdt-perp:old",
            "unified_state": {"code": "NEUTRAL", "permission": "conditional"},
            "timeframe_stack": [
                {"timeframe": tf, "current_price": "100", "raw_status": {"cache_state": "fresh"}}
                for tf in ("1M", "1w", "1d", "4h", "1h", "15m")
            ],
            "opportunity_decisions": {tf: {"trade_timeframe": tf} for tf in ("1w", "1d", "4h")},
        },
        status="ready",
        cache_state="ready",
        snapshot_at=now,
        expires_at=now - timedelta(minutes=1),
        data_ts=now,
    )

    async def stale_snapshot(self, cache_key):  # noqa: ANN001, ARG001
        return stale_row

    async def fake_guard(repository, instrument_id, payload):  # noqa: ANN001, ARG001
        return payload, False

    monkeypatch.setattr(
        "app.repositories.market_repository.MarketRepository.get_page_snapshot_cache",
        stale_snapshot,
    )
    monkeypatch.setattr(
        "app.api.v1.endpoints.strategy._guard_cached_strategy",
        fake_guard,
    )

    app = create_app(enable_lifespan=False)
    app.dependency_overrides[get_db_session] = _dummy_db_session
    app.dependency_overrides[get_db_writer_session] = _forbidden_writer_session
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get(
            "/api/v1/strategy/unified",
            params={"instrument_id": "btc-usdt-perp"},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ready", "stale LKG must still serve the old snapshot"
    assert payload["cache_state"] == "stale"
    assert payload["refresh_state"] == "stale_revalidating"
    assert payload["snapshot_key"] == "btc-usdt-perp:old", (
        "the read path must serve the cached LKG, not wait for the rebuild"
    )
    receipt = payload["refresh_job"]
    assert receipt["scope"] == "strategy_unified"
    assert receipt["status"] in {"queued", "running", "success"}


def test_force_read_returns_receipt_and_never_touches_writer_session(
    monkeypatch, isolated_job_service
) -> None:
    calls: list[str] = []
    upserts: list[dict] = []
    _patch_rebuild_stubs(
        monkeypatch,
        calls=calls,
        upserts=upserts,
        build=lambda instrument, *, force=False: _async(_stub_payload(instrument)),
    )

    app = create_app(enable_lifespan=False)
    app.dependency_overrides[get_db_session] = _dummy_db_session
    app.dependency_overrides[get_db_writer_session] = _forbidden_writer_session
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get(
            "/api/v1/strategy/unified",
            params={"instrument_id": "btc-usdt-perp", "force": "true"},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["refresh_state"] == "requested"
    receipt = payload["refresh_job"]
    assert receipt["scope"] == "strategy_unified"
    final = refresh_job_service.status(receipt["job_id"])
    assert final.status in {"queued", "running", "success"}


async def _forbidden_writer_session():
    raise AssertionError("GET /strategy/unified must not acquire the writer session")
    yield  # pragma: no cover — makes this an async generator dependency


@pytest.mark.asyncio
async def test_degraded_rebuild_keeps_last_known_good(monkeypatch):
    calls, upserts = [], []
    rebuild_job = _patch_rebuild_stubs(
        monkeypatch,
        calls=calls,
        upserts=upserts,
        build=lambda instrument, *, force=False: _async({"status": "degraded"}),
    )

    async def get_cache(self, cache_key):
        return SimpleNamespace(payload_json=_stub_payload())

    monkeypatch.setattr(
        rebuild_job.MarketRepository, "get_page_snapshot_cache", get_cache, raising=False
    )
    with pytest.raises(RuntimeError, match="preserving_previous_snapshot"):
        await rebuild_job._rebuild_operation("btc-usdt-perp", reason="scan")
    assert upserts == []
    assert calls == [
        "prepare_dependencies",
        "open:read",
        "close:read",
        "open:writer",
        "close:writer",
    ]


@pytest.mark.asyncio
async def test_timeout_receipt_names_instrument_and_phase_instead_of_empty_error(
    monkeypatch, isolated_job_service
):
    import asyncio

    calls, upserts = [], []
    rebuild_job = _patch_rebuild_stubs(
        monkeypatch, calls=calls, upserts=upserts, build=_raise_build
    )

    async def stalled_dependency():
        await asyncio.Event().wait()

    monkeypatch.setattr(rebuild_job, "_prepare_dependencies", stalled_dependency)
    monkeypatch.setattr(rebuild_job, "REBUILD_TIMEOUT_SECONDS", 0.02)
    receipt = rebuild_job.enqueue_unified_rebuild("btc-usdt-perp", reason="test")
    final = await isolated_job_service.wait(receipt.job_id, timeout_seconds=1)
    assert final.status == "failed"
    assert "instrument=btc-usdt-perp" in final.error
    assert "phase=preparing_dependencies" in final.error
    assert "limit=0.02s" in final.error
    assert calls == [] and upserts == []


@pytest.mark.asyncio
async def test_optional_context_preparation_failure_stays_a_local_gap(monkeypatch, caplog):
    from unittest.mock import AsyncMock

    from app.services.strategy_unified import rebuild_job

    dashboard = AsyncMock(side_effect=ValueError("malformed optional source cache"))
    monkeypatch.setattr(rebuild_job.btc_derivatives_live_service, "dashboard", dashboard)
    await rebuild_job._prepare_dependencies()
    dashboard.assert_awaited_once_with(force=False)
    assert "strategy_context_dependency_unavailable" in caplog.text
