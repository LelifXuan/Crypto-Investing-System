"""Coordinate controls redraw the same evidence without fetching or changing Fib."""

import json
from urllib.parse import unquote, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research
from test_workbench_browser_contract import BASE_URL


def install_axis_fixture(page, *, nonpositive=False):
    state = {"with_fib": True, "history_count": 720}
    install_research(page, state)
    for chart in state["price_charts"].values():
        # Deliberate geometry stress fixture, not a published market signal.
        for point in chart["points"]:
            point["ema"]["576"], point["ema"]["676"] = "10", "12"
        if nonpositive:
            chart["points"][0]["ema"]["576"] = "0"
    requests = []

    def chart_route(route):
        requests.append(route.request.url)
        sid = unquote(urlsplit(route.request.url).path.split("/")[-2])
        route.fulfill(json=state["price_charts"][sid])

    page.route("**/api/v1/research/snapshots/**/chart**", chart_route)
    return requests


@pytest.mark.parametrize("height,width", [(1440, 2560), (1600, 2560), (844, 390)])
def test_scale_and_range_preserve_evidence_focus_and_preference(height, width):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        requests = install_axis_fixture(page)
        page.goto(f"{BASE_URL}/research-page")
        canvas = page.locator("#research-candle-chart")
        expect(canvas).to_have_attribute("data-chart-range", "price")
        before = canvas.get_attribute("data-input-hash")
        fib = page.locator(".research-fib-prices").inner_text()
        count = len(requests)
        focus_min = float(canvas.get_attribute("data-price-min"))
        page.get_by_role("button", name="全部指标", exact=True).click()
        expect(canvas).to_have_attribute("data-chart-range", "indicators")
        assert float(canvas.get_attribute("data-price-min")) < focus_min
        page.get_by_role("button", name="对数", exact=True).click()
        expect(canvas).to_have_attribute("data-price-scale", "log")
        assert page.get_by_role("button", name="对数", exact=True).evaluate(
            "e=>e===document.activeElement"
        )
        page.get_by_role("button", name="价格聚焦", exact=True).click()
        expect(canvas).to_have_attribute("data-chart-range", "price")
        expect(page.locator("#research-chart-scale-note")).to_contain_text("超出当前视野")
        assert canvas.get_attribute("data-input-hash") == before
        assert page.locator(".research-fib-prices").inner_text() == fib
        assert len(requests) == count
        layout = json.loads(canvas.get_attribute("data-label-layout"))
        assert all(b["y"] > a["y"] for a, b in zip(layout, layout[1:], strict=False))
        page.reload()
        expect(canvas).to_have_attribute("data-price-scale", "log")
        expect(canvas).to_have_attribute("data-chart-range", "price")
        page.locator('[data-timeframe="1d"]').click()
        expect(canvas).to_have_attribute("data-price-scale", "log")
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        assert not errors
        browser.close()


def test_storage_denied_and_nonpositive_ema_are_explicit_and_safe():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.add_init_script(
            "Storage.prototype.getItem=Storage.prototype.setItem=()=>{throw new Error('blocked')}"
        )
        install_axis_fixture(page, nonpositive=True)
        page.goto(f"{BASE_URL}/research-page")
        expect(page.locator("#research-candle-chart")).to_have_attribute(
            "data-price-scale", "linear"
        )
        page.get_by_role("button", name="对数", exact=True).click()
        expect(page.locator("#research-chart-scale-note")).to_contain_text("含非正价格")
        expect(page.locator("#research-candle-chart")).to_have_attribute(
            "data-price-scale", "linear"
        )
        browser.close()
