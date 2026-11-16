"""The visible ETF chart axis must include the newest observation."""

from datetime import date, timedelta
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api
from test_reference_density_browser import density_payload
from test_workbench_browser_contract import BASE_URL


@pytest.mark.parametrize("count", [1, 2, 340])
def test_latest_etf_curve_date_is_visible_on_axis_after_resize(count):
    last = date(2026, 11, 3)
    labels = [(last - timedelta(days=7 * (count - i - 1))).isoformat() for i in range(count)]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def respond(route):
            path = urlsplit(route.request.url).path
            payload = density_payload(path)
            if path == "/api/v1/ashare-etf/simulation":
                payload["weeks"] = labels
                payload["weekly_series"] = [
                    {
                        "cost_value": 10000 + i,
                        "total_value": 10200 + i,
                        "lump_sum_value": 10100 + i,
                    }
                    for i in range(count)
                ]
            if payload is None:
                fixture_api(route)
            else:
                route.fulfill(json=payload)

        page.route("**/api/v1/**", respond)
        response = page.goto(BASE_URL + "/ashare-etf-page")
        assert response and response.status == 200
        expect(page.locator("#etf-equity-canvas")).to_be_visible()

        def axis():
            return page.evaluate("""() => {
                const chart = window.Chart.getChart(document.querySelector('#etf-equity-canvas'));
                if (!chart) return null;
                return {ticks: chart.scales.x.ticks.map(t => ({value: t.value, label: t.label})),
                        labels: chart.data.labels, width: chart.width};
            }""")

        page.wait_for_function(
            "window.Chart?.getChart(document.querySelector('#etf-equity-canvas'))"
        )
        for width, height in [(2560, 1440), (1280, 800)]:
            page.set_viewport_size({"width": width, "height": height})
            page.wait_for_timeout(300)
            result = axis()
            assert result["labels"] == labels
            assert result["ticks"][-1]["label"] == labels[-1]
            assert result["ticks"][-1]["value"] == count - 1
            assert len(result["ticks"]) <= min(count, 10)
            assert len({tick["value"] for tick in result["ticks"]}) == len(result["ticks"])
        assert errors == []
        browser.close()
