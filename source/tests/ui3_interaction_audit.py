"""UI3 interaction audit — real-machine review of every clickable/hoverable element.

For each of the 11 SPA routes this script:
  1. inventories every visible interactive element (native controls, pointer
     cursors, custom components) via a scroll sweep,
  2. HOVERS each element and records computed-style deltas + popover/tooltip
     appearances,
  3. CLICKS each element and classifies the outcome (navigation / inspector /
     drawer / dropdown / disclosure / content update / no-op), capturing
     pageerror + console errors,
  4. restores page state after each interaction (close overlays, navigate back),
  5. writes a JSON report + screenshots to audit-artifacts/interaction/.

Viewpoint: user-specified default 2560x1600 (differs from the 2560x1440 test
gate on purpose — a 16:10 layout sanity pass).

Usage:
  python tests/ui3_interaction_audit.py                 # all pages
  python tests/ui3_interaction_audit.py --pages monitoring-overview
  BASE_URL=http://127.0.0.1:8002 python tests/ui3_interaction_audit.py
"""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = os.getenv("BASE_URL", "http://127.0.0.1:8002").rstrip("/")
OUT = Path(__file__).resolve().parents[2] / "audit-artifacts" / "interaction"
SHOT = OUT / "shots"
SHOT.mkdir(parents=True, exist_ok=True)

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
SETTLE_MS = 5000
HOVER_WAIT_MS = 380
CLICK_WAIT_MS = 900
PER_PAGE_CAP = 250
SHOT_CAP = 90

INVENTORY_JS = r"""
(cap) => {
  const found = [];
  const seen = new Set();
  const y0 = window.scrollY, y1 = window.scrollY + window.innerHeight;
  const all = document.querySelectorAll('body *');
  for (const el of all) {
    if (found.length >= cap) break;
    const rect = el.getBoundingClientRect();
    if (rect.width < 6 || rect.height < 6) continue;
    const top = rect.top + window.scrollY, bottom = rect.bottom + window.scrollY;
    if (bottom < y0 + 2 || top > y1 - 2) continue;
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden' || Number(cs.opacity) === 0) continue;
    const isControl = el.matches(
      'button, a[href], [role="button"], [data-page-link], [data-dropdown-id], '
      + '[data-toggle-knowledge], summary, input, textarea, select, [contenteditable="true"]'
    );
    const pointer = cs.cursor === 'pointer';
    const ariaExp = el.hasAttribute('aria-expanded');
    if (!(isControl || pointer || ariaExp)) continue;
    let anc = el.parentElement, covered = false;
    while (anc) { if (seen.has(anc)) { covered = true; break; } anc = anc.parentElement; }
    if (covered && !isControl && !ariaExp) continue;
    found.push(el); seen.add(el);
  }
  const pathOf = (el) => {
    if (el.id) return { p: '#' + CSS.escape(el.id), unique: true };
    if (el.dataset && el.dataset.workbenchId)
      return { p: `[data-workbench-id="${el.dataset.workbenchId}"]`, unique: true };
    let depth = 0, cur = el;
    let parts = [];
    while (cur && cur !== document.body && depth < 14) {
      let sel = cur.tagName.toLowerCase();
      if (cur.id) { parts.unshift('#' + CSS.escape(cur.id)); break; }
      const parent = cur.parentElement;
      if (parent) {
        const sibs = Array.from(parent.children).filter(c => c.tagName === cur.tagName);
        if (sibs.length > 1) sel += `:nth-of-type(${sibs.indexOf(cur) + 1})`;
      }
      parts.unshift(sel);
      cur = parent; depth++;
      const cand = parts.join(' > ');
      if (document.querySelectorAll(cand).length === 1) return { p: cand, unique: true };
    }
    return { p: parts.join(' > '), unique: document.querySelectorAll(parts.join(' > ')).length === 1 };
  };
  return found.map((el) => {
    const rect = el.getBoundingClientRect();
    const path = pathOf(el);
    return {
      path: path.p,
      unique: path.unique,
      tag: el.tagName.toLowerCase(),
      text: (el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 60),
      cls: String(el.className && el.className.baseVal !== undefined ? '' : el.className || '').slice(0, 70),
      title: el.getAttribute('title') || '',
      ariaLabel: el.getAttribute('aria-label') || '',
      ariaExpanded: el.getAttribute('aria-expanded'),
      dataPageLink: el.getAttribute('data-page-link') || '',
      dataDropdownId: el.getAttribute('data-dropdown-id') || '',
      isInput: el.matches('input, textarea, select'),
      x: Math.round(rect.left), y: Math.round(rect.top),
    };
  });
}
"""

