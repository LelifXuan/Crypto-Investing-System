"""聚焦探针（2026-11-28）：market-analysis 冷启动 1689ms 长任务的精确归因。

在全新 context 加载 /indicators-page，收集：
- 完整 LoAF 条目（scripts 不截断，含 invokerType/sourceFunctionName/sourceCharPosition）；
- performance resource entries（transferSize/duration），并与长帧窗口 [start, start+dur]
  关联，找出落在窗口内的响应体。

只读验证实例。输出到 stdout。
"""

from __future__ import annotations

import json
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE_URL = "http://127.0.0.1:8002"
OUT = Path("runtime_dev/lag-check-20261128/focus-report.json")

INIT_SCRIPT = """
window.__lagLoaf = [];
try {
  new PerformanceObserver((l) => {
    for (const e of l.getEntries()) {
      window.__lagLoaf.push({
        start: Math.round(e.startTime), dur: Math.round(e.duration),
        blockDur: Math.round(e.blockingDuration),
        scripts: (e.scripts || []).map((s) => ({
          url: s.sourceURL, fn: s.sourceFunctionName, dur: Math.round(s.duration),
          invokerType: s.invokerType, invoker: s.invoker,
          char: s.sourceCharPosition, styleDur: Math.round(s.styleAndLayoutStart || 0),
        })),
      });
    }
  }).observe({ type: "long-animation-frame", buffered: true });
} catch (_) {}
"""


def main() -> int:
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 2560, "height": 1440})
        page = context.new_page()
        page.add_init_script(INIT_SCRIPT)
        page.goto(f"{BASE_URL}/indicators-page", wait_until="domcontentloaded")
        page.wait_for_selector(".analysis-hero-grid, .analysis-chart-grid", timeout=12_000)
        page.wait_for_timeout(3_000)

        loaf = page.evaluate("window.__lagLoaf.splice(0)")
        resources = page.evaluate(
            "performance.getEntriesByType('resource').map(r => ({"
            "name: r.name, start: Math.round(r.startTime), dur: Math.round(r.duration),"
            "end: Math.round(r.responseEnd), size: r.transferSize, decoded: r.decodedBodySize}))"
        )

        browser.close()

    big = [e for e in loaf if e["dur"] > 100]
    print(f"LoAF entries: {len(loaf)}, >100ms: {len(big)}")
    for entry in big:
        window_end = entry["start"] + entry["dur"]
        print(f"\n=== LoAF start={entry['start']} dur={entry['dur']} block={entry['blockDur']}")
        for script in entry["scripts"]:
            print(
                f"  script dur={script['dur']} invokerType={script['invokerType']} "
                f"invoker={script['invoker']!r} url={script['url'].split('/')[-1]}"
            )
        inside = [r for r in resources if r["end"] >= entry["start"] and r["start"] < window_end]
        inside.sort(key=lambda r: -r["decoded"])
        print(f"  resources overlapping window: {len(inside)}")
        for r in inside[:8]:
            short = r["name"][-80:]
            print(f"    decoded={r['decoded']:>9,}B dur={r['dur']:>5}ms end={r['end']} {short}")

    payload = json.dumps({"loaf": loaf, "resources": resources}, ensure_ascii=False, indent=2)
    OUT.write_text(payload, encoding="utf-8")
    print(f"\nreport → {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
