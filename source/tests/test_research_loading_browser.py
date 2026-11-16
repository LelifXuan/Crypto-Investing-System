"""Browser plugin not available: Playwright proves loading state transitions."""

import os
import re
import time
from pathlib import Path

import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research
from test_workbench_browser_contract import BASE_URL


def capture(page, name):
    folder = Path(os.environ.get("RESEARCH_SCREENSHOT_DIR", "tests/screenshots"))
    folder.mkdir(parents=True, exist_ok=True)
    # Match the shared screenshot helper's bounded retry for Chromium's capture
    # protocol error only. Page failures and persistent capture errors still fail.
    for attempt in range(3):
        try:
            page.screenshot(path=str(folder / f"research-activity-{name}.png"), full_page=True)
            return
        except PlaywrightError as error:
            if "Unable to capture screenshot" not in str(error) or attempt == 2:
                raise
            page.wait_for_timeout(100 * (attempt + 1))


def resume(page):
    page.evaluate(
        "Object.defineProperty(document,'hidden',{configurable:true,value:true});"
        "document.dispatchEvent(new Event('visibilitychange'));"
        "Object.defineProperty(document,'hidden',{configurable:true,value:false});"
        "document.dispatchEvent(new Event('visibilitychange'))"
    )


@pytest.mark.parametrize("width,height", [(2560, 1440), (390, 844)])
def test_cold_read_then_chart_read_then_content(width, height):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        page.add_init_script(
            "window.researchLayoutShifts=[];new PerformanceObserver(list=>{"
            "for(const entry of list.getEntries())if(!entry.hadRecentInput)"
            "window.researchLayoutShifts.push({value:entry.value,"
            "sources:entry.sources.map(s=>s.node?.className||s.node?.id||'unknown')});"
            "}).observe({type:'layout-shift',buffered:true})"
        )
        errors, console, held, charts = [], [], [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda msg: console.append(msg.text) if msg.type == "error" else None)
        install_research(page, {})
        page.route("**/research/workbench?**", lambda route: held.append(route))
        page.route("**/research/snapshots/**/chart**", lambda route: charts.append(route))
        response = page.goto(f"{BASE_URL}/research-page", wait_until="domcontentloaded")
        assert response.status == 200
        expect(page.locator(".research-context-wait")).to_be_visible()
        expect(page.locator(".research-matrix-wait")).to_have_count(4)
        expect(page.locator("[data-research-chart-wait]")).to_be_visible()
        expect(page.locator(".research-chart-stage")).to_have_attribute("aria-busy", "true")
        assert (
            page.locator(".research-wait-glyph i").first.evaluate(
                "el=>getComputedStyle(el).animationName"
            )
            == "research-bars"
        )
        assert not page.locator("#research-candle-chart").get_attribute("data-snapshot-id")
        assert page.locator(".research-reading-status").get_attribute("aria-valuenow") is None
        capture(page, f"{width}-cold")
        assert held
        held[0].fallback()
        page.unroute("**/research/workbench?**")
        expect(page.locator(".research-context-wait")).to_have_count(0)
        expect(page.locator("[data-research-chart-wait]")).to_contain_text("正在读取该版本图表")
        capture(page, f"{width}-chart")
        assert charts
        for route in charts:
            route.fallback()
        page.unroute("**/research/snapshots/**/chart**")
        expect(page.locator("#research-candle-chart")).to_have_attribute(
            "data-snapshot-id", re.compile(r"research-price:.*")
        )
        expect(page.locator(".research-chart-stage")).to_have_attribute("aria-busy", "false")
        expect(page.locator("[data-research-chart-wait]")).to_have_count(0)
        expect(page.locator(".research-workbench")).to_have_attribute(
            "data-research-activity", "idle"
        )
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        capture(page, f"{width}-ready")
        shifts = page.evaluate("window.researchLayoutShifts")
        assert sum(item["value"] for item in shifts) < 0.1, shifts
        assert not errors and not console, (errors, console)
        browser.close()


