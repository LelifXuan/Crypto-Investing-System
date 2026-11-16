"""perf_deep_probe.py — 冷启动 / SPA 切页 / 逐区域 的性能与体验归因探针。

目的：回答「卡顿和结果不能快速展示的原因在哪里」，而不只是给聚合分数。
四个阶段（--phase 可选，逗号分隔，默认 all）：

  cold   每页独立新 context 冷启动：导航/绘制时刻、长任务（含归因容器）、
         CLS 源、资源瀑布、API 瀑布（前后依赖链）、真内容出现耗时。
  spa    同一会话内逐个横栏切页：点击→真内容时刻、切换期长任务、
         切换期间新加载的 JS 模块（谁把主线程拖住了）。
  sweep  每页逐区域扫描：骨架/加载文案/空态占比、死空间（大面积低文本）、
         裁切与横向溢出、DOM 重量——定位"不好看、不好用"的具体位置。
  profile 对最重页面做 CDP CPU 采样，把主线程时间归因到脚本/函数。

产出 audit-artifacts/perf-probe/：
  cold_start.json / spa_switch.json / section_sweep.json / cpu_profiles/*.json / shots/*.png

用法：
  BASE_URL=http://127.0.0.1:8002 python tests/perf_deep_probe.py
  BASE_URL=http://127.0.0.1:8002 python tests/perf_deep_probe.py --phase cold --pages market-events
"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

REPO_ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = Path(
    os.getenv("PERF_PROBE_OUT", str(REPO_ROOT.parent / "audit-artifacts" / "perf-probe"))
)
SHOTS_DIR = OUT_DIR / "shots"
PROFILE_DIR = OUT_DIR / "cpu_profiles"

BASE_URL = os.getenv("BASE_URL", "http://127.0.0.1:8002").rstrip("/")

PAGE_ROUTES = {
    "market-analysis": "/indicators-page",
    "monitoring-overview": "/monitoring-page",
    "market-structure": "/structure-page",
    "market-events": "/market-events-page",
    "macro-calendar": "/macro-calendar-page",
    "knowledge-base": "/knowledge-page",
    "ashare-etf": "/ashare-etf-page",
    "btc-derivatives": "/btc-derivatives-page",
    "ai-strategy": "/strategy-page",
    "gold-allocation": "/gold-allocation-page",
}

# 与 verify_pages.py 一致的真内容判定口径
REAL_CONTENT_SELECTORS = {
    "market-analysis": [".analysis-hero-grid", ".analysis-chart-grid"],
    "monitoring-overview": ["#monitoring-topbar", ".monitoring-summary-surface"],
    "market-structure": [".structure-page"],
    "market-events": [".events-feed-shell", ".events-feed-card", "#market-events-root"],
    "macro-calendar": ["#macro-statusbar", "#macro-summary-cards", ".macro-calendar-card"],
    "knowledge-base": [".knowledge-hero", ".knowledge-sections"],
    "ashare-etf": ["#etf-overview", "#etf-equity-curve"],
    "btc-derivatives": [".btc-derivatives-page", ".btc-chart-overview"],
    "ai-strategy": [".strategy-scan-page", "#strategy-scan-matrix"],
    "gold-allocation": [".gold-workbench-grid", ".gold-chart-grid", ".gold-governance-grid"],
}

INIT_SCRIPT = """
window.__probe = {
  longtasks: [], shifts: [], lcp: 0, lcpEl: null, contentFirstSeen: null, clickT: null,
};
try {
  new PerformanceObserver((list) => {
    for (const e of list.getEntries()) {
      window.__probe.longtasks.push({
        start: Math.round(e.startTime),
        dur: Math.round(e.duration),
        attr: (e.attribution || []).map((a) => a.containerType + ":" + (a.containerName || "")),
      });
    }
  }).observe({ type: "longtask", buffered: true });
} catch (_) {}
try {
  const describe = (node) => {
    if (!node || node.nodeType !== 1) return String(node && node.nodeName);
    const id = node.id ? "#" + node.id : "";
    const cls = (node.className && typeof node.className === "string")
      ? "." + node.className.trim().split(/\\s+/).slice(0, 2).join(".") : "";
    return node.nodeName.toLowerCase() + id + cls;
  };
  new PerformanceObserver((list) => {
    for (const e of list.getEntries()) {
      if (e.hadRecentInput) continue;
      window.__probe.shifts.push({
        start: Math.round(e.startTime),
        value: Math.round(e.value * 1000) / 1000,
        src: (e.sources || []).map((s) => describe(s.node)),
      });
    }
  }).observe({ type: "layout-shift", buffered: true });
} catch (_) {}
try {
  new PerformanceObserver((list) => {
    const items = list.getEntries();
    const last = items[items.length - 1];
    if (last) {
      window.__probe.lcp = Math.round(last.startTime);
      window.__probe.lcpEl = (last.element && last.element.nodeName
        ? last.element.nodeName.toLowerCase() + (last.element.id ? "#" + last.element.id : "")
        : null);
    }
  }).observe({ type: "largest-contentful-paint", buffered: true });
} catch (_) {}
"""


def _arm_content_probe(page, selectors: list[str]) -> None:
    """切页前安装 MutationObserver，记录真内容首次出现的时刻（performance.now）。"""
    page.evaluate(
        """(sels) => {
          window.__probe.contentFirstSeen = null;
          if (window.__probe._mo) window.__probe._mo.disconnect();
          const check = () => {
            if (window.__probe.contentFirstSeen == null
                && sels.some((s) => document.querySelector(s))) {
              window.__probe.contentFirstSeen = performance.now();
            }
          };
          window.__probe._mo = new MutationObserver(check);
          window.__probe._mo.observe(document.documentElement, {
            subtree: true, childList: true, attributes: true,
          });
          check();
        }""",
        selectors,
    )


def _gather_metrics(page) -> dict:
    return page.evaluate(
        """() => {
          const nav = performance.getEntriesByType('navigation')[0] || {};
          const paints = {};
          for (const p of performance.getEntriesByType('paint')) {
            paints[p.name] = Math.round(p.startTime);
          }
          const resources = performance.getEntriesByType('resource').map((r) => ({
            n: r.name.replace(location.origin, ''),
            t: r.initiatorType,
            start: Math.round(r.startTime),
            d: Math.round(r.duration),
            kb: Math.round((r.transferSize || r.encodedBodySize || 0) / 102.4) / 10,
          })).sort((a, b) => a.start - b.start);
          return {
            nav: {
              ttfb: Math.round(nav.responseStart || 0),
              dcl: Math.round(nav.domContentLoadedEventEnd || 0),
              load: Math.round(nav.loadEventEnd || 0),
            },
            paints,
            lcp: window.__probe.lcp,
            lcpEl: window.__probe.lcpEl,
            longtasks: window.__probe.longtasks,
            shifts: window.__probe.shifts,
            resources,
            domNodes: document.getElementsByTagName('*').length,
            contentFirstSeen: window.__probe.contentFirstSeen,
            clickT: window.__probe.clickT,
          };
        }"""
    )


def _api_chains(resources: list[dict]) -> dict:
    """从资源瀑布里提取 API 调用与「串行等待链」（B 在 A 结束后 120ms 内才发起）。"""
    api = [r for r in resources if r["n"].startswith("/api/")]
    for r in api:
        r["end"] = r["start"] + r["d"]
    chains = []
    for i, a in enumerate(api):
        follow = [b for j, b in enumerate(api) if j > i and 0 <= b["start"] - a["end"] <= 120]
        for b in follow:
            chains.append(f"{a['n']} → {b['n']} (wait {b['start'] - a['end']}ms)")
    return {"calls": api, "serial_chains": chains}


def _classify(resources: list[dict]) -> dict:
    js = [r for r in resources if r["t"] == "script" or r["n"].endswith(".js")]
    css = [r for r in resources if r["t"] == "link" or r["n"].endswith(".css")]
    return {
        "js_kb": round(sum(r["kb"] for r in js), 1),
        "js_files": sorted(
            [{k: r[k] for k in ("n", "kb", "start", "d")} for r in js], key=lambda r: -r["kb"]
        )[:12],
        "css_kb": round(sum(r["kb"] for r in css), 1),
        "total_requests": len(resources),
    }


# ---------------- cold ----------------


def run_cold(browser, page_ids: list[str], viewport: dict) -> dict:
    results = {}
    for pid in page_ids:
        ctx = browser.new_context(viewport=viewport)  # 全新 context = 无缓存冷启动
        page = ctx.new_page()
        page.add_init_script(INIT_SCRIPT)
        console_errors, pageerrors = [], []
        page.on(
            "console",
            lambda m, bucket=console_errors: bucket.append(m.text) if m.type == "error" else None,
        )
        page.on("pageerror", lambda e, bucket=pageerrors: bucket.append(str(e)))

        t0 = time.perf_counter()
        try:
            page.goto(
                f"{BASE_URL}{PAGE_ROUTES[pid]}", wait_until="domcontentloaded", timeout=30_000
            )
        except Exception as exc:  # noqa: BLE001
            results[pid] = {"error": f"goto failed: {exc}"}
            ctx.close()
            continue
        nav_ms = round((time.perf_counter() - t0) * 1000)

        sel = ", ".join(REAL_CONTENT_SELECTORS[pid])
        content_ms = None
        try:
            page.wait_for_selector(sel, state="visible", timeout=15_000)
            content_ms = round((time.perf_counter() - t0) * 1000)
        except Exception:
            content_ms = None

        page.wait_for_timeout(3500)  # 收尾 API / LCP / 晚到长任务
        data = _gather_metrics(page)
        data.update(
            {
                "goto_dcl_ms": nav_ms,
                "real_content_ms": content_ms,
                "console_errors": console_errors[:5],
                "pageerrors": pageerrors[:5],
                "chain": _api_chains(data["resources"]),
                "sizes": _classify(data["resources"]),
            }
        )
        SHOTS_DIR.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS_DIR / f"cold-{pid}.png"), full_page=True)
        results[pid] = data
        ctx.close()
    return results


# ---------------- spa ----------------


def run_spa(browser, page_ids: list[str], viewport: dict) -> dict:
    transitions = []
    ctx = browser.new_context(viewport=viewport)
    page = ctx.new_page()
    page.add_init_script(INIT_SCRIPT)
    first = page_ids[0]
    page.goto(f"{BASE_URL}{PAGE_ROUTES[first]}", wait_until="domcontentloaded")
    page.wait_for_selector(", ".join(REAL_CONTENT_SELECTORS[first]), timeout=15_000)
    page.wait_for_timeout(1500)

    for target in page_ids[1:] + [first]:
        sels = REAL_CONTENT_SELECTORS[target]
        _arm_content_probe(page, sels)
        res_before = page.evaluate("performance.getEntriesByType('resource').length")
        page.evaluate("window.__probe.clickT = performance.now()")
        t0 = time.perf_counter()
        try:
            page.click(f'a[data-page-link="{target}"]', timeout=5_000)
        except Exception as exc:  # noqa: BLE001
            transitions.append({"to": target, "error": f"click failed: {exc}"})
            continue
        content_ms = None
        try:
            page.wait_for_selector(", ".join(sels), state="visible", timeout=10_000)
            content_ms = round((time.perf_counter() - t0) * 1000)
        except Exception:
            content_ms = None
        page.wait_for_timeout(1200)
        data = _gather_metrics(page)
        click_t = data.get("clickT") or 0
        seen = data.get("contentFirstSeen")
        new_res = page.evaluate(
            """(before) => performance.getEntriesByType('resource').slice(before).map((r) => ({
                 n: r.name.replace(location.origin, ''),
                 d: Math.round(r.duration),
                 kb: Math.round((r.transferSize || r.encodedBodySize || 0) / 102.4) / 10,
               }))""",
            res_before,
        )
        transitions.append(
            {
                "to": target,
                "click_to_content_ms": content_ms,
                "mut_content_ms": round(seen - click_t) if seen and click_t else None,
                "longtasks_in_3s": [
                    t for t in data["longtasks"] if click_t <= t["start"] <= click_t + 3000
                ],
                "new_js_modules": [
                    {"n": r["n"].split("/")[-1].split("?")[0], "kb": r["kb"], "d": r["d"]}
                    for r in new_res
                    if r["n"].endswith(".js") or ".js?" in r["n"]
                ],
                "new_api": [r["n"].split("?")[0] for r in new_res if "/api/" in r["n"]],
            }
        )
    ctx.close()
    return {"transitions": transitions}


# ---------------- sweep ----------------

SWEEP_JS = """(sels) => {
  const root = document.querySelector('#page-root') || document.body;
  const textOf = (el) => (el.innerText || '').replace(/\\s+/g, ' ').trim();
  const blocks = [];
  const nodes = Array.from(root.children);
  const push = (el, depth) => {
    const r = el.getBoundingClientRect();
    const text = textOf(el);
    const all = el.querySelectorAll('*');
    let loading = 0, empty = 0, tiny = 0;
    for (const n of all) {
      const cls = (n.className && typeof n.className === 'string') ? n.className : '';
      if (/skeleton|shimmer|is-loading|loading|spinner/.test(cls)) loading += 1;
      const t = (n.children.length === 0) ? (n.textContent || '') : '';
      if (/暂无|尚未|待评估|等待|准备中|更新中|暂不|未生成/.test(t)) empty += 1;
      const fs = parseFloat(getComputedStyle(n).fontSize);
      if (fs && fs < 11 && t.trim()) tiny += 1;
    }
    blocks.push({
      cls: (el.className || '').toString().slice(0, 80),
      id: el.id || '',
      depth,
      top: Math.round(r.top + window.scrollY),
      h: Math.round(r.height),
      w: Math.round(r.width),
      area: Math.round(r.width * r.height),
      textLen: text.length,
      domNodes: all.length,
      loadingEls: loading,
      placeholderEls: empty,
      tinyFontEls: tiny,
      overflowX: el.scrollWidth > el.clientWidth + 4,
      clipped: Array.from(el.querySelectorAll('*')).some(
        (n) => n.scrollWidth > n.clientWidth + 4
          && ['hidden', 'clip'].includes(getComputedStyle(n).overflowX)),
      canvas: el.querySelectorAll('canvas').length,
      buttons: el.querySelectorAll('button, a[href], [role=button]').length,
    });
    if (depth < 1) Array.from(el.children).forEach((c) => push(c, depth + 1));
  };
  nodes.forEach((n) => push(n, 0));
  return {
    pageH: document.body.scrollHeight,
    pageW: document.documentElement.scrollWidth,
    winW: window.innerWidth,
    domNodes: document.getElementsByTagName('*').length,
    blocks: blocks.filter((b) => b.area > 8000),
  };
}"""


def run_sweep(browser, page_ids: list[str], viewport: dict) -> dict:
    results = {}
    for pid in page_ids:
        ctx = browser.new_context(viewport=viewport)
        page = ctx.new_page()
        page.add_init_script(INIT_SCRIPT)
        try:
            page.goto(
                f"{BASE_URL}{PAGE_ROUTES[pid]}", wait_until="domcontentloaded", timeout=30_000
            )
            page.wait_for_selector(", ".join(REAL_CONTENT_SELECTORS[pid]), timeout=15_000)
        except Exception as exc:  # noqa: BLE001
            results[pid] = {"error": str(exc)}
            ctx.close()
            continue
        page.wait_for_timeout(3000)
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        page.wait_for_timeout(1200)
        page.evaluate("window.scrollTo(0, 0)")
        page.wait_for_timeout(600)
        results[pid] = page.evaluate(SWEEP_JS, REAL_CONTENT_SELECTORS[pid])
        ctx.close()
    return results


# ---------------- cpu profile ----------------


def run_profile(browser, page_ids: list[str], viewport: dict) -> dict:
    out = {}
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    for pid in page_ids:
        ctx = browser.new_context(viewport=viewport)
        page = ctx.new_page()
        client = ctx.new_cdp_session(page)
        client.send("Profiler.enable")
        client.send("Profiler.setSamplingInterval", {"interval": 1000})
        client.send("Profiler.start")
        try:
            page.goto(
                f"{BASE_URL}{PAGE_ROUTES[pid]}", wait_until="domcontentloaded", timeout=30_000
            )
            page.wait_for_selector(", ".join(REAL_CONTENT_SELECTORS[pid]), timeout=15_000)
            page.wait_for_timeout(2500)
        except Exception as exc:  # noqa: BLE001
            out[pid] = {"error": str(exc)}
            ctx.close()
            continue
        profile = client.send("Profiler.stop")["profile"]
        nodes = {n["id"]: n["callFrame"] for n in profile["nodes"]}
        self_us: dict[str, float] = {}
        fn_us: dict[tuple, float] = {}
        for sample, delta in zip(
            profile.get("samples", []), profile.get("timeDeltas", []), strict=False
        ):
            frame = nodes.get(sample)
            if not frame:
                continue
            url = (frame["url"] or "").split("/")[-1] or "(inline)"
            key = f"{url}:{frame['lineNumber'] + 1}"
            self_us[key] = self_us.get(key, 0.0) + delta
            fkey = (frame["functionName"] or "(anonymous)", key)
            fn_us[fkey] = fn_us.get(fkey, 0.0) + delta
        top_scripts = sorted(self_us.items(), key=lambda kv: -kv[1])[:15]
        top_fns = sorted(fn_us.items(), key=lambda kv: -kv[1])[:15]
        out[pid] = {
            "total_ms": round(sum(self_us.values()) / 1000),
            "top_scripts": [{"loc": k, "self_ms": round(v / 1000)} for k, v in top_scripts],
            "top_functions": [
                {"fn": k[0], "loc": k[1], "self_ms": round(v / 1000)}
                for (k, v) in ((kv[0], kv[1]) for kv in top_fns)
            ],
        }
        (PROFILE_DIR / f"{pid}.json").write_text(
            json.dumps(out[pid], ensure_ascii=False, indent=2), encoding="utf-8"
        )
        ctx.close()
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", default="all", help="cold,spa,sweep,profile 或 all")
    ap.add_argument("--pages", default=",".join(PAGE_ROUTES))
    ap.add_argument("--viewport", default="2560x1600")
    ap.add_argument(
        "--profile-pages",
        default="",
        help="profile 阶段的页面（默认取 cold 里长任务最多的前 3 页）",
    )
    args = ap.parse_args()

    width, height = (int(x) for x in args.viewport.lower().split("x"))
    viewport = {"width": width, "height": height}
    page_ids = [p.strip() for p in args.pages.split(",") if p.strip() in PAGE_ROUTES]
    phases = [p.strip() for p in args.phase.split(",")]

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    summary: dict = {"base_url": BASE_URL, "viewport": f"{width}x{height}"}

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        if "all" in phases or "cold" in phases:
            print("[probe] cold start ...")
            cold = run_cold(browser, page_ids, viewport)
            (OUT_DIR / "cold_start.json").write_text(
                json.dumps(cold, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            summary["cold"] = {
                pid: {
                    "real_content_ms": d.get("real_content_ms"),
                    "lcp": d.get("lcp"),
                    "dcl": d.get("nav", {}).get("dcl"),
                    "longtask_total_ms": sum(t["dur"] for t in d.get("longtasks", [])),
                    "longtask_max_ms": max([t["dur"] for t in d.get("longtasks", [])] or [0]),
                    "cls": round(sum(s["value"] for s in d.get("shifts", [])), 3),
                    "dom": d.get("domNodes"),
                    "api_calls": len(d.get("chain", {}).get("calls", [])),
                }
                for pid, d in cold.items()
            }
        if "all" in phases or "spa" in phases:
            print("[probe] spa switch ...")
            spa = run_spa(browser, page_ids, viewport)
            (OUT_DIR / "spa_switch.json").write_text(
                json.dumps(spa, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            summary["spa"] = [
                {
                    "to": t.get("to"),
                    "ms": t.get("click_to_content_ms"),
                    "mut_ms": t.get("mut_content_ms"),
                    "longtasks": sum(x["dur"] for x in t.get("longtasks_in_3s", [])),
                    "js_kb": round(sum(m["kb"] for m in t.get("new_js_modules", [])), 1),
                }
                for t in spa["transitions"]
            ]
        if "all" in phases or "sweep" in phases:
            print("[probe] section sweep ...")
            sweep = run_sweep(browser, page_ids, viewport)
            (OUT_DIR / "section_sweep.json").write_text(
                json.dumps(sweep, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        if "all" in phases or "profile" in phases:
            target = [p.strip() for p in args.profile_pages.split(",") if p.strip() in PAGE_ROUTES]
            if not target:
                cold_file = OUT_DIR / "cold_start.json"
                if cold_file.exists():
                    cold = json.loads(cold_file.read_text(encoding="utf-8"))
                    ranked = sorted(
                        (pid for pid in cold if "error" not in cold[pid]),
                        key=lambda pid: -sum(t["dur"] for t in cold[pid].get("longtasks", [])),
                    )
                    target = ranked[:3]
                else:
                    target = page_ids[:3]
            print(f"[probe] cpu profile: {target}")
            summary["profile"] = run_profile(browser, target, viewport)
        browser.close()

    (OUT_DIR / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
