"""卡顿诊断 probe（2026-11-28）：用 Playwright 量化页面主线程卡顿。

既有 stress_test.py 只验证"快速点击不报错"，不度量主线程阻塞。本脚本在隔离实例上
（WORKER_PROFILE=none + 精简库）补齐卡顿证据链：

- 冷启动：每页 goto → 真实内容出现，收集期间 longtask / LoAF（含脚本级归因）；
- SPA 切换：同会话点击侧栏 data-page-link，页内 rAF 轮询"点击 → 真实内容"延迟；
- 快速交互：structure 下拉、analysis 标的按钮、btc-derivatives 窗口下拉各 10 次，
  爆发窗口内的阻塞任务单独归因；
- crosshair 扫掠：structure / trading-workspace 图表区域鼠标扫过，检测逐帧 handler 成本。

判定口径：longtask > 200ms 为可感知卡顿，> 500ms 为严重；TBT = Σ max(0, dur − 50)。
输入延迟（capture click: performance.now() − event.timeStamp）> 50ms 说明点击被长任务排队。

只读验证实例；不写库、不抓源。输出 JSON 到 runtime_dev/lag-check-20261128/lag-report.json。
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

from playwright.sync_api import Page, sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

BASE_URL = "http://127.0.0.1:8002"

ROUTES: dict[str, str] = {
    "market-analysis": "/indicators-page",
    "market-structure": "/structure-page",
    "knowledge-base": "/knowledge-page",
    "btc-derivatives": "/btc-derivatives-page",
    "trading-workspace": "/crypto",
    "trading-workspace-traditional": "/traditional",
    "market-context": "/context",
}

MARKERS: dict[str, list[str]] = {
    "market-analysis": [".analysis-hero-grid", ".analysis-chart-grid"],
    "market-structure": [".structure-page"],
    "knowledge-base": [".knowledge-hero", ".knowledge-sections"],
    "btc-derivatives": [".btc-derivatives-page", ".btc-chart-overview"],
    "trading-workspace": [".tws-root", "[data-region='chart']"],
    "trading-workspace-traditional": [".tws-root", "[data-region='chart']"],
    "market-context": [".mc-root", ".mc-group"],
}

_BURST_OPTION_ITEMS = "[role='listbox'] [role='option']"

# 与 stress_test.py 同源的快速交互目标。
BURST_ACTIONS: dict[str, list[dict[str, str]]] = {
    "market-structure": [
        {"kind": "dropdown", "id": "structure-instrument", "items": _BURST_OPTION_ITEMS},
        {"kind": "dropdown", "id": "structure-timeframe", "items": _BURST_OPTION_ITEMS},
    ],
    "market-analysis": [
        {
            "kind": "buttons",
            "id": "button.symbol-btn, button[class*='instrument'], button[class*='pair']",
        }
    ],
    "btc-derivatives": [{"kind": "dropdown", "id": "btc-window", "items": _BURST_OPTION_ITEMS}],
}

CHART_REGIONS: dict[str, str] = {
    "market-structure": ".structure-chart-svg",
    "trading-workspace": "[data-region='chart']",
}

INIT_SCRIPT = """
window.__lagLoaf = [];
window.__lagLongTask = [];
window.__lagInputDelays = [];
try {
  new PerformanceObserver((l) => {
    for (const e of l.getEntries()) {
      window.__lagLoaf.push({
        start: Math.round(e.startTime), dur: Math.round(e.duration),
        scripts: (e.scripts || []).slice(0, 8).map((s) => ({
          url: s.sourceURL, fn: s.sourceFunctionName,
          dur: Math.round(s.duration), invoker: s.invoker,
        })),
      });
    }
  }).observe({ type: "long-animation-frame", buffered: true });
} catch (_) {}
try {
  new PerformanceObserver((l) => {
    for (const e of l.getEntries()) {
      window.__lagLongTask.push({ start: Math.round(e.startTime), dur: Math.round(e.duration) });
    }
  }).observe({ type: "longtask", buffered: true });
} catch (_) {}
document.addEventListener("click", (e) => {
  window.__lagInputDelays.push(Math.round(performance.now() - e.timeStamp));
}, true);
"""

CLICK_AND_WAIT = """
async ([pid, markers, timeoutMs]) => {
  const t0 = performance.now();
  const link = document.querySelector(`[data-page-link="${pid}"]`);
  if (!link) return { error: "link-not-found" };
  link.click();
  const deadline = t0 + timeoutMs;
  while (performance.now() < deadline) {
    for (const s of markers) {
      if (document.querySelector(s)) return { ms: Math.round(performance.now() - t0) };
    }
    await new Promise((r) => requestAnimationFrame(r));
  }
  return { error: "timeout" };
}
"""


def _drain_lag(page: Page) -> dict[str, Any]:
    # init script 在首次导航后才注入；导航前调用时缓冲区尚未定义，需防御式读取。
    loaf = page.evaluate("window.__lagLoaf ? window.__lagLoaf.splice(0) : []")
    long_task = page.evaluate("window.__lagLongTask ? window.__lagLongTask.splice(0) : []")
    input_delays = page.evaluate("window.__lagInputDelays ? window.__lagInputDelays.splice(0) : []")
    return {"loaf": loaf, "long_task": long_task, "input_delays": input_delays}


def _lag_stats(drain: dict[str, Any]) -> dict[str, Any]:
    durs = [e["dur"] for e in drain["loaf"]] or [e["dur"] for e in drain["long_task"]]
    worst_scripts: dict[str, int] = {}
    for entry in drain["loaf"]:
        for script in entry.get("scripts", []):
            if script["dur"] < 20:
                continue
            label = script.get("fn") or script.get("url") or "unknown"
            short = label.split("/")[-1][:80]
            worst_scripts[short] = max(worst_scripts.get(short, 0), script["dur"])
    return {
        "blocking_count": len(durs),
        "max_task_ms": max(durs, default=0),
        "tbt_ms": sum(max(0, d - 50) for d in durs),
        "max_input_delay_ms": max(drain["input_delays"], default=0),
        "top_scripts": sorted(worst_scripts.items(), key=lambda kv: -kv[1])[:5],
    }


def _wait_content(page: Page, page_id: str, timeout_ms: int) -> bool:
    deadline = time.monotonic() + timeout_ms / 1000
    selectors = MARKERS[page_id]
    while time.monotonic() < deadline:
        for sel in selectors:
            if page.query_selector(sel) is not None:
                return True
        page.wait_for_timeout(100)
    return False


def _cold_start(page: Page, page_id: str) -> dict[str, Any]:
    _drain_lag(page)  # 清空缓冲
    started = time.monotonic()
    page.goto(f"{BASE_URL}{ROUTES[page_id]}", wait_until="domcontentloaded")
    visible = _wait_content(page, page_id, timeout_ms=12_000)
    content_ms = None if not visible else int((time.monotonic() - started) * 1000)
    page.wait_for_timeout(2_500)  # 等 API settle，观察 settle 期阻塞
    drain = _drain_lag(page)
    return {
        "content_ms": content_ms,
        **_lag_stats(drain),
        "loaf": drain["loaf"],
        "input_delays": drain["input_delays"],
    }


def _spa_switch(page: Page, page_ids: list[str]) -> list[dict[str, Any]]:
    results = []
    for pid in page_ids:
        _drain_lag(page)
        outcome = page.evaluate(CLICK_AND_WAIT, [pid, MARKERS[pid], 10_000])
        page.wait_for_timeout(800)
        drain = _drain_lag(page)
        stats = _lag_stats(drain)
        results.append(
            {
                "page": pid,
                "click_to_content_ms": outcome.get("ms"),
                "error": outcome.get("error"),
                **{
                    k: stats[k]
                    for k in (
                        "blocking_count",
                        "max_task_ms",
                        "tbt_ms",
                        "max_input_delay_ms",
                        "top_scripts",
                    )
                },
            }
        )
    return results


def _burst_dropdown(page: Page, action: dict[str, str], count: int) -> dict[str, Any]:
    latencies = []
    skipped = 0
    notes: list[str] = []
    for i in range(count):
        started = time.monotonic()
        try:
            page.click(f"[data-dropdown-id='{action['id']}']", timeout=3_000)
        except PlaywrightTimeoutError:
            skipped += 1
            notes.append(f"op{i}: trigger-timeout")
            continue
        options = page.query_selector_all(action["items"])
        if not options:
            skipped += 1
            notes.append(f"op{i}: no-options")
            page.keyboard.press("Escape")
            continue
        try:
            options[i % len(options)].click(timeout=3_000)
        except PlaywrightTimeoutError:
            skipped += 1
            notes.append(f"op{i}: option-timeout")
            page.keyboard.press("Escape")
            continue
        latencies.append(int((time.monotonic() - started) * 1000))
    return {"per_op_ms": latencies, "skipped": skipped, "notes": notes}


def _burst_buttons(page: Page, action: dict[str, str], count: int) -> dict[str, Any]:
    latencies = []
    skipped = 0
    locator = page.locator(action["id"])
    total = locator.count()
    visible = [i for i in range(total) if locator.nth(i).is_visible()]
    for i in range(count):
        if not visible:
            skipped = count
            break
        try:
            started = time.monotonic()
            locator.nth(visible[i % len(visible)]).click(timeout=3_000)
            latencies.append(int((time.monotonic() - started) * 1000))
        except PlaywrightTimeoutError:
            skipped += 1
    return {"per_op_ms": latencies, "skipped": skipped}


def _burst(page: Page, page_id: str, count: int) -> dict[str, Any]:
    _drain_lag(page)
    ops = []
    for action in BURST_ACTIONS[page_id]:
        if action["kind"] == "dropdown":
            ops.append({**_burst_dropdown(page, action, count), "target": action["id"]})
        else:
            ops.append({**_burst_buttons(page, action, count), "target": action["id"]})
    drain = _drain_lag(page)
    all_op_ms = [ms for op in ops for ms in op["per_op_ms"]]
    summarized = []
    for op in ops:
        per_op = op.pop("per_op_ms")
        summarized.append({**op, "max_op_ms": max(per_op, default=0)})
    return {
        "ops": summarized,
        "all_op_ms": all_op_ms,
        **_lag_stats(drain),
        "loaf": drain["loaf"],
    }


def _crosshair_sweep(page: Page, page_id: str) -> dict[str, Any]:
    region = page.query_selector(CHART_REGIONS[page_id])
    if region is None:
        return {"error": "region-not-found"}
    box = region.bounding_box()
    if box is None:
        return {"error": "no-bounding-box"}
    _drain_lag(page)
    started = time.monotonic()
    steps = 40
    for i in range(steps + 1):
        x = box["x"] + (box["width"] - 10) * i / steps + 5
        y = box["y"] + box["height"] / 2
        page.mouse.move(x, y)
    elapsed_ms = int((time.monotonic() - started) * 1000)
    drain = _drain_lag(page)
    return {"elapsed_ms": elapsed_ms, "steps": steps, **_lag_stats(drain), "loaf": drain["loaf"]}


SPA_ORDER = (
    "market-structure",
    "market-analysis",
    "market-context",
    "btc-derivatives",
    "knowledge-base",
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--report", type=Path, default=Path("runtime_dev/lag-check-20261128/lag-report.json")
    )
    parser.add_argument("--burst-count", type=int, default=10)
    args = parser.parse_args()

    report: dict[str, Any] = {
        "base_url": BASE_URL,
        "cold": {},
        "spa": [],
        "bursts": {},
        "crosshair": {},
    }
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 2560, "height": 1440})

        # 1. 冷启动逐页（每页独立 context，复现真实冷缓存）
        for page_id in ROUTES:
            cold_ctx = browser.new_context(viewport={"width": 2560, "height": 1440})
            cold_page = cold_ctx.new_page()
            cold_page.add_init_script(INIT_SCRIPT)
            report["cold"][page_id] = _cold_start(cold_page, page_id)
            cold_page.close()
            cold_ctx.close()
            stats = report["cold"][page_id]
            print(
                f"[cold] {page_id:32s} content={stats['content_ms']}ms "
                f"max_task={stats['max_task_ms']}ms tbt={stats['tbt_ms']}ms "
                f"blocking={stats['blocking_count']}"
            )

        # 2. SPA 切换（同会话）
        page = context.new_page()
        page.add_init_script(INIT_SCRIPT)
        page.goto(f"{BASE_URL}{ROUTES['market-analysis']}", wait_until="domcontentloaded")
        page.wait_for_timeout(4_000)
        report["spa"] = _spa_switch(page, SPA_ORDER)
        for row in report["spa"]:
            print(
                f"[spa ] → {row['page']:32s} click→content={row['click_to_content_ms']}ms "
                f"max_task={row['max_task_ms']}ms tbt={row['tbt_ms']}ms"
            )

        # 3. 快速交互爆发（逐页导航后执行）
        for page_id in BURST_ACTIONS:
            page.goto(f"{BASE_URL}{ROUTES[page_id]}", wait_until="domcontentloaded")
            page.wait_for_timeout(3_500)
            report["bursts"][page_id] = _burst(page, page_id, args.burst_count)
            stats = report["bursts"][page_id]
            max_op = max((op["max_op_ms"] for op in stats["ops"]), default=0)
            print(
                f"[burst] {page_id:32s} max_op={max_op}ms "
                f"max_task={stats['max_task_ms']}ms tbt={stats['tbt_ms']}ms "
                f"input_delay_max={stats['max_input_delay_ms']}ms"
            )

        # 4. crosshair 扫掠（图表页）
        for page_id in CHART_REGIONS:
            page.goto(f"{BASE_URL}{ROUTES[page_id]}", wait_until="domcontentloaded")
            page.wait_for_timeout(3_500)
            report["crosshair"][page_id] = _crosshair_sweep(page, page_id)
            stats = report["crosshair"][page_id]
            if "error" in stats:
                print(f"[sweep] {page_id:32s} {stats['error']}")
            else:
                print(
                    f"[sweep] {page_id:32s} {stats['steps']} 步 {stats['elapsed_ms']}ms "
                    f"max_task={stats['max_task_ms']}ms tbt={stats['tbt_ms']}ms"
                )

        browser.close()

    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nreport → {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