def test_error_and_empty_stop_activity_and_recovery_preserves_visible_chart():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state, errors = {"price_failure": True}, []
        page.on("pageerror", lambda error: errors.append(str(error)))
        install_research(page, state)
        page.goto(f"{BASE_URL}/research-page", wait_until="domcontentloaded")
        expect(page.locator("#research-job-status")).to_contain_text("研究证据暂不可读")
        expect(page.locator(".research-workbench")).to_have_attribute(
            "data-research-activity", "idle"
        )
        expect(page.locator("[data-research-chart-wait]")).to_have_count(0)
        state.update(price_failure=False, missing_prices=True)
        resume(page)
        expect(page.locator(".research-chart-empty")).to_have_text("暂无可展示的已发布行情")
        expect(page.locator(".research-reading-status")).to_have_count(0)
        capture(page, "empty")
        state["missing_prices"] = False
        resume(page)
        chart = page.locator("#research-candle-chart")
        expect(chart).to_have_attribute("data-snapshot-id", re.compile(r"research-price:.*"))
        original = chart.get_attribute("data-snapshot-id")
        held = []
        page.route("**/research/workbench?**", lambda route: held.append(route))
        resume(page)
        expect(page.locator("#research-job-status")).to_contain_text("保留已有证据")
        expect(chart).to_have_attribute("data-snapshot-id", original)
        expect(page.locator("[data-research-chart-wait]")).to_have_count(0)
        capture(page, "background-read")
        assert held
        held[0].fallback()
        page.unroute("**/research/workbench?**")
        expect(page.locator(".research-workbench")).to_have_attribute(
            "data-research-activity", "idle"
        )
        assert not errors, errors
        browser.close()


