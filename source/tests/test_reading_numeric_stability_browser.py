"""Synthetic readouts retain alignment, exact display text and DOM identity."""

from copy import deepcopy
from urllib.parse import unquote, urlsplit

import pytest
from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_macro_home_browser import install_home, macro
from test_research_browser import install_research
from test_workbench_browser_contract import BASE_URL


@pytest.mark.parametrize("width,height", [(2560, 1440), (1280, 800)])
def test_home_numeric_refresh_keeps_units_and_missing_values_distinct(width, height):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(
            viewport={"width": width, "height": height}, reduced_motion="reduce"
        )
        versions = []
        for value in ["999.99", "1000", "-1.25", "0", None]:
            version = deepcopy(macro())
            version["layers"][0]["indicators"][0]["value_num"] = value
            versions.append(version)
        state = {"macro_versions": versions}
        install_home(page, state)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{BASE_URL}/monitoring-page")
        reading = page.locator('[data-macro-key="effr"]').first
        number = reading.locator(".reading-number")
        unit = reading.locator(".reading-unit")
        expect(number).to_have_text("999.99")
        page.evaluate("document.fonts.ready")
        positions = []
        for index, expected in enumerate(["999.99", "1,000", "-1.25", "0", "—"]):
            if index:
                wake_reader(page)
            expect(number).to_have_text(expected)
            expect(page.locator("#monitoring-refresh")).to_have_count(0)
            if index < 4:
                expect(unit).to_have_text("%")
                positions.append(unit.bounding_box()["x"])
            else:
                expect(unit).to_have_count(0)
                expect(reading).to_contain_text("尚无有效观测")
        assert max(positions) - min(positions) <= 1
        assert "尚无有效观测" not in page.locator('[data-macro-key="dxy"]').first.inner_text()
        assert not any(
            endpoint in url
            for url in state["requests"]
            for endpoint in [
                # P1-2 (2026-11-16)：跨页核验摘要改为本页读取 /monitoring/dashboard
                # （本页自身契约）；仍禁止强制刷新与其他页 bundle。
                "/monitoring/dashboard/refresh",
                "/strategy/unified",
                "/analysis/",
                "/structure/",
            ]
        )
        assert not errors
        browser.close()


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (1280, 800)])
def test_cursor_readout_preserves_nodes_and_neighbour_positions(width, height):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(
            viewport={"width": width, "height": height}, reduced_motion="reduce"
        )
        state = {}
        install_research(page, state)
        for chart in state["price_charts"].values():
            for point, close in zip(chart["points"][:2], ["999.99", "1000"], strict=True):
                point["candle"].update(open=close, high="1001", low="998", close=close)
        page.route(
            "**/api/v1/research/snapshots/**/chart**",
            lambda route: route.fulfill(
                json=state["price_charts"][unquote(urlsplit(route.request.url).path.split("/")[-2])]
            ),
        )
        page.goto(f"{BASE_URL}/research-page")
        canvas = page.locator("#research-candle-chart")
        expect(page.locator('[data-reading-field="close"]')).to_be_visible()
        canvas.focus()
        page.keyboard.press("Home")
        expect(page.locator('[data-reading-field="close"]')).to_have_text("999.99")
        page.evaluate("document.fonts.ready")
        position = """el => {
          const box=el.getBoundingClientRect();
          const parent=el.closest('#research-chart-readout').getBoundingClientRect();
          return {x:box.x-parent.x,y:box.y-parent.y};
        }"""
        before = page.locator('[data-reading-field="high"]').evaluate(position)
        page.evaluate("""() => {
          window.numericNode = document.querySelector('[data-reading-field="close"]');
          window.numericCanvas = document.querySelector('#research-candle-chart');
        }""")
        requests = len([url for url in state["requests"] if "/chart" in url])
        for _ in range(20):
            page.keyboard.press("ArrowRight")
            expect(page.locator('[data-reading-field="close"]')).to_have_text("1,000")
            after = page.locator('[data-reading-field="high"]').evaluate(position)
            assert abs(before["x"] - after["x"]) <= 1
            assert abs(before["y"] - after["y"]) <= 1
            page.keyboard.press("ArrowLeft")
            expect(page.locator('[data-reading-field="close"]')).to_have_text("999.99")
        assert page.evaluate(
            "window.numericNode === document.querySelector('[data-reading-field=close]')"
        )
        assert page.evaluate(
            "window.numericCanvas === document.querySelector('#research-candle-chart')"
        )
        expect(canvas).to_be_focused()
        assert len([url for url in state["requests"] if "/chart" in url]) == requests
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        browser.close()
