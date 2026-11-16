"""Default modules render dynamic roles; intercepted data are synthetic UI cases.

Browser plugin not available; use the repository's owned Playwright backend.
Real REST capture is covered separately, rather than claimed from this fixture.
"""

import os
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research
from test_research_readings_browser import install_capture, open_saved_reading, worker_tracker
from test_workbench_browser_contract import BASE_URL


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_default_dynamic_roles_capture_and_replay(width, height):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport=dict(width=width, height=height))
        data = {"history_count": 200, "descending_four": True}
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        install_research(page, data)
        install_capture(page, data)
        worker_tracker(page)
        response = page.goto(f"{BASE_URL}/research-page", wait_until="domcontentloaded")
        assert response.status == 200
        expect(page.locator(".research-context-main")).to_have_attribute(
            "data-reading-version",
            "research-reading-v27",
        )
        expect(page.locator(".research-context-main h2")).to_have_text(
            "日线多头主线，4H回调；主多辅空",
        )
        for tf, role in (("1w", "unknown"), ("1d", "primary"), ("4h", "countertrend")):
            expect(page.locator(f'[data-research-horizon="{tf}"]')).to_have_attribute(
                "data-horizon-role",
                role,
            )
        expect(page.locator('[data-research-horizon="4h"]')).to_contain_text("逆主线回调 · 偏空")
        matrix = page.locator('[data-research-asset="BTC"]')
        expect(matrix).to_contain_text("日线 EMA 多头排列，VEGAS — · VEGAS周期不足")
        expect(matrix).to_contain_text("4H EMA 空头排列，VEGAS — · VEGAS周期不足")
        expect(page.locator(".research-workbench")).not_to_contain_text("周线主线 · 日线波段")
        page.wait_for_function(
            "document.querySelector('#research-candle-chart')?.dataset.snapshotId"
        )
        target = Path(os.getenv("RESEARCH_SCREENSHOT_DIR", "tests/screenshots"))
        target.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(target / f"dynamic-current-{width}x{height}.png"), full_page=True)
        page.get_by_role("button", name="判断留档", exact=True).click()
        page.get_by_role("button", name="保存当前判断", exact=True).click()
        open_saved_reading(page)
        context = data["posts"][0]["output"]["horizonContext"]
        assert context["primaryTimeframe"] == "1d" and context["tacticalTimeframe"] == "4h"
        assert context["primarySide"] == "long" and context["tacticalSide"] == "short"
        page.get_by_role("button", name="按留档规则离线重算", exact=True).click()
        expect(page.locator("[data-reading-verification]")).to_contain_text("重算一致")
        assert page.evaluate("window.readingWorkers") == 0
        page.locator(".research-reading-capture details summary").click()
        page.screenshot(path=str(target / f"dynamic-saved-{width}x{height}.png"), full_page=True)
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        assert not errors
        browser.close()
