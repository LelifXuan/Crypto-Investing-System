"""性能整改回归守卫（PERF_UX_PROBE_REPORT §7 本轮执行项）。

- PERF-R1: 重型 CPU 端点必须经 asyncio.to_thread 让出事件循环，禁止回潮为
  async handler 内裸调（回潮症状：页面加载时全服务秒级停摆）。
- PERF-R3: 批量图表必须走 charts.js 构建队列分帧；共享模块禁止双份加载。
- PERF-R4: hint 预热必须带会话级去重与任务间隔，禁止 20 连发。
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

ASHARE = (ROOT / "app" / "api" / "v1" / "endpoints" / "ashare_etf.py").read_text(
    encoding="utf-8"
)
GOLD = (ROOT / "app" / "api" / "v1" / "endpoints" / "gold.py").read_text(
    encoding="utf-8"
)
LIVE = (ROOT / "app" / "services" / "btc_derivatives" / "live_service.py").read_text(
    encoding="utf-8"
)
CHARTS = (ROOT / "app" / "static" / "ui" / "charts.js").read_text(encoding="utf-8")
ANALYSIS = (ROOT / "app" / "static" / "pages" / "analysis.js").read_text(
    encoding="utf-8"
)
BTC = (ROOT / "app" / "static" / "pages" / "btc_derivatives.js").read_text(encoding="utf-8")
GOLD_JS = (ROOT / "app" / "static" / "pages" / "gold_v5.js").read_text(encoding="utf-8")
PRECOMPUTE = (ROOT / "app" / "static" / "core" / "precompute.js").read_text(encoding="utf-8")


# ---------- PERF-R1: 重型 CPU 移出事件循环 ----------


def test_heavy_cpu_endpoints_use_to_thread() -> None:
    assert re.search(r"asyncio\.to_thread\(\s*run_simulation", ASHARE)
    assert re.search(r"asyncio\.to_thread\(\s*_build_xaut_market_view", GOLD)
    assert re.search(r"asyncio\.to_thread\(\s*_compute_technical_indicators", GOLD)
    live_builds = re.findall(
        r"asyncio\.to_thread\(\s*self\.dashboard_builder\.build_dashboard", LIVE
    )
    assert len(live_builds) == 2


def test_gold_market_view_builder_is_explicitly_cpu_bound() -> None:
    assert "def _build_xaut_market_view" in GOLD
    assert "PERF-R1" in GOLD


# ---------- PERF-R3: 图表分帧 + 模块单实例 ----------


def test_chart_build_queue_exists_and_is_wired() -> None:
    assert "export function scheduleChartBuild" in CHARTS
    assert "export function clearChartBuildQueue" in CHARTS
    # destroy 必须清队列，防止卸载后陈旧构建落画布
    assert "clearChartBuildQueue();" in CHARTS
    assert "scheduleChartBuild(task)" in BTC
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
