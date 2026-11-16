"""UI3 Deep Audit — runtime evidence capture (AUDIT ONLY, read-only).

Captures fullPage screenshots + objective DOM metrics for every route,
supplementary viewports for key pages, drawer interaction, cold-start state,
and the three decision journeys. Writes audit-artifacts/<...>.png + metrics.json.
"""

import json
import os
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = os.getenv("BASE_URL", "http://127.0.0.1:8003").rstrip("/")
OUT = Path(__file__).resolve().parents[2] / "audit-artifacts"
OUT.mkdir(exist_ok=True)
ROUTES = {
    "monitoring-overview": "/monitoring-page",
    "market-analysis": "/indicators-page",
    "market-structure": "/structure-page",
    "market-events": "/market-events-page",
    "macro-calendar": "/macro-calendar-page",
    "alert-center": "/alerts-page",
    "knowledge-base": "/knowledge-page",
    "ashare-etf": "/ashare-etf-page",
    "btc-derivatives": "/btc-derivatives-page",
    "ai-strategy": "/strategy-page",
    "gold-allocation": "/gold-allocation-page",
}
KEY_PAGES = {
    "monitoring-overview",
    "ai-strategy",
    "market-analysis",
    "market-structure",
    "btc-derivatives",
    "gold-allocation",
}
metrics = {}
errors_global = []


def settle(page, ms=4500):
    page.wait_for_timeout(ms)


def snapshot(page, name, full_page=True):
    page.screenshot(path=str(OUT / f"{name}.png"), full_page=full_page)


def page_metrics(page, page_id, viewport):
    m = page.evaluate(
        """() => {
        const cs = (el) => getComputedStyle(el);
        const h1 = document.querySelector("h1");
        const cards = document.querySelectorAll("[class*=card]").length;
        const chips = [...document.querySelectorAll("[class*=chip]")].slice(0, 400);
        const chipTones = {};
        const toneRe = /chip-(bull|bear|neutral|event|positive|negative|info|warn)/;
        for (const c of chips) {
          const t = [...c.classList].find(x => toneRe.test(x));
          if (t) chipTones[t] = (chipTones[t] || 0) + 1;
        }
        const fontSizes = {};
        for (const el of document.querySelectorAll("h1,h2,h3,strong,b")) {
          const s = cs(el).fontSize;
          fontSizes[s] = (fontSizes[s] || 0) + 1;
        }
        const healthEls = [...document.querySelectorAll("[data-shell-health-label]")];
        return {
          title: document.title,
          h1: h1 ? h1.textContent.trim() : null,
          h1FontSize: h1 ? cs(h1).fontSize : null,
          cards,
          chipTotal: chips.length,
          chipTones,
          fontSizes,
          pageHeight: document.documentElement.scrollHeight,
          horizontalOverflow: document.documentElement.scrollWidth > window.innerWidth + 2,
          viewport: `${window.innerWidth}x${window.innerHeight}`,
          healthChips: healthEls.map(e => e.textContent.trim()),
          skeletonCount: document.querySelectorAll("[class*=skeleton],[class*=shimmer]").length,
        };
      }"""
    )
    m["page"] = page_id
    metrics[f"{page_id}@{viewport}"] = m
    return m


