"""Browser plugin not available: data maintenance never requires user controls."""

import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright
from test_analysis_workbench import install_fixture
from test_command_palette_browser_contract import fixture_api
from test_structure_workbench import install_structure_fixture
from test_workbench_browser_contract import BASE_URL

CASES = [
    ("/macro-calendar-page", "/macro/calendar", ".macro-calendar-head"),
    ("/monitoring-page", "/monitoring/macro-overview", ".macro-home-groups"),
    ("/research-page", "/research/workbench", ".research-workbench"),
    ("/strategy-page", "/strategy/scan", ".strategy-scan-page"),
    ("/indicators-page", "/analysis/bundle", ".analysis-chart-grid"),
    ("/structure-page", "/structure/tab/bundle", ".structure-page"),
    ("/btc-derivatives-page", "/btc-derivatives/dashboard", ".btc-derivatives-page"),
    ("/gold-allocation-page", "/gold/workbench", ".gold-workbench-grid"),
    ("/ashare-etf-page", "/etf/quotes", ".etf-market-panel"),
]
MAINTENANCE = re.compile("刷新|更新日历|更新证据|重新推演|立即生成详情|重试读取|重试未完成翻译")


@pytest.mark.parametrize("route,endpoint,selector", CASES)
def test_visible_pages_read_again_without_maintenance_actions(route, endpoint, selector, tmp_path):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.clock.install()
        reads, errors = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def respond(request):
            fixture_api(request)

        page.route("**/api/v1/**", respond)
        if "indicators" in route:
            install_fixture(page, {})
        elif "structure" in route:
            install_structure_fixture(page, {})
        # Record requests independently of which deterministic fixture handles them.
        reads.clear()
        page.on(
            "request",
            lambda request: reads.append(request.url) if endpoint in request.url else None,
        )
        response = page.goto(BASE_URL + route, wait_until="domcontentloaded")
        expect(page.locator(selector).first).to_be_visible(timeout=15000)
        expect(page.get_by_role("button", name=MAINTENANCE)).to_have_count(0)
        page.wait_for_timeout(700)
        if "indicators" in route or "structure" in route:
            page.wait_for_function("""() => {
              const d=document.querySelector('#page-root').dataset;
              return d.analysisFetchState !== 'reading' && d.structureFetchState !== 'reading';
            }""")
        before = len(reads)
        assert before > 0, endpoint
        # This advances the page's normal timer; it never asks for a source
        # rebuild or injects a hidden replacement button.
        page.clock.fast_forward(301000 if "gold" in route or "etf" in route else 61000)
        page.wait_for_timeout(700)
        if len(reads) == before:
            page.clock.fast_forward(61000)
            page.wait_for_timeout(500)
        assert len(reads) > before, (route, reads)
        assert response.status == 200 and not errors
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        output = Path(os.getenv("VERIFY_SCREENSHOT_DIR", str(tmp_path))) / "automatic-pages"
        output.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(output / (route.strip("/") + ".png")), full_page=True)
        browser.close()


@pytest.mark.parametrize("kind", ["analysis", "structure"])
def test_unchanged_publication_preserves_reference_chart_nodes(kind):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.clock.install()
        if kind == "analysis":
            install_fixture(page, {})
            route, selector = "/indicators-page", ".analysis-chart-grid canvas"
        else:
            install_structure_fixture(page, {})
            route, selector = "/structure-page", ".structure-chart-svg"
        page.goto(BASE_URL + route)
        expect(page.locator(selector).first).to_be_visible()
        page.wait_for_function("""() => {
          const d=document.querySelector('#page-root').dataset;
          return d.analysisFetchState !== 'reading' && d.structureFetchState !== 'reading';
        }""")
        page.locator(selector).first.evaluate("el => window.originalReferenceChart = el")
        page.clock.fast_forward(61000)
        page.wait_for_timeout(500)
        assert page.locator(selector).first.evaluate("el => el === window.originalReferenceChart")
        browser.close()


