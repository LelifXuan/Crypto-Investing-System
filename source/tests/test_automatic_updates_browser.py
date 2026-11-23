"""Browser plugin not available: data maintenance never requires user controls."""

import os
import re
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright
from test_analysis_workbench import install_fixture
from test_command_palette_browser_contract import fixture_api
from test_structure_workbench import install_structure_fixture
from test_workbench_browser_contract import BASE_URL

CASES = [
    # P10 退役（2026-11-18 对齐）：/macro-calendar-page、/monitoring-page、
    # /research-page、/strategy-page、/gold-allocation-page、/ashare-etf-page 均已
    # 307 到 /crypto、/traditional 或 /context，其"独立页自动重读"前提不再成立；
    # 替代面的自动重读由 trading-workspace 自身轮询测试覆盖。
    ("/indicators-page", "/analysis/bundle", ".analysis-chart-grid"),
    ("/structure-page", "/structure/tab/bundle", ".structure-page"),
    ("/btc-derivatives-page", "/btc-derivatives/dashboard", ".btc-derivatives-page"),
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
