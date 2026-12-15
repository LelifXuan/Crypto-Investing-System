"""U7 渐变背景对比度探针（2026-11-28）。

2026-11-25 探针（u7_contrast_probe_20261125.py）遇到 background-image 一律
转人工核对，留下 65 个渐变项。本探针把 linear/radial-gradient 的停靠色解析
出来，按“候选色集合”复合到底层不透明背景上，给出确定性判定：

- worst-case（停靠色复合后最差对比度）≥ 门限 → 确定性 PASS；
- best-case < 门限 → 确定性 FAIL（渐变任意位置都不达标）；
- 介于两者之间 → partial（文字可能落在达标或不达标区，转人工定位）；
- 链上存在 backdrop-filter → manual（模糊后底色不可计算）。

用法：自起后端实例运行时
  python scripts/u7_gradient_probe_20261128.py
证据：reports/u7/u7_gradient_20261128.json
"""

from __future__ import annotations

import json
from pathlib import Path

BASE = "http://127.0.0.1:8002"
PAGES = [
    ("market-analysis", "/indicators-page"),
    ("market-structure", "/structure-page"),
    ("knowledge-base", "/knowledge-page"),
    ("btc-derivatives", "/btc-derivatives-page"),
    ("trading-workspace", "/crypto"),
    ("trading-workspace-traditional", "/traditional"),
    ("market-context", "/context"),
]

_MAIN_SEL = "main p, main span, main a, main button, main td, main th, main li"

JS_MEASURE = r"""([sel, sampleLimit]) => {
  function lum(r, g, b) {
    const f = (c) => {
      c /= 255;
      return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
    };
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
  }
  function parse(c) {
    const m = c.match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    const p = m[1].split(',').map(s => parseFloat(s.trim()));
    return { r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1 };
  }
  // 顶层逗号拆分（括号深度归零处才是层分隔）。
  function splitLayers(image) {
    const layers = [];
    let depth = 0, cur = '';
    for (const ch of image) {
      if (ch === '(') depth++;
      if (ch === ')') depth--;
      if (ch === ',' && depth === 0) { layers.push(cur.trim()); cur = ''; }
      else cur += ch;
    }
    if (cur.trim()) layers.push(cur.trim());
    return layers;
  }
  // 渲染顺序：background-image 列表首层在最上。提取每层停靠色。
  function layerStops(layer) {
    const colors = layer.match(/rgba?\([^)]*\)|#[0-9a-fA-F]{3,8}\b/g) || [];
    const stops = [];
    for (const raw of colors) {
      if (raw.startsWith('#')) {
        const h = raw.slice(1);
        const to = (s) => parseInt(s, 16);
        const push = (r, g, b, a) => stops.push({ r, g, b, a });
        if (h.length === 3) push(to(h[0]+h[0]), to(h[1]+h[1]), to(h[2]+h[2]), 1);
        else if (h.length === 6) {
          push(to(h.slice(0,2)), to(h.slice(2,4)), to(h.slice(4,6)), 1);
        } else if (h.length === 8) {
          push(to(h.slice(0,2)), to(h.slice(2,4)), to(h.slice(4,6)), to(h.slice(6,8))/255);
        }
      } else {
        const p = parse(raw);
        if (p) stops.push(p);
      }
    }
    return stops;
  }
  function over(top, under) {
    const a = top.a;
    return {
      r: top.r * a + under.r * (1 - a),
      g: top.g * a + under.g * (1 - a),
      b: top.b * a + under.b * (1 - a),
    };
  }
  const CAND_LIMIT = 256;
  const out = [];
  const els = [...document.querySelectorAll(sel)]
    .filter(el => el.innerText && el.innerText.trim().length > 0)
    .slice(0, sampleLimit);
  for (const el of els) {
    const cs = getComputedStyle(el);
    const fg = parse(cs.color);
    if (!fg) continue;
    // 沿祖先链：先合成不透明实底 base；遇到 backdrop-filter 标记不可计算。
    let base = { r: 238, g: 241, b: 245 }; // 回退 --bg
    const gradientLayers = []; // 自底向上追加
    let backdropUnknown = false;
    let cur = el;
    while (cur && cur !== document.documentElement) {
      const acs = getComputedStyle(cur);
      if (acs.backdropFilter && acs.backdropFilter !== 'none') backdropUnknown = true;
      const bg = parse(acs.backgroundColor);
      const img = acs.backgroundImage;
      if (bg) base = over(bg, base);
      if (img && img !== 'none') {
        for (const layer of splitLayers(img)) {
          const stops = layerStops(layer);
          if (stops.length) gradientLayers.push(stops);
        }
      }
      cur = cur.parentElement;
    }
    if (!gradientLayers.length && !backdropUnknown) continue; // 非渐变项：主探针已覆盖
    // 候选集合：base 出发，从最底（后列出）到最顶（先列出）逐层复合停靠色。
    let candidates = [base];
    for (const stops of [...gradientLayers].reverse()) {
      const next = [];
      for (const cand of candidates) {
        for (const stop of stops) next.push(over(stop, cand));
      }
      candidates = next.slice(0, CAND_LIMIT);
    }
    const fs = parseFloat(cs.fontSize);
    const bold = parseInt(cs.fontWeight) >= 700;
    const isLarge = fs >= 24 || (fs >= 18.66 && bold);
    const threshold = isLarge ? 3 : 4.5;
    const lfg = lum(fg.r, fg.g, fg.b);
    let worst = Infinity, best = 0;
    for (const cand of candidates) {
      const lc = lum(cand.r, cand.g, cand.b);
      const ratio = (Math.max(lfg, lc) + 0.05) / (Math.min(lfg, lc) + 0.05);
      worst = Math.min(worst, ratio); best = Math.max(best, ratio);
    }
    let verdict;
    if (backdropUnknown) verdict = 'manual';
    else if (worst >= threshold) verdict = 'pass';
    else if (best < threshold) verdict = 'fail';
    else verdict = 'partial';
    out.push({
      tag: el.tagName,
      text: el.innerText.trim().slice(0, 40),
      color: cs.color,
      fontSize: cs.fontSize,
      large: isLarge,
      threshold,
      layers: gradientLayers.length,
      candidates: candidates.length,
      worst: Math.round(worst * 100) / 100,
      best: Math.round(best * 100) / 100,
      verdict,
    });
  }
  return out;
}"""