def test_calendar_read_outage_retains_published_data_and_recovers():
    state = {"fail": False, "title": "已发布排期", "reads": 0}
    row = {
        "event_id": "automatic-cpi",
        "event_key": "us_cpi",
        "scheduled_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
        "status": "scheduled",
    }

    def respond(route):
        if "/macro/calendar" in route.request.url:
            state["reads"] += 1
            if state["fail"]:
                route.fulfill(status=503, json={"detail": "fixture offline"})
            else:
                route.fulfill(json=[{**row, "title": state["title"]}])
        else:
            fixture_api(route)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.clock.install()
        page.route("**/api/v1/**", respond)
        page.goto(BASE_URL + "/macro-calendar-page")
        expect(page.locator("#macro-calendar-detail")).to_contain_text("已发布排期")
        state["fail"] = True
        page.clock.fast_forward(61000)
        expect(page.locator(".macro-read-status")).to_contain_text("系统将自动重读")
        expect(page.locator("#macro-calendar-detail")).to_contain_text("已发布排期")
        state.update(fail=False, title="恢复后的排期")
        # Online recovery is a lifecycle event, not a user maintenance action.
        page.evaluate("window.dispatchEvent(new Event('online'))")
        expect(page.locator("#macro-calendar-detail")).to_contain_text("恢复后的排期")
        expect(page.locator(".macro-read-status")).to_have_count(0)
        assert state["reads"] <= 4
        browser.close()


def test_automatic_gold_reads_yield_to_unsaved_policy_inputs():
    from test_reference_density_browser import install_density

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.clock.install()
        state = {}
        install_density(page, state)
        page.goto(BASE_URL + "/gold-allocation-page")
        expect(page.locator(".gold-chart-grid canvas")).to_have_count(6)
        policy = page.locator('[data-gold-disclosure="policy"]')
        policy.locator("summary").click()
        field = page.locator('[name="fixed_dip_add_amount"]')
        field.fill("123")
        reads = state["reads"].count("/api/v1/gold/workbench")
        page.clock.fast_forward(361000)
        expect(field).to_have_value("123")
        expect(field).to_be_focused()
        assert state["reads"].count("/api/v1/gold/workbench") == reads
        assert "saved" not in state
        browser.close()


def test_automatic_analysis_updates_publication_metadata_with_identical_candles():
    from test_analysis_workbench import analysis_payload

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.clock.install()
        install_fixture(page, {})
        publication = analysis_payload()
        page.route("**/api/v1/analysis/bundle**", lambda route: route.fulfill(json=publication))
        page.goto(BASE_URL + "/indicators-page")
        badge = page.locator(".status-mode-badge")
        expect(badge).to_have_attribute("data-mode", "range")
        page.wait_for_function(
            "document.querySelector('#page-root').dataset.analysisFetchState === 'idle'"
        )
        publication["mode"] = "transition"
        page.clock.fast_forward(61000)
        expect(badge).to_have_attribute("data-mode", "transition")
        browser.close()


def test_calendar_publication_updates_preserve_view_and_stop_on_navigation():
    now = datetime.now(UTC)
    rows = [
        {
            "event_id": "automatic-cpi",
            "event_key": "us_cpi",
            "title": "原有排期",
            "scheduled_at": (now + timedelta(days=2)).isoformat(),
            "status": "scheduled",
        }
    ]
    reads = []

    def respond(route):
        if "/macro/calendar" in route.request.url:
            reads.append(route.request.url)
            route.fulfill(json=rows)
        else:
            fixture_api(route)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.clock.install()
        page.route("**/api/v1/**", respond)
        page.goto(BASE_URL + "/macro-calendar-page")
        expect(page.locator("#macro-calendar-detail")).to_contain_text("原有排期")
        page.get_by_role("button", name="展开日历", exact=True).click()
        page.locator('[data-macro-records="all"]').click()
        rows[0]["title"] = "自动发布的新排期"
        page.clock.fast_forward(61000)
        expect(page.locator("#macro-calendar-detail")).to_contain_text("自动发布的新排期")
        expect(page.locator('[data-macro-records="all"]')).to_have_attribute("aria-pressed", "true")
        expect(page.get_by_role("button", name="收起日历", exact=True)).to_be_visible()
        page.locator('a[href="/monitoring-page"]').first.evaluate("el=>el.click()")
        expect(page.locator(".macro-home-page")).to_be_visible()
        # The home has its own calendar read. Returning to a static page proves
        # the exited calendar's timer cannot keep fetching in the background.
        page.goto(BASE_URL + "/knowledge-page")
        expect(page.locator(".knowledge-sections")).to_be_visible()
        page.wait_for_timeout(700)
        before = len(reads)
        page.clock.fast_forward(180000)
        page.wait_for_timeout(200)
        assert len(reads) == before
        browser.close()
