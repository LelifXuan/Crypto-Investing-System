"""Cross-page directional consistency probe (2026-10-11, AGENTS §跨页闭环).

真实浏览器走页（Playwright），在导航过程中捕获页面自然发起的 API 响应体，
然后对同一 instrument / timeframe 做跨页闭环断言：

1. 同源：监控页 canonical 方向必须来自统一策略的已发布快照
   （cross_page_check.strategy_snapshot_id == /strategy/unified 的 snapshot_key）。
2. 一致：cross_page_check.status == aligned 时，监控显示 bias 必须与统一
   策略 timeframe_stack[1d].direction 同向；conflict 时 main_conflict 必须
   非空（矛盾显性，不允许静默合并）。
3. 等待态闭环：strategy 方向不可用时，监控摘要必须是等待态
   （pending_strategy / 待确认 headline），不得伪造方向。
4. 策略页矩阵投影：scan 的 BTC×1d 单元方向与 unified opportunity_decisions
   同周期 side 同向（同一发布源的投影），快照身份字段对齐。
5. 结构页同源：监控 module_scores.structure 的状态与 structure bundle 的
   综合方向同词汇表（两者消费同一 structure_bundle 发布快照）。

用法：
    BASE_URL=http://127.0.0.1:8002 python tests/cross_page_consistency_probe.py
退出码 0 = 闭环成立；1 = 打印每条失败断言。只诊断不修改任何状态。
"""

from __future__ import annotations

import os
import sys

from playwright.sync_api import sync_playwright

BASE_URL = os.getenv("BASE_URL", "http://127.0.0.1:8002").rstrip("/")
INSTRUMENT = os.getenv("PROBE_INSTRUMENT", "btc-usdt-perp")
TIMEFRAME = os.getenv("PROBE_TIMEFRAME", "1d")

DIRECTION_MAP = {
    "LONG": {"LONG", "BULLISH", "偏多", "做多"},
    "SHORT": {"SHORT", "BEARISH", "偏空", "做空"},
    "WAIT": {"WAIT", "NEUTRAL", "NONE", "中性", "等待", ""},
}


def _direction(value) -> str:
    text = str(value or "").strip().upper()
    for canonical, vocabulary in DIRECTION_MAP.items():
        if text in vocabulary:
            return canonical
    return "WAIT"


def _timeframe_node(payload: dict, timeframe: str) -> dict:
    stack = payload.get("timeframe_stack")
    if isinstance(stack, list):
        for item in stack:
            if isinstance(item, dict) and item.get("timeframe") == timeframe:
                return item
    elif isinstance(stack, dict):
        node = stack.get(timeframe)
        if isinstance(node, dict):
            return node
    return {}


def collect(page, url: str, api_prefixes: tuple[str, ...], settle_ms: int) -> dict[str, dict]:
    """打开页面，捕获以 api_prefixes 开头的响应体（最后一个为准）。"""
    captured: dict[str, dict] = {}

    def on_response(response):
        for prefix in api_prefixes:
            if prefix in response.url:
                try:
                    captured[prefix] = response.json()
                except Exception:
                    pass

    page.on("response", on_response)
    page.goto(url, wait_until="domcontentloaded", timeout=30_000)
    page.wait_for_timeout(settle_ms)
    page.remove_listener("response", on_response)
    return captured