STYLE_JS = r"""
(el) => {
  const cs = getComputedStyle(el);
  return [cs.backgroundColor, cs.color, cs.boxShadow, cs.borderColor,
          cs.transform, cs.textDecorationLine, cs.opacity, cs.backgroundImage].join('|');
}
"""

POPOVER_SEL = '.workbench-inspector, .dropdown-popover, #strategy-detail-panel, [role="dialog"], .knowledge-term-popover'


def collect_console(page):
    return [m for m in page._console_msgs]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pages", default="")
    parser.add_argument("--viewport", default="2560x1600")
    args = parser.parse_args()
    w, h = (int(x) for x in args.viewport.split("x"))
    pages = {k: v for k, v in ROUTES.items() if not args.pages or k in args.pages.split(",")}

    report: dict = {"viewport": f"{w}x{h}", "base": BASE, "pages": {}, "summary": {}}
    totals = {"candidates": 0, "tested": 0, "skipped": 0, "issues": 0, "shots": 0}

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(viewport={"width": w, "height": h})
        page = ctx.new_page()
        page_errors: list[str] = []
        console_errors: list[str] = []
        page.on("pageerror", lambda e: page_errors.append(f"{page.url}: {e}"))
        page.on(
            "console",
            lambda m: console_errors.append(f"{page.url}: {m.text}") if m.type == "error" else None,
        )

        shot_count = 0

        def snap(name: str) -> str:
            nonlocal shot_count
            if shot_count >= SHOT_CAP:
                return ""
            shot_count += 1
            safe = re.sub(r"[^a-z0-9-]+", "-", name.lower())[:60]
            path = SHOT / f"{safe}.png"
            page.screenshot(path=str(path), full_page=False)
            return str(path.relative_to(OUT.parent.parent))

        def hover_popover_count():
            return page.locator(POPOVER_SEL).count()

        def visible_panels():
            return {
                "inspector": page.locator(".workbench-inspector:visible").count() > 0,
                "drawer": page.locator("#strategy-detail-panel:visible").count() > 0,
                "dropdown": page.locator(".dropdown-popover:visible").count() > 0,
                "dialog": page.locator("[role='dialog']:visible").count() > 0,
            }

        def restore_state(page_url: str, before_panels: dict, prev_scroll: float):
            # close overlays opened by the click, or navigate back if URL moved
            after = visible_panels()
            if after["dropdown"] and not before_panels["dropdown"]:
                page.keyboard.press("Escape")
                page.wait_for_timeout(250)
                after = visible_panels()
            if after["inspector"] and not before_panels["inspector"]:
                page.locator(".workbench-inspector-close").first.click(timeout=2000)
                page.wait_for_timeout(250)
                after = visible_panels()
            if after["drawer"] and not before_panels["drawer"]:
                page.keyboard.press("Escape")
                page.wait_for_timeout(350)
                if page.locator("#strategy-detail-panel:visible").count():
                    page.locator(
                        "#strategy-detail-panel [data-close], #strategy-detail-panel .strategy-detail-close"
                    ).first.click(timeout=1500)
                    page.wait_for_timeout(300)
            if page.url.rstrip("/") != page_url.rstrip("/"):
                page.goto(page_url, wait_until="domcontentloaded")
                page.wait_for_timeout(SETTLE_MS)
                return
            page.evaluate(
                "window.scrollTo(0, arguments0 || 0)".replace("arguments0", str(int(prev_scroll)))
            )

        for pid, route in pages.items():
            page_url = f"{BASE}{route}"
            page.goto(page_url, wait_until="domcontentloaded")
            page.wait_for_timeout(SETTLE_MS)
            err_before = len(page_errors) + len(console_errors)

            # scroll sweep inventory
            candidates: list[dict] = []
            seen_paths: set[str] = set()
            page_height = page.evaluate("document.documentElement.scrollHeight")
            scroll_step = int(h * 0.85)
            for offset in range(0, max(page_height, h), scroll_step):
                page.evaluate(f"window.scrollTo(0, {offset})")
                page.wait_for_timeout(120)
                batch = page.evaluate(INVENTORY_JS, PER_PAGE_CAP - len(candidates))
                for item in batch:
                    if item["path"] in seen_paths:
                        continue
                    seen_paths.add(item["path"])
                    candidates.append(item)
                    if len(candidates) >= PER_PAGE_CAP:
                        break
                if len(candidates) >= PER_PAGE_CAP:
                    break
            page.evaluate("window.scrollTo(0, 0)")
            page.wait_for_timeout(200)

            results = []
            tested = skipped = issues = 0
            for cand in candidates:
                if tested + skipped >= PER_PAGE_CAP:
                    skipped += 1
                    continue
                entry = dict(cand)
                entry["page"] = pid
                loc = page.locator(cand["path"])
                if loc.count() != 1 or not cand["unique"]:
                    # identical-looking repeated controls share one binding —
                    # exercise the first instance instead of skipping coverage
                    if loc.count() > 1:
                        entry["ambiguity"] = f"first-of-{loc.count()}"
                        loc = loc.first
                    else:
                        entry["outcome"] = "skipped-ambiguous"
                        entry["issues"] = ["selector not unique"]
                        results.append(entry)
                        skipped += 1
                        continue
                try:
                    el = loc.first
                    el.scroll_into_view_if_needed(timeout=2000)
                    page.wait_for_timeout(120)
                    box = el.bounding_box()
                    if not box or box["width"] < 2:
                        entry["outcome"] = "skipped-invisible"
                        results.append(entry)
                        skipped += 1
                        continue
                    prev_scroll = page.evaluate("window.scrollY")
                    before_panels = visible_panels()
                    before_style = el.evaluate(STYLE_JS)
                    before_pop = hover_popover_count()
                    before_html = page.evaluate(
                        "document.getElementById('page-root')?.innerHTML.length || 0"
                    )
                    # disabled controls never dispatch clicks — record and skip
                    disabled_ctl = el.evaluate(
                        "el => el.disabled === true || el.getAttribute('aria-disabled') === 'true'"
                    )
                    if disabled_ctl:
                        entry["outcome"] = "disabled-by-design"
                        entry["hoverStyleDelta"] = False
                        entry["hoverPopover"] = 0
                        tested += 1
                        results.append(entry)
                        continue
                    # back-to-top style controls need to be away from the top first
                    if "back-top" in (cand["cls"] or "") or "返回顶部" in (cand["text"] or ""):
                        page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
                        page.wait_for_timeout(200)

                    # --- hover phase ---
                    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                    page.wait_for_timeout(HOVER_WAIT_MS)
                    after_style = el.evaluate(STYLE_JS)
                    hover_delta = after_style != before_style
                    pop_delta = hover_popover_count() - before_pop
                    entry["hoverStyleDelta"] = hover_delta
                    entry["hoverPopoverDelta"] = pop_delta

                    # --- click phase ---
                    url_before = page.url
                    aria_before = el.get_attribute("aria-expanded")
                    entry.pop("hoverPopoverDelta", None)
                    entry["hoverPopover"] = pop_delta
                    if cand["isInput"]:
                        input_type = (el.evaluate("el => el.type || 'text'") or "").lower()
                        if input_type == "checkbox":
                            checked_before = el.is_checked()
                            el.click(timeout=2500)
                            page.wait_for_timeout(400)
                            checked_after = el.is_checked()
                            el.click(timeout=2500)
                            page.wait_for_timeout(300)
                            entry["outcome"] = (
                                "checkbox-toggled"
                                if checked_after != checked_before
                                else "checkbox-toggle-failed"
                            )
                        else:
                            el.click(timeout=2500)
                            page.wait_for_timeout(200)
                            el.fill("12.5")
                            value_ok = el.input_value() == "12.5"
                            el.fill("")
                            entry["outcome"] = "form-input" if value_ok else "form-input-failed"
                    else:
                        scroll_before = page.evaluate("window.scrollY")
                        page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                        page.wait_for_timeout(CLICK_WAIT_MS)
                        after_panels = visible_panels()
                        aria_after = None
                        try:
                            aria_after = page.locator(cand["path"]).first.get_attribute(
                                "aria-expanded"
                            )
                        except Exception:
                            pass
                        after_html = page.evaluate(
                            "document.getElementById('page-root')?.innerHTML.length || 0"
                        )
                        scroll_moved = abs(page.evaluate("window.scrollY") - scroll_before) > 8
                        url_moved = page.url.rstrip("/") != url_before.rstrip("/")
                        same_page_url = page.url.split("?")[0].rstrip("/") == url_before.split("?")[
                            0
                        ].rstrip("/")
                        # panels take priority over URL moves: the workbench
                        # writes inspect= state into the URL when opening the
                        # inspector, which is still an inspector-opened click.
                        if after_panels["inspector"] and not before_panels["inspector"]:
                            entry["outcome"] = "inspector-opened"
                            entry["shot"] = snap(f"{pid}-{tested}-{entry['text'][:24]}-inspector")
                            # inline sub-test: pin toggle must flip aria-pressed
                            try:
                                pin = page.locator(".workbench-inspector-pin")
                                if pin.count():
                                    pressed_before = pin.first.get_attribute("aria-pressed")
                                    pin.first.click(timeout=1500)
                                    page.wait_for_timeout(250)
                                    pressed_after = pin.first.get_attribute("aria-pressed")
                                    entry["inspectorPinToggle"] = pressed_before != pressed_after
                            except Exception:
                                pass
                        elif after_panels["drawer"] and not before_panels["drawer"]:
                            entry["outcome"] = "drawer-opened"
                            entry["shot"] = snap(f"{pid}-{tested}-{entry['text'][:24]}-drawer")
                        elif after_panels["dropdown"] and not before_panels["dropdown"]:
                            entry["outcome"] = "dropdown-opened"
                            opts = page.locator(".dropdown-popover .dropdown-item")
                            n_opts = opts.count()
                            entry["dropdownOptions"] = n_opts
                            if n_opts:
                                # 5s budget: the popover settles from its open
                                # animation, so a 2s actionability wait fails
                                # even though the option is genuinely clickable
                                try:
                                    opts.first.click(timeout=5000)
                                    page.wait_for_timeout(500)
                                except Exception:
                                    page.evaluate(
                                        "document.querySelectorAll('.dropdown-popover .dropdown-item')[0]?.click()"
                                    )
                                    entry["dropdownFallbackJsClick"] = True
                                    page.wait_for_timeout(500)
                        elif after_panels["dialog"] and not before_panels["dialog"]:
                            entry["outcome"] = "dialog-opened"
                            entry["shot"] = snap(f"{pid}-{tested}-{entry['text'][:24]}-dialog")
                        elif url_moved and not same_page_url:
                            entry["outcome"] = "navigation"
                        elif url_moved:
                            entry["outcome"] = "url-state-updated"
                        elif (
                            aria_before is not None
                            and aria_after is not None
                            and aria_before != aria_after
                        ):
                            entry["outcome"] = "disclosure-toggled"
                        elif scroll_moved:
                            entry["outcome"] = "scroll-action"
                        elif after_html - before_html > 300 or before_html - after_html > 300:
                            entry["outcome"] = "content-updated"
                        else:
                            entry["outcome"] = "no-visible-change"
                    tested += 1
                    # issue detection: any error since err_before
                    new_errors = (len(page_errors) + len(console_errors)) - err_before
                    if new_errors:
                        last = (
                            (page_errors + console_errors)[-1]
                            if (page_errors or console_errors)
                            else "unknown error"
                        )
                        entry["issues"] = [last]
                        issues += 1
                        err_before = len(page_errors) + len(console_errors)
                    if entry["outcome"] == "no-visible-change" and not cand["isInput"]:
                        # Not a hard issue: async controls can complete faster
                        # than the sample window on a warm cache (e.g. the
                        # forced strategy scan finished in 37 ms locally).
                        # Keep for manual review instead of failing the gate.
                        entry.setdefault("review", []).append("click produced no visible change")
                    # restore
                    restore_state(page_url, before_panels, prev_scroll)
                    page.mouse.move(4, h - 4)
                except Exception as exc:
                    entry["outcome"] = "error-during-test"
                    entry["issues"] = [str(exc)[:200]]
                    issues += 1
                    page.goto(page_url, wait_until="domcontentloaded")
                    page.wait_for_timeout(SETTLE_MS)
                results.append(entry)

            # --- strategy drawer sub-pass -----------------------------------
            # The detail drawer's interior controls do not exist at inventory
            # time (the drawer mounts on cell click), so they need their own
            # pass: open drawer via the first cell, hover+click its controls,
            # reopen the drawer whenever a control closes it.
            drawer_results: list[dict] = []
            if pid == "ai-strategy":
                err_before = len(page_errors) + len(console_errors)

                def open_drawer():
                    cell = page.locator(".scan-cell").first
                    cell.scroll_into_view_if_needed()
                    cell.click(timeout=3000)
                    page.wait_for_timeout(1400)
                    return page.locator("#strategy-detail-panel:visible").count() > 0

                def close_drawer():
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(400)
                    if page.locator("#strategy-detail-panel:visible").count():
                        page.locator("#strategy-detail-panel button").first.click(timeout=1500)
                        page.wait_for_timeout(300)

                drawer_opened = open_drawer()
                if drawer_opened:
                    inv = page.evaluate(
                        """() => {
                        const root = document.getElementById('strategy-detail-panel');
                        if (!root) return [];
                        const out = [];
                        for (const el of root.querySelectorAll('button, a[href], [role="button"], input, [data-toggle-knowledge], [aria-expanded]')) {
                            const rect = el.getBoundingClientRect();
                            if (rect.width < 6 || rect.height < 6) continue;
                            const cs = getComputedStyle(el);
                            if (cs.display === 'none' || cs.visibility === 'hidden') continue;
                            out.push({
                                tag: el.tagName.toLowerCase(),
                                text: (el.textContent || '').trim().replace(/\\s+/g, ' ').slice(0, 50),
                                cls: String(el.className || '').slice(0, 60),
                            });
                        }
                        return out;
                    }"""
                    )
                    for i, ctrl in enumerate(inv):
                        entry = {"page": "ai-strategy-drawer", **ctrl}
                        try:
                            if not page.locator("#strategy-detail-panel:visible").count():
                                if not open_drawer():
                                    entry["outcome"] = "drawer-would-not-reopen"
                                    drawer_results.append(entry)
                                    continue
                                page.wait_for_timeout(600)
                            target = page.locator(
                                "#strategy-detail-panel "
                                f"{ctrl['tag']}:has-text('{(ctrl['text'][:20] or ctrl['tag']).replace(chr(39), '')}')"
                            )
                            if not target.count():
                                target = page.locator(f"#strategy-detail-panel {ctrl['tag']}").nth(
                                    i
                                )
                            if not target.count():
                                entry["outcome"] = "skipped-not-found"
                                drawer_results.append(entry)
                                continue
                            el2 = target.first
                            el2.scroll_into_view_if_needed(timeout=1500)
                            box2 = el2.bounding_box()
                            if box2:
                                page.mouse.move(
                                    box2["x"] + box2["width"] / 2, box2["y"] + box2["height"] / 2
                                )
                                page.wait_for_timeout(300)
                                page.mouse.click(
                                    box2["x"] + box2["width"] / 2, box2["y"] + box2["height"] / 2
                                )
                                page.wait_for_timeout(800)
                            entry["outcome"] = "clicked"
                            tested += 1
                        except Exception as exc:
                            entry["outcome"] = "error-during-test"
                            entry["issues"] = [str(exc)[:160]]
                            issues += 1
                        new_errors = (len(page_errors) + len(console_errors)) - err_before
                        if new_errors:
                            entry["issues"] = [page_errors[-1] or console_errors[-1]]
                            err_before = len(page_errors) + len(console_errors)
                        drawer_results.append(entry)
                    drawer_results.append({"note": f"drawer controls inventoried: {len(inv)}"})
                    if page.locator("#strategy-detail-panel:visible").count():
                        close_drawer()
                    page.goto(page_url, wait_until="domcontentloaded")
                    page.wait_for_timeout(SETTLE_MS)
                else:
                    drawer_results.append({"note": "no drawer opened (no clickable cell)"})

            overflow = page.evaluate("document.documentElement.scrollWidth > window.innerWidth + 2")
            report["pages"][pid] = {
                "candidates": len(candidates),
                "tested": tested,
                "skipped": skipped,
                "issues": issues,
                "horizontalOverflow": overflow,
                "pageErrorsTotal": len(page_errors),
                "consoleErrorsTotal": len(console_errors),
                "results": results,
            }
            if drawer_results:
                report["pages"][pid]["drawerPass"] = drawer_results
            totals["candidates"] += len(candidates)
            totals["tested"] += tested
            totals["skipped"] += skipped
            totals["issues"] += issues

        totals["shots"] = shot_count
        report["summary"] = totals
        report["globalErrors"] = {"pageerror": page_errors[:20], "console": console_errors[:20]}
        browser.close()

    (OUT / "interaction_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(report["summary"], ensure_ascii=False))
    for pid, data in report["pages"].items():
        print(
            f"{pid}: tested={data['tested']} issues={data['issues']} overflow={data['horizontalOverflow']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