def test_reduced_motion_keeps_status_and_spa_exit_cancels_read():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440}, reduced_motion="reduce")
        errors, held, requests = [], [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("requestfailed", lambda request: requests.append(request.url))
        install_research(page, {})
        page.route("**/research/workbench?**", lambda route: held.append(route))
        page.goto(f"{BASE_URL}/research-page", wait_until="domcontentloaded")
        expect(page.locator("[data-research-chart-wait]")).to_be_visible()
        for selector in (
            ".research-wait-glyph i",
            ".research-progress-track i",
            ".research-pending-dot",
        ):
            assert (
                page.locator(selector).first.evaluate("el=>getComputedStyle(el).animationName")
                == "none"
            )
        expect(page.locator(".research-refresh")).to_have_count(0)
        capture(page, "reduced-motion")
        assert held
        page.get_by_role("button", name="展开配置与参考", exact=True).click()
        page.locator('.app-sidebar [data-page-link="knowledge-base"]').click()
        expect(page.locator(".knowledge-hero")).to_be_visible()
        expect(page.locator(".research-workbench")).to_have_count(0)
        expect(page).to_have_url(re.compile(r"/knowledge-page$"))
        assert any("/research/workbench?" in url for url in requests)
        assert not errors, errors
        browser.close()


def test_stale_refresh_animates_without_covering_last_known_chart():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state, errors = {"stale": True, "job": "running"}, []
        page.on("pageerror", lambda error: errors.append(str(error)))
        install_research(page, state)
        page.goto(f"{BASE_URL}/research-page", wait_until="domcontentloaded")
        chart = page.locator("#research-candle-chart")
        expect(chart).to_have_attribute("data-snapshot-id", re.compile(r"research-price:.*"))
        expect(page.locator("#research-context")).to_contain_text("当前保留上次研究证据")
        expect(page.locator('.research-horizon-notice[role="status"]')).to_contain_text(
            "当前价格待核验"
        )
        expect(page.locator(".research-reading-status")).to_contain_text("项更新")
        expect(page.locator("[data-research-chart-wait]")).to_have_count(0)
        # Background activity belongs to the status, after the manual
        # refresh control was retired. It must not cover the retained chart.
        expect(page.locator(".research-refresh")).to_have_count(0)
        for selector, animation in (
            (".research-reading-status .research-pending-dot", "research-breathe"),
            (".research-reading-status .research-progress-track i", "research-travel"),
        ):
            assert (
                page.locator(selector).evaluate("el=>getComputedStyle(el).animationName")
                == animation
            )
        capture(page, "stale-updating")
        state.update(stale=False, job="success")
        expect(page.locator(".research-workbench")).to_have_attribute(
            "data-research-activity", "idle", timeout=15000
        )
        expect(page.locator(".research-reading-status")).to_have_count(0)
        assert not errors, errors
        browser.close()


def test_chart_and_observations_publish_before_unrelated_evidence_finishes():
    """A slow source must not hold an already-returned chart behind the join."""
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        held, errors, completed = [], [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("response", lambda response: completed.append(response.url))
        install_research(page, {})
        page.route("**/research/coinglass/**", lambda route: held.append(route))
        page.goto(f"{BASE_URL}/research-page", wait_until="domcontentloaded")
        expect(page.locator("#research-candle-chart")).to_have_attribute(
            "data-snapshot-id", re.compile(r"research-price:.*"), timeout=2500
        )
        expect(page.locator("[data-research-chart-wait]")).to_have_count(0)
        # The observation response has settled independently. With 200 daily
        # bars, the weekly history is insufficient; it must say why, not wait
        # indefinitely or fabricate a weekly direction.
        expect(page.locator('.research-horizon-notice[role="status"]')).to_contain_text(
            "部分周期历史或方向条件不足"
        )
        assert held and any("/research/observations/" in url for url in completed)
        capture(page, "unrelated-source-pending")
        original = page.locator("#research-candle-chart").get_attribute("data-snapshot-id")
        page.locator('[data-research-asset="ETH"]').click()
        expect(page.locator(".research-chart-head h2")).to_have_text("ETH · 4H")
        expect(page.locator("#research-candle-chart")).not_to_have_attribute(
            "data-snapshot-id", original
        )
        expect(page.locator("#research-candle-chart")).to_have_attribute(
            "data-snapshot-id", re.compile(r"research-price:.*"), timeout=2500
        )
        assert not errors, errors
        browser.close()


def test_late_comparison_keeps_drawn_canvas_identity_and_keyboard_focus():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_research(page, {"with_changes": True})
        held = []
        page.route("**/research/price-changes/**", lambda route: held.append(route))
        page.goto(f"{BASE_URL}/research-page", wait_until="domcontentloaded")
        canvas = page.locator("#research-candle-chart")
        expect(canvas).to_have_attribute("data-snapshot-id", re.compile(r"research-price:.*"))
        canvas.evaluate("el=>window.drawnPriceCanvas=el")
        canvas.focus()
        assert held
        for route in held:
            route.fallback()
        expect(page.locator("#research-price-detail")).not_to_contain_text("正在读取该发布的对照")
        assert canvas.evaluate("el=>el===window.drawnPriceCanvas")
        expect(canvas).to_be_focused()
        page.keyboard.press("Home")
        expect(canvas).to_have_attribute("data-cursor-index", "0")
        browser.close()


def test_unchanged_poll_keeps_coverage_toggle_identity_and_focus():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        pending, polls = set(), []
        page.on(
            "request", lambda request: pending.add(request) if "/research/" in request.url else None
        )
        page.on("requestfinished", lambda request: pending.discard(request))
        page.on("requestfailed", lambda request: pending.discard(request))
        page.on(
            "response",
            lambda response: (
                polls.append(response.url) if "/refresh-jobs/" in response.url else None
            ),
        )
        install_research(page, {"stale": True, "job": "running"})
        page.goto(BASE_URL + "/research-page")
        expect(page.locator("#research-candle-chart")).to_have_attribute(
            "data-snapshot-id", re.compile(r"research-price:.*")
        )
        deadline = time.monotonic() + 8
        while pending and time.monotonic() < deadline:
            page.wait_for_timeout(50)
        assert not pending
        page.get_by_role("button", name="展开覆盖明细", exact=True).click()
        toggle = page.get_by_role("button", name="收起覆盖明细", exact=True)
        toggle.focus()
        toggle.evaluate("el=>window.savedCoverageToggle=el")
        before_html = page.locator("#research-coverage").inner_html()
        before_polls = len(polls)
        deadline = time.monotonic() + 5
        while len(polls) < before_polls + 2 and time.monotonic() < deadline:
            page.wait_for_timeout(50)
        assert len(polls) >= before_polls + 2
        page.wait_for_timeout(50)
        assert page.locator("#research-coverage").inner_html() == before_html
        assert toggle.evaluate("el=>el===window.savedCoverageToggle")
        expect(toggle).to_be_focused()
        browser.close()