def main() -> int:
    failures: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        ctx = browser.new_context(viewport={"width": 2560, "height": 1600})
        page = ctx.new_page()

        # 1) AI 策略页：scan（矩阵投影源）+ unified（发布快照本体）。
        #    unified 由「点击 BTC×1d 矩阵格」的真实用户路径触发加载——
        #    这同时验证抽屉读取的是同一发布快照。
        captured: dict[str, dict] = {}

        def on_response(response):
            for prefix in ("/api/v1/strategy/scan", "/api/v1/strategy/unified"):
                if prefix in response.url:
                    try:
                        captured[prefix] = response.json()
                    except Exception:
                        pass

        page.on("response", on_response)
        page.goto(f"{BASE_URL}/strategy-page", wait_until="domcontentloaded", timeout=30_000)
        page.wait_for_timeout(5000)
        try:
            cell = page.locator(
                f'.scan-cell-btn[data-instrument="{INSTRUMENT}"][data-timeframe="{TIMEFRAME}"]'
            )
            if cell.count() > 0 and cell.is_enabled():
                cell.click(timeout=5_000)
                page.wait_for_timeout(3500)
        except Exception:
            pass  # 格子不可点（等待态）——unified 断言降级为可选
        if "/api/v1/strategy/unified" not in captured:
            # 等待态矩阵没有可点格子：退而在同一页面上下文里发起同源读取
            # （与页面同 origin、同发布快照），保证快照身份断言始终参与。
            try:
                captured["/api/v1/strategy/unified"] = page.evaluate(
                    """async (instrument) => {
                        const res = await fetch(
                            `/api/v1/strategy/unified?instrument_id=${instrument}`,
                            { cache: "no-store" }
                        );
                        return await res.json();
                    }""",
                    INSTRUMENT,
                )
            except Exception:
                pass
        page.remove_listener("response", on_response)
        scan = captured.get("/api/v1/strategy/scan") or {}
        unified = captured.get("/api/v1/strategy/unified") or {}

        # 2) 监控总览：dashboard（terminal_summary + cross_page_check）
        monitoring_caps = collect(
            page,
            f"{BASE_URL}/monitoring-page",
            ("/api/v1/monitoring/dashboard",),
            settle_ms=5000,
        )
        dashboard = monitoring_caps.get("/api/v1/monitoring/dashboard") or {}

        # 3) 形态结构页：structure bundle（监控 structure 模块的同源数据）
        structure_caps = collect(
            page,
            f"{BASE_URL}/structure-page",
            ("/api/v1/structure/tab/bundle",),
            settle_ms=4500,
        )
        structure = structure_caps.get("/api/v1/structure/tab/bundle") or {}
        ctx.close()
        browser.close()

    # ---- 断言 1：同源快照身份 ----
    summary = (dashboard.get("terminal_summary") or {}) if isinstance(dashboard, dict) else {}
    check = summary.get("cross_page_check") or {}
    unified_key = unified.get("snapshot_key")
    if not check:
        failures.append("监控 terminal_summary 缺少 cross_page_check（后端未透传核验结论）")
    elif unified_key and check.get("strategy_snapshot_id") != unified_key:
        failures.append(
            f"快照身份不同源：监控引用 {check.get('strategy_snapshot_id')!r}，"
            f"统一策略发布 {unified_key!r}"
        )

    # ---- 断言 2：方向一致 / 冲突显性 ----
    strategy_direction = _direction(_timeframe_node(unified, TIMEFRAME).get("direction"))
    canonical_direction = _direction(summary.get("bias"))
    status = str(check.get("status") or "missing")
    if status == "aligned":
        if canonical_direction != strategy_direction:
            failures.append(
                f"aligned 但方向不一致：监控 bias={summary.get('bias')!r}，"
                f"策略 {TIMEFRAME}={_timeframe_node(unified, TIMEFRAME).get('direction')!r}"
            )
        if summary.get("main_conflict"):
            failures.append("aligned 却携带 main_conflict（核验语义被污染）")
    elif status == "conflict":
        if not summary.get("main_conflict"):
            failures.append("conflict 状态但 main_conflict 为空——跨页矛盾被静默吞掉")
        if canonical_direction != strategy_direction:
            failures.append("conflict 时 canonical 未以统一策略为准（rival verdict 泄漏进结论）")
    elif status in {"unavailable", "stale_sources"} or status == "missing":
        if not (summary.get("pending_strategy") or "等待" in str(summary.get("headline") or "")):
            failures.append(
                f"策略快照不可用（status={status}）但监控未进入等待态："
                f"headline={summary.get('headline')!r}"
            )
    # timeframe_divergence：canonical 仍以策略日线为准，注记由前端渲染（不在此断言 UI）

    # ---- 断言 3：等待态不伪造方向 ----
    if not strategy_direction and summary.get("pending_strategy") is not True:
        # 策略无方向而监控未声明 pending —— 允许 headline 等待态兜底
        if "等待" not in str(summary.get("headline") or ""):
            failures.append("统一策略无方向，监控摘要未进入等待态也无 pending 标记")

    # ---- 断言 4：策略页矩阵投影同源 ----
    items = (scan.get("items") or scan.get("matrix") or []) if isinstance(scan, dict) else []
    scan_row = None
    if isinstance(items, list):
        for item in items:
            if (
                str(item.get("instrument_id") or "") == INSTRUMENT
                and str(item.get("timeframe") or "") == TIMEFRAME
            ):
                scan_row = item
                break
    opportunity = (unified.get("opportunity_decisions") or {}).get(TIMEFRAME) or {}
    if scan_row is not None and opportunity:
        scan_side = str(scan_row.get("side") or scan_row.get("direction") or "").upper()
        unified_side = str(opportunity.get("side") or "").upper()
        # 口径归一（opportunity_scanner 投影契约）：unified 的 NONE（无交易
        # 方向）在矩阵格上显示为 WAIT（等待）——同一状态两种词汇，非矛盾。
        if unified_side == "NONE":
            unified_side = "WAIT"
        scan_key = str(scan_row.get("source_snapshot_key") or "")
        if unified_key and scan_key and scan_key != unified_key:
            failures.append(
                f"scan 单元快照身份 {scan_key!r} != unified {unified_key!r}（投影换代未跟随）"
            )
        if scan_side and unified_side and scan_side != unified_side:
            failures.append(
                f"策略矩阵 {INSTRUMENT}×{TIMEFRAME} 方向 {scan_side!r} 与统一快照 "
                f"opportunity side {unified_side!r} 不一致"
            )
    elif not scan and not unified:
        failures.append("策略页未捕获到 scan/unified 任一响应（页面数据链路未走通）")

    # ---- 断言 5：结构模块同词汇表 ----
    modules = summary.get("module_scores") or {}
    structure_module = modules.get("structure") or {}
    structure_overall = structure.get("overall") or structure.get("summary") or {}
    structure_state = str(
        structure_overall.get("direction_label")
        or structure_overall.get("bias")
        or structure_overall.get("state")
        or ""
    )
    module_state = str(structure_module.get("state") or "")
    if structure_state and module_state and module_state not in {"待确认", "数据不足"}:
        structure_dir = _direction(structure_state)
        module_dir = _direction(module_state)
        if structure_dir != "WAIT" and module_dir != "WAIT" and structure_dir != module_dir:
            failures.append(
                f"结构方向跨页不一致：结构页综合判断={structure_state!r}，"
                f"监控 structure 模块={module_state!r}（应消费同一 structure_bundle）"
            )

    if failures:
        print("CROSS-PAGE CONSISTENCY: FAIL")
        for item in failures:
            print(f"  !! {item}")
        return 1
    print("CROSS-PAGE CONSISTENCY: PASS")
    print(
        f"  instrument={INSTRUMENT} timeframe={TIMEFRAME} "
        f"check_status={status} canonical={summary.get('bias')!r} "
        f"snapshot={str(unified_key)[:40]}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
