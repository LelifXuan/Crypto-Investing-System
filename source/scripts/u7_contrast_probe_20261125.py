"""U7 一次性对比度实测探针：computed-style + 强制交互态（2026-11-25）。

在 2560x1440 下打开现行 7 页，对文本采样 computed color/font-size，
沿祖先链合成不透明背景后按 WCAG 计算对比度；并对 hover/focus/disabled
强制设态复测。backdrop-filter/blur 下的合成按不透明近似，结论中如实标注。

用法：后端自起实例运行时
  python scripts/u7_contrast_probe_20261125.py
证据：reports/u7/u7_contrast_20261125.json (+ 同目录 state 截图)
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
_OPEN_SEL = ".dropdown-item, .dd-item, [role='option'], .disclosure-toggle"

JS_MEASURE = r"""([sel, sampleLimit]) => {
  const out = [];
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
  function effectiveBg(el) {
    let r = 238, g = 241, b = 245; // 回退：--bg
    let gradient = false;
    const chain = [];
    let cur = el;
    while (cur && cur !== document.documentElement) {
      const cs = getComputedStyle(cur);
      // gradient 经 background-image 绘制时 backgroundColor 常为透明，
      // 按不透明合成会误判为白字压浅底，须转人工核对而非直接判 fail。
      if (cs.backgroundImage && cs.backgroundImage !== 'none') gradient = true;
      const bg = parse(cs.backgroundColor);
      if (bg) chain.push(bg);
      cur = cur.parentElement;
    }
    // 由内向外合成：首个不透明层之上即最终背景，其外层被遮挡可停。
    for (const layer of chain) {
      const { r: fr, g: fg, b: fb, a } = layer;
      r = fr * a + r * (1 - a);
      g = fg * a + g * (1 - a);
      b = fb * a + b * (1 - a);
      if (a >= 1) break;
    }
    return { r, g, b, gradient };
  }
  const els = [...document.querySelectorAll(sel)]
    .filter(el => el.innerText && el.innerText.trim().length > 0)
    .slice(0, sampleLimit);
  for (const el of els) {
    const cs = getComputedStyle(el);
    const fg = parse(cs.color);
    if (!fg) continue;
    const bg = effectiveBg(el);
    const L1 = lum(fg.r, fg.g, fg.b), L2 = lum(bg.r, bg.g, bg.b);
    const ratio = (Math.max(L1, L2) + 0.05) / (Math.min(L1, L2) + 0.05);
    const fs = parseFloat(cs.fontSize);
    const bold = parseInt(cs.fontWeight) >= 700;
    const isLarge = fs >= 24 || (fs >= 18.66 && bold);
    out.push({
      tag: el.tagName,
      text: el.innerText.trim().slice(0, 40),
      color: cs.color,
      fontSize: cs.fontSize,
      ratio: Math.round(ratio * 100) / 100,
      pass: bg.gradient ? true : ratio >= (isLarge ? 3 : 4.5),
      needsManual: bg.gradient,
      large: isLarge,
    });
  }
  return out;
}"""

FORCED_STATES = [
    ("hover-nav", ".editorial-nav a", "hover"),
    ("hover-dropdown-item", ".dropdown-item", "hover"),
    ("focus-icon-button", ".icon-button", "focus"),
    (
        "disabled-disclosure",
        ".disclosure-toggle[disabled], .disclosure-toggle[aria-disabled='true']",
        "none",
    ),
]


def main() -> int:
    from playwright.sync_api import sync_playwright

    out_dir = Path("reports/u7")
    out_dir.mkdir(parents=True, exist_ok=True)
    report: dict = {
        "viewport": "2560x1440",
        "limitation": "opaque-composite approx; mobile scrim not measured",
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
            samples = page.evaluate(JS_MEASURE, [_MAIN_SEL, 60])
            forced: dict = {}
            # 下拉弹层默认闭合：主动展开首个 dropdown 后再采样 item，
            # 并给首个 disclosure-toggle 临时挂 aria-disabled 量其禁用态
            # （仅改属性测 CSS，测后恢复，不污染页面语义）。
            extra = []
            if page_id == "market-structure":
                try:
                    tog = page.locator(".dropdown").first
                    if tog.count() > 0:
                        tog.click(timeout=5000)
                        page.wait_for_timeout(600)
                        extra = page.evaluate(JS_MEASURE, [_OPEN_SEL, 20])
                except Exception as exc:  # noqa: BLE001 - 探针如实记录
                    forced["open-dropdown"] = {
                        "status": "error",
                        "error": str(exc)[:200],
                    }
                try:
                    dis = page.locator(".disclosure-toggle").first
                    if dis.count() > 0:
                        page.evaluate(
                            """() => { window.__u7dis = document.querySelector(
                              '.disclosure-toggle');
                              window.__u7dis.setAttribute('aria-disabled', 'true'); }"""
                        )
                        page.wait_for_timeout(400)
                        extra = extra + page.evaluate(JS_MEASURE, [_OPEN_SEL, 20])
                        page.evaluate(
                            """() => { window.__u7dis.removeAttribute('aria-disabled'); }"""
                        )
                except Exception as exc:  # noqa: BLE001 - 探针如实记录
                    forced["disable-disclosure"] = {
                        "status": "error",
                        "error": str(exc)[:200],
                    }
            samples = samples + extra
            fails = [s for s in samples if not s["pass"]]
            for name, selector, action in FORCED_STATES:
                try:
                    loc = page.locator(selector).first
                    if loc.count() == 0:
                        forced[name] = {"status": "no-such-element"}
                        continue
                    if action == "hover":
                        loc.hover(timeout=5000)
                    elif action == "focus":
                        loc.focus(timeout=5000)
                    page.wait_for_timeout(400)
                    probe = page.evaluate(
                        """(sel) => {
                          const el = document.querySelector(sel);
                          if (!el) return null;
                          const cs = getComputedStyle(el);
                          return { color: cs.color, bg: cs.backgroundColor,
                                   fontSize: cs.fontSize, outline: cs.outline };
                        }""",
                        selector,
                    )
                    tag = f"{page_id}-{name}"
                    page.screenshot(path=str(out_dir / f"{tag}.png"))
                    forced[name] = {"status": "measured", **(probe or {})}
                except Exception as exc:  # noqa: BLE001 - 探针如实记录
                    forced[name] = {"status": "error", "error": str(exc)[:200]}
            page.screenshot(path=str(out_dir / f"{page_id}-contrast.png"), full_page=True)
            report["pages"][page_id] = {
                "sampled": len(samples),
                "failed": len(fails),
                "manual_review_gradient": sum(1 for s in samples if s.get("needsManual")),
                "fail_samples": fails[:15],
                "forced_states": forced,
                "pageerrors": errors,
            }
            page.close()
        browser.close()
    out = out_dir / "u7_contrast_20261125.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    total_fail = sum(v["failed"] for v in report["pages"].values())
    summary = {
        k: {
            "sampled": v["sampled"],
            "failed": v["failed"],
            "manual": v.get("manual_review_gradient", 0),
        }
        for k, v in report["pages"].items()
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"total_failed_samples={total_fail} evidence -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