def main() -> int:
    from playwright.sync_api import sync_playwright

    out_dir = Path("reports/u7")
    out_dir.mkdir(parents=True, exist_ok=True)
    report: dict = {
        "viewport": "2560x1440",
        "method": "gradient-stop candidate composite; worst/best case deterministic",
        "pages": {},
    }
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(viewport={"width": 2560, "height": 1440})
        for page_id, route in PAGES:
            page = ctx.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda e, _e=errors: _e.append(str(e)))
            page.goto(f"{BASE}{route}", wait_until="domcontentloaded")
            page.wait_for_timeout(4000)
            items = page.evaluate(JS_MEASURE, [_MAIN_SEL, 120])
            counts = {"pass": 0, "fail": 0, "partial": 0, "manual": 0}
            for item in items:
                counts[item["verdict"]] += 1
            report["pages"][page_id] = {
                "gradient_text_items": len(items),
                "verdicts": counts,
                "worst_margin": min((i["worst"] for i in items), default=None),
                "fail_or_partial": [i for i in items if i["verdict"] in {"fail", "partial"}][:20],
                "manual_items": [i for i in items if i["verdict"] == "manual"][:20],
                "all_items": items,
                "pageerrors": errors,
            }
            page.close()
        browser.close()
    out = out_dir / "u7_gradient_20261128.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    summary = {
        k: {"items": v["gradient_text_items"], "verdicts": v["verdicts"]}
        for k, v in report["pages"].items()
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"evidence -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
