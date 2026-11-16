"""The flow under test: research -> joint flow -> details -> market change.

Browser plugin not available; use the repository's isolated Playwright backend.
"""

import os
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research, open_research_evidence
from test_research_flow import flow_fixture
from test_workbench_browser_contract import BASE_URL


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_joint_flow_is_visible_detailed_and_does_not_leak_across_assets(width, height):
    def supplement(payload):
        if payload["series"]["asset"] == "BTC":
            payload["flow"] = flow_fixture(payload["price"]["to_close_ms"], payload["as_of"])
        return payload

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        install_research(page, {"observation_transform": supplement})
        response = page.goto(f"{BASE_URL}/research-page", wait_until="domcontentloaded")
        assert response.status == 200 and "Market Research Terminal" in page.title()
        flow = page.locator("[data-flow-reading]")
        expect(flow).to_contain_text("现货 CVD 上升，合约 CVD 上升，永续 OI 币数量下降")
        expect(flow).to_contain_text("与空头回补参与上涨的解释一致")
        expect(flow).not_to_contain_text("research:fixture-flow")
        open_research_evidence(page)
        page.get_by_role("button", name="展开资金与供需原值", exact=True).click()
        expect(page.locator("[data-flow-values]")).to_contain_text("起点 OI")
        expect(page.locator("[data-flow-values]")).to_contain_text("110 BTC")
        page.get_by_role("button", name="展开判断依据", exact=True).click()
        expect(page.locator('[data-reason="window_flow"]')).to_contain_text(
            "CVD为本窗主动买额减主动卖额"
        )
        page.locator('[data-timeframe="1d"]').click()
        expect(page.locator(".research-chart-head h2")).to_have_text("BTC · 日线")
        expect(flow).to_contain_text("同一 4H")
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        assert not page.locator("vite-error-overlay,nextjs-portal").count()
        out = Path(os.getenv("RESEARCH_SCREENSHOT_DIR", "../reports/research-flow-browser"))
        out.mkdir(parents=True, exist_ok=True)
        page.evaluate("window.scrollTo({top:0,left:0,behavior:'instant'})")
        page.screenshot(path=str(out / f"flow-{width}x{height}.png"), full_page=True)
        page.locator('[data-research-asset="ETH"]').click()
        expect(page.locator(".research-chart-head h2")).to_have_text("ETH · 日线")
        expect(page.locator("[data-flow-reading]")).to_have_count(0)
        expect(page.locator("[data-flow-values]")).to_have_count(0)
        assert not errors
        browser.close()
