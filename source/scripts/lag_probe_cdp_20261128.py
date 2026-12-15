"""CDP CPU 剖析探针（2026-11-28）：market-analysis 冷启动 1313ms 的函数级归因。

Playwright CDP session 启动 V8 采样剖析器（1ms 采样间隔），冷加载 /indicators-page，
按 self-time 排序输出热点函数（URL:lineColumn + 函数名），找出吃掉 1.3 秒的具体代码。

只读验证实例。输出到 stdout。
"""

from __future__ import annotations

import argparse
from collections import Counter

from playwright.sync_api import sync_playwright

BASE_URL = "http://127.0.0.1:8002"

# 对照实验：给 Chart.prototype.resize 加 200ms 合并（模拟 Chart.js options.resizeDelay）。
COALESCE_SCRIPT = """
(() => {
  const install = () => {
    if (!window.Chart || !window.Chart.prototype || !window.Chart.prototype.resize) return;
    const origResize = window.Chart.prototype.resize;
    const timers = new WeakMap();
    window.Chart.prototype.resize = function (...args) {
      if (timers.has(this)) return;
      timers.set(this, setTimeout(() => {
        timers.delete(this);
        origResize.apply(this, args);
      }, 200));
    };
    window.__coalesceInstalled = true;
  };
  document.addEventListener("DOMContentLoaded", install);
  window.addEventListener("load", install);
})();
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--coalesce", action="store_true", help="注入 200ms resize 合并对照实验")
    args = parser.parse_args()
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 2560, "height": 1440})
        page = context.new_page()
        if args.coalesce:
            page.add_init_script(COALESCE_SCRIPT)
        cdp = context.new_cdp_session(page)
        cdp.send("Profiler.enable")
        cdp.send("Profiler.setSamplingInterval", {"interval": 1000})  # 1ms
        cdp.send("Profiler.start")

        page.goto(f"{BASE_URL}/indicators-page", wait_until="domcontentloaded")
        page.wait_for_selector(".analysis-hero-grid, .analysis-chart-grid", timeout=12_000)
        page.wait_for_timeout(3_000)

        census = page.evaluate(
            """() => {
              const canvases = [...document.querySelectorAll('canvas')].map((c) => {
                const r = c.getBoundingClientRect();
                return { w: r.width, h: r.height, bw: c.width, bh: c.height };
              });
              return { canvasCount: canvases.length, canvases };
            }"""
        )
        print(f"canvas census: {census['canvasCount']} 个")
        for c in census["canvases"]:
            mp = c["bw"] * c["bh"] / 1e6
            print(f"  css={c['w']:.0f}x{c['h']:.0f} backing={c['bw']}x{c['bh']} ({mp:.2f}MP)")

        profile = cdp.send("Profiler.stop")["profile"]
        browser.close()

    nodes = {n["id"]: n for n in profile["nodes"]}
    parent_of = {}
    for n in profile["nodes"]:
        for child_id in n.get("children", []):
            parent_of[child_id] = n["id"]
    samples = Counter(profile["samples"])
    total = sum(samples.values())
    print(f"samples: {total} (≈{total}ms @1ms 采样)")

    # 热点函数的时间分布（100ms 分桶）——区分"单次重活"与"反复触发"
    time_deltas = profile.get("timeDeltas", [])
    ke_node_ids = {
        node_id
        for node_id, node in nodes.items()
        if node["callFrame"]["functionName"] == "ke" and "chart.umd" in node["callFrame"]["url"]
    }
    buckets: Counter = Counter()
    t_abs_us = 0
    for i, node_id in enumerate(profile["samples"]):
        if i < len(time_deltas):
            t_abs_us += time_deltas[i]
        if node_id in ke_node_ids:
            buckets[int(t_abs_us // 100_000)] += 1  # timeDeltas 为微秒 → 100ms 桶
    if buckets:
        print("ke(retinaScale) 采样时间分布（100ms 桶 → 样本数）:")
        for bucket in sorted(buckets):
            print(f"  t≈{bucket * 100:>5}ms  {'#' * min(buckets[bucket], 60)} {buckets[bucket]}")
        last = max(buckets) * 100 + 100
        print(f"  ke 活跃窗口: {min(buckets) * 100}ms → {last}ms")

    def call_path(node_id: int, depth: int = 6) -> str:
        chain = []
        current = node_id
        while current is not None and len(chain) < depth:
            cf = nodes[current]["callFrame"]
            name = cf["functionName"] or "(anon)"
            src = cf["url"].split("/")[-1][:20] if cf["url"] else "native"
            chain.append(f"{name}@{src}")
            current = parent_of.get(current)
        return " ← ".join(chain)

    self_time = Counter()
    for node_id, hits in samples.items():
        node = nodes[node_id]
        cf = node["callFrame"]
        self_time[(cf["url"], cf["functionName"], node["id"])] += hits

    print(f"{'self_ms':>8}  {'%':>5}  location  call-path")
    for (url, fn, node_id), hits in self_time.most_common(25):
        if hits * 100 / max(total, 1) < 0.5:
            break
        short_url = url.split("/")[-1][:28] if url else "(native)"
        fn_name = fn or "(anon)"
        pct = hits * 100 / max(total, 1)
        print(f"{hits:>8}  {pct:>4.1f}%  {short_url} fn={fn_name}")
        print(f"{'':>18} path: {call_path(node_id)}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
