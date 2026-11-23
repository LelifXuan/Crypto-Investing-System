from __future__ import annotations

import asyncio
import inspect
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.api.dependencies import get_db_session
from app.api.v1.endpoints.monitoring import get_macro_overview, get_monitoring_dashboard
from app.services.alerts_bundle import AlertsBundleService
from app.services.macro_overview import MacroOverviewService
from app.services.page_snapshot_cache import source_freshness

ROOT = Path(__file__).resolve().parents[1]


def test_monitoring_reads_do_not_wait_for_sqlite_writer_gate() -> None:
    for endpoint in (get_monitoring_dashboard, get_macro_overview):
        dependency = inspect.signature(endpoint).parameters["session"].default
        assert dependency.dependency is get_db_session


class _MacroRepo:
    async def list_latest_observations_by_key(self, **_kwargs):
        return []

    async def list_indicator_definitions(self, **_kwargs):
        return []

    async def list_macro_events(self, **_kwargs):
        return []


@pytest.mark.asyncio
async def test_macro_overview_read_path_never_fetches_external_history(monkeypatch) -> None:
    service = MacroOverviewService(_MacroRepo())  # type: ignore[arg-type]

    async def fail_if_called(*_args, **_kwargs):
        raise AssertionError("macro overview GET must be local-only")

    monkeypatch.setattr(service, "_apply_transform", fail_if_called)
    await service.build_overview(now=datetime(2026, 6, 23, tzinfo=UTC))


class _AlertsRepo:
    def __init__(self, cache) -> None:
        self.cache = cache

    async def get_page_snapshot_cache(self, _cache_key):
        return self.cache


def _stale_alert_cache():
    return SimpleNamespace(
        payload_json={
            "chip_structure": None,
            "divergence_summary": None,
            "technical_risk": None,
            "alert_events": [],
            "final_decision": {},
            "contract_snapshot": {},
        },
        cache_state="ready",
        status="ready",
        snapshot_at=datetime.now(UTC) - timedelta(minutes=10),
        data_ts=datetime.now(UTC) - timedelta(hours=2),
        source_updated_at=datetime.now(UTC) - timedelta(hours=2),
        expires_at=datetime.now(UTC) - timedelta(minutes=5),
        source_version="v3",
        cost_ms=50,
    )


def test_stale_alert_bundle_returns_without_synchronous_refresh() -> None:
    service = AlertsBundleService(_AlertsRepo(_stale_alert_cache()))  # type: ignore[arg-type]

    async def fail_refresh(*_args, **_kwargs):
        raise AssertionError("GET must not synchronously rebuild stale alerts")

    service.refresh_bundle = fail_refresh  # type: ignore[method-assign]
    result = asyncio.run(service.get_bundle("btc-usdt-perp", "1d", allow_refresh=True))

    assert result.cache_state == "stale"
    assert result.refresh_enqueued is True


def test_source_freshness_uses_business_timeframe_not_cache_age() -> None:
    now = datetime(2026, 6, 23, 12, tzinfo=UTC)

    daily = source_freshness(now - timedelta(hours=40), "1d", now=now)
    hourly = source_freshness(now - timedelta(hours=2), "1h", now=now)
    very_old = source_freshness(now - timedelta(days=4), "1d", now=now)

    assert daily.state == "usable_stale"
    assert hourly.state == "usable_stale"
    assert very_old.state == "expired"


def test_frontend_critical_paths_are_progressive() -> None:
    analysis = (ROOT / "app/static/pages/analysis.js").read_text(encoding="utf-8")
    monitoring = (ROOT / "app/static/pages/monitoring.js").read_text(encoding="utf-8")
    # 2026-07-31: gold_v4.js was superseded by gold_v5.js during the
    # gold allocation page V4 → V5 refactor (analysis-page visual alignment).
    # The page id is still 'gold-allocation' (see main.js) but the source
    # filename is now gold_v5.js.
    gold = (ROOT / "app/static/pages/gold_v5.js").read_text(encoding="utf-8")
    main = (ROOT / "app/static/main.js").read_text(encoding="utf-8")

    initial_analysis = analysis[
        analysis.index("async function loadAll") : analysis.index("function renderChartBatch")
    ]
    assert "Promise.all([" not in initial_analysis
    assert "preferLive: true" not in initial_analysis
    assert "enhanceLatestMark" in analysis

    assert "macroPromise.then" in monitoring
    monitoring_load = monitoring[monitoring.index("async function loadDashboard") :]
    assert "await api.getMacroOverview" not in monitoring_load

    # 2026-07-31: gold_v5.js exports renderGoldV5 (not renderGoldV4 nor
    # renderGoldAllocation — the V5 refactor renamed the entry point).
    render_gold = gold[gold.index("export async function renderGoldV5") :]
    assert "await loadExecutionPlan()" not in render_gold
    # 2026-07-31: gold_v5.js exports a top-level `ready = true` const
    # (not a loadPromise). The lifecycle exports renderGoldV5, unmount, ready.
    assert "export const ready" in render_gold

    assert "https://cdn.jsdelivr.net/npm/chart.js" not in main
    assert "/static/vendor/chart.umd.js" in main


def test_chart_animation_is_disabled_on_first_paint_too() -> None:
    """图表动画必须在**首次绘制**也关闭（2026-11-22 性能审查）。

    ``analysisWorkbench.chartConfig`` 原本只在 ``chartSnapshots.has(key)`` 为真时
    关动画——也就是首屏开动画、后续刷新关，正好反了。实测（自有实例 8254，
    2560×1440，6 次全新 context）：

    - 原实现：最大长任务 165/62/61/62/61/60 ms，中位 61.5 ms；
    - 改为首屏也不 animate：155/78/0/0/0/0，中位 0 ms。

    首屏是最需要快的时刻，所以这里不允许动画重新变成"opt-in for first render"。
    """
    workbench = (ROOT / "app/static/pages/analysisWorkbench.js").read_text(encoding="utf-8")
    start = workbench.index("chartConfig(key, config)")
    block = workbench[start : start + 700]
    # 无条件关闭：不再出现"只有后续刷新才关"的分支。
    assert "config.options = { ...config.options, animation: false };" in block
    assert "if (chartSnapshots.has(key)) config.options" not in block
