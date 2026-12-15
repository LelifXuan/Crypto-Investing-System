"""性能整改回归守卫（PERF_UX_PROBE_REPORT §7 本轮执行项）。

- PERF-R1: 重型 CPU 端点必须经 asyncio.to_thread 让出事件循环，禁止回潮为
  async handler 内裸调（回潮症状：页面加载时全服务秒级停摆）。
- PERF-R3: 批量图表必须走 charts.js 构建队列分帧；共享模块禁止双份加载。
- PERF-R4: hint 预热必须带会话级去重与任务间隔，禁止 20 连发。
"""

import ast
import re
import threading
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

ROOT = Path(__file__).resolve().parents[1]

ASHARE = (ROOT / "app" / "api" / "v1" / "endpoints" / "ashare_etf.py").read_text(encoding="utf-8")
GOLD = (ROOT / "app" / "api" / "v1" / "endpoints" / "gold.py").read_text(encoding="utf-8")
LIVE = (ROOT / "app" / "services" / "btc_derivatives" / "live_service.py").read_text(
    encoding="utf-8"
)
CHARTS = (ROOT / "app" / "static" / "ui" / "charts.js").read_text(encoding="utf-8")
ANALYSIS = (ROOT / "app" / "static" / "pages" / "analysis.js").read_text(encoding="utf-8")
BTC = (ROOT / "app" / "static" / "pages" / "btc_derivatives.js").read_text(encoding="utf-8")
GOLD_JS = (ROOT / "app" / "static" / "pages" / "gold_v5.js").read_text(encoding="utf-8")
PRECOMPUTE = (ROOT / "app" / "static" / "core" / "precompute.js").read_text(encoding="utf-8")


# ---------- PERF-R1: 重型 CPU 移出事件循环 ----------


def test_heavy_cpu_endpoints_use_to_thread() -> None:
    assert re.search(r"asyncio\.to_thread\(\s*run_simulation", ASHARE)
    assert re.search(r"asyncio\.to_thread\(\s*_build_xaut_market_view", GOLD)
    live_builds = re.findall(
        r"asyncio\.to_thread\(\s*self\.dashboard_builder\.build_dashboard", LIVE
    )
    assert len(live_builds) == 2


@pytest.mark.asyncio
async def test_gold_indicators_run_in_worker_thread(monkeypatch):
    """One offload can cover the entire market view and its indicator work."""
    from app.api.v1.endpoints import gold

    now = datetime.now(UTC)
    candles = [
        SimpleNamespace(
            ts_open=now - timedelta(days=24 - i),
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("99"),
            close=Decimal("100"),
            volume=Decimal("1"),
            source="thread-fixture",
        )
        for i in range(25)
    ]
    repository = SimpleNamespace(list_candles=AsyncMock(return_value=candles))
    policy_repository = SimpleNamespace(
        latest=AsyncMock(return_value=None), execution_state=AsyncMock(return_value={})
    )
    monkeypatch.setattr(gold, "MarketRepository", lambda _session: repository)
    monkeypatch.setattr(gold, "GoldPolicyRepository", lambda _session: policy_repository)
    monkeypatch.setattr(gold, "_macro_payload", AsyncMock(return_value={}))
    monkeypatch.setattr(gold.GoldDerivativesService, "read_cached_snapshot", lambda _self: {})
    original = gold._compute_technical_indicators
    threads = []

    def track_thread(normalized):
        threads.append(threading.get_ident())
        return original(normalized)

    monkeypatch.setattr(gold, "_compute_technical_indicators", track_thread)
    event_loop_thread = threading.get_ident()
    result = await gold.get_gold_workbench(
        user=SimpleNamespace(tenant_id="test", user_id="test"), session=object()
    )
    assert threads and all(thread != event_loop_thread for thread in threads)
    assert result.technical_summary["rsi14"] is None
    assert result.technical_summary["bollinger_pctb"] is None


def test_gold_market_view_builder_is_explicitly_cpu_bound() -> None:
    assert "def _build_xaut_market_view" in GOLD
    assert "PERF-R1" in GOLD


# ---------- PERF-R3: 图表分帧 + 模块单实例 ----------


def test_chart_build_queue_exists_and_is_wired() -> None:
    assert "export function scheduleChartBuild" in CHARTS
    assert "export function clearChartBuildQueue" in CHARTS
    # destroy 必须清队列，防止卸载后陈旧构建落画布
    assert "clearChartBuildQueue();" in CHARTS
    # Both initial/remote rendering and a local chart projection stay queued.
    # The callback form also checks epoch/connectivity before touching a canvas.
    assert BTC.count("scheduleChartBuild(() => {") >= 2
    assert "epoch !== pageEpoch" in BTC and "!canvas.isConnected" in BTC
    assert "scheduleChartBuild(() => {" in GOLD_JS


def test_shared_core_modules_load_without_version_suffix() -> None:
    # 带 ?v= 与不带是两个 URL：浏览器双份下载 + 双份实例化。
    # 共享 core/ui 模块必须全部走无版本路径（入口模块才带版本）。
    for line in ANALYSIS.splitlines():
        if "import(" in line and ("core/" in line or "ui/" in line):
            assert "?v=" not in line, line
    assert "assetVersion" not in ANALYSIS