with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    ctx = browser.new_context(viewport={"width": 2560, "height": 1440})
    page = ctx.new_page()
    page.on("pageerror", lambda e: errors_global.append(f"{page.url}: {e}"))
    page.on("console", lambda m: errors_global.append(f"console.error {m.text}")) if False else None
    console_errors = []
    page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)

    # --- cold start state on monitoring (skeleton window) ---
    page.goto(f"{BASE}/monitoring-page", wait_until="domcontentloaded")
    page.wait_for_timeout(700)
    snapshot(page, "monitoring/2560-coldstart")
    settle(page)
    snapshot(page, "monitoring/2560-normal")
    metrics["monitoring-coldstart"] = {
        "skeletons": page.evaluate(
            "document.querySelectorAll('[class*=skeleton],[class*=shimmer]').length"
        ),
    }

    # --- all routes at 2560 ---
    for pid, route in ROUTES.items():
        try:
            t0 = time.time()
            page.goto(f"{BASE}{route}", wait_until="domcontentloaded")
            settle(page, 4500 if pid in KEY_PAGES else 3000)
            snap_name = f"{pid}/2560-normal" if pid in KEY_PAGES else f"secondary/{pid}-2560"
            target = OUT / pid if pid in KEY_PAGES else OUT / "secondary"
            target.mkdir(exist_ok=True)
            snapshot(page, snap_name)
            m = page_metrics(page, pid, "2560x1440")
            m["loadSeconds"] = round(time.time() - t0, 1)
            m["consoleErrors"] = console_errors[-5:]
        except Exception as exc:
            metrics[f"{pid}@2560x1440"] = {"page": pid, "error": str(exc)}
            errors_global.append(f"{pid}: {exc}")

    # --- supplementary viewports for key pages ---
    for w, h in ((1920, 1080), (1440, 900)):
        page.set_viewport_size({"width": w, "height": h})
        for pid in KEY_PAGES:
            try:
                page.goto(f"{BASE}{ROUTES[pid]}", wait_until="domcontentloaded")
                settle(page, 3500)
                snapshot(page, f"{pid}/{w}-normal")
                page_metrics(page, pid, f"{w}x{h}")
            except Exception as exc:
                metrics[f"{pid}@{w}x{h}"] = {"page": pid, "error": str(exc)}
    page.set_viewport_size({"width": 2560, "height": 1440})

    # --- strategy drawer interaction ---
    try:
        page.goto(f"{BASE}/strategy-page", wait_until="domcontentloaded")
        settle(page, 5000)
        snapshot(page, "ai-strategy/2560-normal")
        cell = page.locator(
            ".strategy-scan-matrix button, .strategy-scan-matrix [role=button], "
            ".scan-matrix button, [data-matrix-cell]"
        ).first
        if cell.count() > 0:
            cell.click(timeout=5000)
            page.wait_for_timeout(3500)
            snapshot(page, "ai-strategy/2560-drawer")
            metrics["strategy-drawer"] = page.evaluate(
                """() => {
                const panel = document.querySelector(
                  ".strategy-detail-panel, [class*=detail-panel], [class*=drawer]");
                if (!panel) return {found: false};
                const heads = [...panel.querySelectorAll("h1,h2,h3,.eyebrow,strong")].slice(0, 24)
                  .map(e => `${e.tagName}:${e.className}:${e.textContent.trim().slice(0, 60)}`);
                return {found: true, firstBlocks: heads,
                        panelHeight: panel.scrollHeight};
              }"""
            )
        else:
            metrics["strategy-drawer"] = {"found": False, "reason": "no matrix cell found"}
            snapshot(page, "ai-strategy/2560-nocell")
    except Exception as exc:
        metrics["strategy-drawer"] = {"error": str(exc)}

    # --- ranked list screenshot ---
    try:
        snapshot(page, "ai-strategy/2560-full-ranked")
    except Exception:
        pass

    # --- Journey A: monitoring -> strategy -> drawer -> back ---
    journey = {}
    try:
        page.goto(f"{BASE}/monitoring-page", wait_until="domcontentloaded")
        settle(page, 3500)
        journey["A1_monitoring_url"] = page.url
        nav = page.locator('[data-page-link="ai-strategy"]').first
        nav.click(timeout=5000)
        page.wait_for_timeout(4000)
        journey["A2_strategy_url"] = page.url
        journey["A2_selection_kept"] = page.evaluate(
            "document.querySelector('#app-page-title')?.textContent || ''"
        )
        snapshot(page, "journey/A2-strategy-from-monitoring")
    except Exception as exc:
        journey["A_error"] = str(exc)

    # --- Journey B: strategy -> open drawer (opportunity inspect) ---
    try:
        cell = page.locator(
            ".strategy-scan-matrix button, .strategy-scan-matrix [role=button], "
            ".scan-matrix button, [data-matrix-cell]"
        ).first
        if cell.count() > 0:
            cell.click(timeout=5000)
            page.wait_for_timeout(3000)
            journey["B_drawer_open"] = True
            snapshot(page, "journey/B-drawer")
        page.keyboard.press("Escape")
        page.wait_for_timeout(800)
        journey["B_after_escape_url"] = page.url
    except Exception as exc:
        journey["B_error"] = str(exc)

    # --- Journey C: monitoring direction vs strategy direction ---
    try:
        page.goto(f"{BASE}/monitoring-page", wait_until="domcontentloaded")
        settle(page, 3500)
        journey["C_monitoring_direction_text"] = page.evaluate(
            """() => {
            const els = [...document.querySelectorAll("[class*=direction],[class*=bias]")];
            const el = els.slice(0, 6);
            return el.map(e => e.textContent.trim().slice(0, 80));
          }"""
        )
        snapshot(page, "journey/C-monitoring-direction")
    except Exception as exc:
        journey["C_error"] = str(exc)

    metrics["journeys"] = journey
    metrics["pageerrors"] = errors_global[:20]
    browser.close()

(OUT / "metrics.json").write_text(
    json.dumps(metrics, ensure_ascii=False, indent=1), encoding="utf-8"
)
print("captured:", len(list(OUT.rglob("*.png"))), "screenshots")
print("pageerrors:", len(errors_global))
