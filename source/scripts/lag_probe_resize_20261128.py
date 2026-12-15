"""resize 循环检测探针（2026-11-28）：Chart.js retinaScale 连续执行的触发源。

CDP 剖析显示 market-analysis 首帧内 ke(retinaScale) 连续执行 ~1.3s。本探针在页面脚本
之前拦截 canvas.height 赋值与 Chart.prototype.resize，统计：
- 每秒 resize / canvas.height 赋值次数（区分一次性初始化 vs 持续循环）；
- canvas.height 赋值时的新旧值（值不变 = guard 失效）；
- 前几次 resize 的触发栈（ResizeObserver / 布局循环定位）。

只读验证实例。输出到 stdout。
"""

from __future__ import annotations

import argparse

from playwright.sync_api import sync_playwright

BASE_URL = "http://127.0.0.1:8002"

INIT_SCRIPT = """
window.__resizeProbe = { heightSets: 0, heightUnchanged: 0, stacks: [] };
(() => {
  const desc = Object.getOwnPropertyDescriptor(HTMLCanvasElement.prototype, "height");
  Object.defineProperty(HTMLCanvasElement.prototype, "height", {
    set(v) {
      const p = window.__resizeProbe;
      p.heightSets += 1;
      if (desc.get.call(this) === v) p.heightUnchanged += 1;
      if (p.stacks.length < 6) {
        p.stacks.push({ v, old: desc.get.call(this), stack: String(new Error().stack || "") });
      }
      return desc.set.call(this, v);
    },
    get() { return desc.get.call(this); },
  });
})();
window.addEventListener("load", () => {
  if (window.Chart && window.Chart.prototype && window.Chart.prototype.resize) {
    const orig = window.Chart.prototype.resize;
    window.__resizeProbe.chartResize = 0;
    window.Chart.prototype.resize = function (...a) {
      window.__resizeProbe.chartResize += 1;
      return orig.apply(this, a);
    };
  }
});
"""


def watch(page, seconds: int) -> list[dict]:
    rows = []
    for _ in range(seconds):
        row = page.evaluate(
            "({sets: window.__resizeProbe.heightSets,"
            " unchanged: window.__resizeProbe.heightUnchanged,"
            " chartResize: window.__resizeProbe.chartResize || 0})"
        )
        rows.append(row)
        page.wait_for_timeout(1000)
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pages", default="market-analysis,trading-workspace,market-structure")
    args = parser.parse_args()

    routes = {
        "market-analysis": "/indicators-page",
        "market-structure": "/structure-page",
        "trading-workspace": "/crypto",
        "btc-derivatives": "/btc-derivatives-page",
    }
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        for page_id in args.pages.split(","):
            context = browser.new_context(viewport={"width": 2560, "height": 1440})
            page = context.new_page()
            page.add_init_script(INIT_SCRIPT)
            page.goto(f"{BASE_URL}{routes[page_id]}", wait_until="domcontentloaded")
            try:
                page.wait_for_load_state("load", timeout=15_000)
            except Exception:
                pass
            print(f"\n=== {page_id}（10 秒观测）")
            rows = watch(page, 10)
            base_sets = 0
            for i, row in enumerate(rows):
                delta = row["sets"] - base_sets
                base_sets = row["sets"]
                print(
                    f"  t+{i + 1}s sets={row['sets']:>5} (+{delta:>4})"
                    f" unchanged={row['unchanged']:>5} chartResize={row['chartResize']}"
                )
            probe = page.evaluate("window.__resizeProbe")
            for i, stack in enumerate(probe["stacks"][:4]):
                print(f"  stack#{i} old→new: {stack['old']}→{stack['v']}")
                print(f"    {stack['stack'][:300]}")
            context.close()
        browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