# ---------- PERF-R4: hint 预热节流 ----------


def test_precompute_hint_bursts_are_deduped_and_spaced() -> None:
    assert "shouldFireHint" in PRECOMPUTE
    assert "HINT_DEDUPE_TTL_MS" in PRECOMPUTE
    assert "HINT_JOB_SPACING_MS" in PRECOMPUTE
    # 两处批量 warmup 都必须过节流
    assert PRECOMPUTE.count("shouldFireHint(") >= 3


# ---------- P0b: worker / 后台 CPU 段让出事件循环 ----------

COMPUTED = (ROOT / "app" / "services" / "computed_dataset_cache.py").read_text(encoding="utf-8")
MARKET = (ROOT / "app" / "services" / "market_data_bundle.py").read_text(encoding="utf-8")
MON_DASH = (ROOT / "app" / "services" / "monitoring_dashboard.py").read_text(encoding="utf-8")
SNAP = (ROOT / "app" / "services" / "structure" / "snapshot_service.py").read_text(encoding="utf-8")
WORKER = (ROOT / "app" / "workers" / "precompute_worker.py").read_text(encoding="utf-8")


def test_worker_cpu_kernels_use_to_thread() -> None:
    assert re.search(r"asyncio\.to_thread\(\s*self\._build_indicator_series", COMPUTED)
    assert re.search(r"asyncio\.to_thread\(\s*jsonable_encoder", COMPUTED)
    assert re.search(r"asyncio\.to_thread\(\s*self\._build_payload", MARKET)
    assert len(re.findall(r"asyncio\.to_thread\(\s*self\._terminal_summary_payload", MON_DASH)) == 2
    # Refresh, cached candles and published candles must each await the
    # off-loop publisher. A call count can miss one path and double-count another.
    publishers = {
        method.name
        for method in ast.walk(ast.parse(SNAP))
        if isinstance(method, ast.AsyncFunctionDef)
        for node in ast.walk(method)
        if isinstance(node, ast.Await)
        and isinstance(node.value, ast.Call)
        and ast.unparse(node.value.func) == "self._build_for_publication"
    }
    assert publishers == {
        "refresh_snapshot",
        "persist_bundle_cache",
        "persist_bundle_from_published",
    }
    assert re.search(r"asyncio\.to_thread\(\s*self\._build_bundle_from_candles", SNAP)
    assert "self._build_bundle_from_candles(" not in SNAP
    assert re.search(r"asyncio\.to_thread\(\s*dataclasses\.asdict", WORKER)


# ---------- 资产瘦身：knowledge 正文懒加载 ----------

KNOWLEDGE = (ROOT / "app" / "static" / "core" / "knowledge.js").read_text(encoding="utf-8")
EXTENDED_PATH = ROOT / "app" / "static" / "core" / "knowledgeExtended.js"
KNOWLEDGE_PAGE = (ROOT / "app" / "static" / "pages" / "knowledge.js").read_text(encoding="utf-8")
MAIN = (ROOT / "app" / "static" / "main.js").read_text(encoding="utf-8")
STYLES = (ROOT / "app" / "static" / "styles.css").read_text(encoding="utf-8")
EDITORIAL = (ROOT / "app" / "static" / "editorial.css").read_text(encoding="utf-8")
GOLD_JS = (ROOT / "app" / "static" / "pages" / "gold_v5.js").read_text(encoding="utf-8")


def test_knowledge_notes_split_is_lazy() -> None:
    assert EXTENDED_PATH.is_file()
    assert "knowledgeNotes" in EXTENDED_PATH.read_text(encoding="utf-8")
    # 核心块只留检索/tooltip 短字段；正文长字段随扩展块懒加载
    # 拆分前 210KB（UTF-8 字节）；核心只剩检索/tooltip 字段
    assert len(KNOWLEDGE.encode("utf-8")) < 170_000
    assert 'await import("../core/knowledgeExtended.js")' in KNOWLEDGE_PAGE
    assert "mergedSections" in KNOWLEDGE_PAGE


# ---------- P3: 按导航意图预载 ----------


def test_navigation_intent_does_not_schedule_cross_page_data() -> None:
    # A cache-miss GET may start source work; page reads belong to mount(),
    # not an unconditional idle queue (including the old strategy preload).
    assert "IDLE_DATA_PREFETCH" not in MAIN
    assert "scheduleIdleModulePrefetch" not in MAIN
    assert "scheduleIdleDataPrefetch" not in MAIN
    assert 'setTimeout(() => prefetchPage("ai-strategy")' not in MAIN
    assert 'document.addEventListener("pointerover"' in MAIN
    assert 'document.addEventListener("focusin"' in MAIN


# ---------- 设计项：gate 语义 + 小字下限 ----------


def test_gold_gate_rows_show_gate_state_not_action_verbs() -> None:
    assert "function gateLabelForStatus" in GOLD_JS
    assert "gateLabelForStatus(chipCode)" in GOLD_JS


def test_small_font_floor_is_enforced() -> None:
    assert "font-size: max(11px" in STYLES
    for name, css in (("styles.css", STYLES), ("editorial.css", EDITORIAL)):
        for match in re.finditer(r"font-size: *([0-9.]+)px", css):
            assert float(match.group(1)) >= 11, f"{name} 破坏小字下限: {match.group(0)}"
