"""Research -> joint situation -> evidence -> frozen replay -> asset switch.

Browser plugin not available; use the project's owned Playwright backend.
"""

import os
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research
from test_research_flow import flow_fixture
from test_research_readings_browser import install_capture, open_saved_reading
from test_workbench_browser_contract import BASE_URL


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_joint_situation_facts_replay_and_asset_isolation(width, height):
    def supplement(payload):
        if payload["series"]["asset"] == "BTC":
            payload["flow"] = flow_fixture(payload["price"]["to_close_ms"], payload["as_of"])
        return payload

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        data = {"history_count": 1000, "observation_transform": supplement}
        install_research(page, data)
        install_capture(page, data)
        response = page.goto(f"{BASE_URL}/research-page", wait_until="domcontentloaded")
        assert response.status == 200
        expect(page.locator("[data-flow-reading]")).to_contain_text("空头回补")
        expect(page.locator("[data-reading-version]")).to_have_attribute(
            "data-reading-version", "research-reading-v27"
        )
        page.get_by_role("button", name="展开判断依据", exact=True).click()
        reason = page.locator('[data-reason="market_situation"]')
        expect(reason).to_be_visible()
        expect(reason).to_contain_text("回补")
        expect(reason).not_to_contain_text("research:fixture-flow")
        page.get_by_role("button", name="判断留档", exact=True).click()
        page.get_by_role("button", name="保存当前判断", exact=True).click()
        open_saved_reading(page)
        expect(page.locator(".research-reading-capture")).to_be_visible()
        captured = data["posts"][0]["output"]
        assert captured["situation"]["groups"]["flow"]["participation"] == (
            "short_covering_candidate"
        )
        assert any("回补" in text for text in captured["situation"]["alternatives"])
        page.get_by_role("button", name="按留档规则离线重算", exact=True).click()
        expect(page.locator("[data-reading-verification]")).to_contain_text("重算一致")
        page.locator(".research-reading-capture details summary").click()
        output = Path(os.getenv("RESEARCH_SCREENSHOT_DIR", "../reports/research-situations"))
        output.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(output / f"situation-{width}x{height}.png"), full_page=True)
        page.get_by_role("button", name="返回当前研究", exact=True).click()
        page.locator('[data-research-asset="ETH"]').click()
        expect(page.locator(".research-chart-head h2")).to_have_text("ETH · 4H")
        expect(page.locator("#research-context")).not_to_contain_text("回补")
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        assert not errors
        browser.close()
