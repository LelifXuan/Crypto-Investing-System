"""Browser plugin not available: exercise the reference page with owned Playwright.

Flow: retired preference -> indicator cards -> switch ETH -> refresh.
Fixtures verify scoped OBV/CCI explanations.
"""

import os
from pathlib import Path

import pytest
from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_analysis_workbench import analysis_payload, capture_errors
from test_command_palette_browser_contract import fixture_api
from test_workbench_browser_contract import BASE_URL


@pytest.mark.parametrize("viewport", [(2560, 1440), (2560, 1600), (390, 844)])
def test_obv_cci_visible_scope_switch_missing_and_extreme_readings(viewport):
    payload = analysis_payload()
    n = len(payload["candles"])
    payload["secondary_indicator_series"].update(
        obv=[str(-i) for i in range(n)], cci_20=["-250"] * n
    )
    requests = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": viewport[0], "height": viewport[1]})

        def api(route):
            if "/analysis/bundle" in route.request.url:
                requests.append(route.request.url)
                route.fulfill(json=payload)
            else:
                fixture_api(route)

        page.route("**/api/v1/**", api)
        errors = capture_errors(page)
        page.add_init_script("localStorage.setItem('terminal.instrument_id', 'bnb-usdt-perp')")
        response = page.goto(
            f"{BASE_URL}/indicators-page?instrument=bnb-usdt-perp", wait_until="domcontentloaded"
        )
        assert response.status == 200
        obv = page.locator('[data-workbench-id="analysis:obv"]')
        cci = page.locator('[data-workbench-id="analysis:cci"]')
        expect(obv).to_contain_text("价格上涨、OBV下降，量价分歧")
        expect(cci).to_contain_text("负向偏离较大")
        expect(cci).not_to_contain_text("超跌修复")
        obv_viz = obv.locator(".signal-viz--obv")
        cci_viz = cci.locator(".signal-viz--cci")
        expect(obv_viz).to_have_attribute("data-viz-points", "24")
        expect(obv_viz).to_have_attribute("data-viz-latest", "-239")
        expect(obv_viz.locator("svg path.viz-line")).to_have_count(1)
        expect(cci_viz).to_have_attribute("data-viz-points", "24")
        expect(cci_viz).to_have_attribute("data-viz-latest", "-250")
        expect(cci_viz.locator("svg path.viz-line")).to_have_count(1)
        expect(cci_viz.locator("svg .viz-zero")).to_have_count(1)
        expect(page.locator("#page-root")).to_have_attribute("data-analysis-fetch-state", "idle")
        expect(page.locator('[data-instrument-id="bnb-usdt-perp"]')).to_have_count(0)
        assert any("btc-usdt-perp" in url for url in requests)
        assert all("bnb-usdt-perp" not in url for url in requests)
        page.locator('[data-instrument-id="eth-usdt-perp"]').click()
        expect(obv).to_contain_text("量价分歧")
        expect(page.locator("#page-root")).to_have_attribute("data-analysis-fetch-state", "idle")
        assert any("eth-usdt-perp" in url for url in requests)
        directory = os.getenv("REFERENCE_SCREENSHOT_DIR")
        if directory:
            root = Path(directory)
            root.mkdir(parents=True, exist_ok=True)
            page.screenshot(
                path=str(root / f"obv-cci-eth-{viewport[0]}x{viewport[1]}.png"), full_page=True
            )

        # No generic neutral is substituted for unavailable input.
        payload["secondary_indicator_series"].update(obv=[None] * n, cci_20=[None] * n)
        wake_reader(page)
        expect(obv.locator(".signal-number")).to_have_text("—")
        expect(cci.locator(".signal-number")).to_have_text("—")
        expect(obv.locator(".signal-viz--obv")).to_have_count(0)
        expect(cci.locator(".signal-viz--cci")).to_have_count(0)
        expect(page.locator("#page-root")).to_have_attribute("data-analysis-fetch-state", "idle")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if directory:
            page.screenshot(
                path=str(root / f"obv-cci-missing-{viewport[0]}x{viewport[1]}.png"), full_page=True
            )
        assert not errors, errors
        browser.close()
