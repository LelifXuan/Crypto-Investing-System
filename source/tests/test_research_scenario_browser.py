"""Full scenario rendering/replay; synthetic facts, real pure reader.

Browser plugin not available: use the owned project Playwright backend.
Canonical server capture is independently covered by scenario transition tests.
"""

import asyncio
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research
from test_research_publication import publisher as publisher
from test_research_readings_browser import install_capture, open_saved_reading
from test_research_scenario_transitions import scenario_request
from test_workbench_browser_contract import BASE_URL


def scenario_ui(inputs, histories, width, height):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        errors, requests = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("request", lambda r: requests.append(r.url))
        data = {"history_count": 1000}
        install_research(page, data)
        market = data["price_markets"]["SPOT"]
        market["generated_at"] = inputs["data"]["generated_at"]
        market["prices"] = inputs["data"]["prices"] + [
            p for p in market["prices"] if p["series"]["asset"] != "BTC"
        ]
        for view in inputs["data"]["prices"]:
            sid = view["snapshot"]["snapshot_id"]
            data["price_snapshots"][sid] = view["snapshot"]
            data["price_histories"][sid] = histories[sid]
        data["observation_transform"] = lambda payload: (
            inputs["observations"]
            if payload["series"]["asset"] == "BTC" and payload["series"]["product"] == "SPOT"
            else payload
        )
        page.route(
            "**/api/v1/research/coinglass/BTC*",
            lambda route: route.fulfill(json=inputs["coinglass"]),
        )
        install_capture(page, data)
        response = page.goto(BASE_URL + "/research-page", wait_until="domcontentloaded")
        assert response.status == 200 and page.title()
        delta = page.locator("[data-scenario-change]")
        expect(delta).to_be_visible()
        expect(delta).to_contain_text("日度ETF报告方向改变")
        expect(page.locator("[data-condition-change]")).to_have_count(0)
        expect(delta).not_to_contain_text("research-")
        assert any(
            parse_qs(urlsplit(url).query).get("include_historical") == ["true"]
            for url in requests
            if "/observations/BTC" in url
        )
        assert any(
            parse_qs(urlsplit(url).query).get("as_of") == [market["generated_at"]]
            for url in requests
            if "/coinglass/BTC" in url
        )
        page.get_by_role("button", name="展开判断依据", exact=True).click()
        reason = page.locator('[data-reason="scenario_change"]')
        expect(reason).to_contain_text("同规则历史输入重算")
        expect(reason).not_to_contain_text("自动允许入场")
        expect(page.locator("#research-context")).not_to_contain_text("胜率提高")
        expect(reason).to_contain_text("日度ETF")
        page.get_by_role("button", name="判断留档", exact=True).click()
        page.get_by_role("button", name="保存当前判断", exact=True).click()
        open_saved_reading(page)
        expect(page.locator(".research-reading-capture")).to_be_visible()
        first = data["posts"][-1]["output"]["scenarioChanges"]
        assert first["version"] == "research-scenario-transition-v1"
        assert first["scope"] == "same_rules_known_inputs_not_saved_decision"
        assert "自动允许入场" in first["summary"]  # raw audit output stays exact
        page.get_by_role("button", name="按留档规则离线重算", exact=True).click()
        expect(page.locator("[data-reading-verification]")).to_contain_text("重算一致")
        page.locator(".research-reading-capture details summary").click()
        expect(
            page.locator('.research-reading-capture [data-reason="scenario_change"]')
        ).to_be_visible()
        folder = Path(os.environ["RESEARCH_SCREENSHOT_DIR"])
        folder.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(folder / f"scenario-{width}x{height}.png"), full_page=True)
        page.get_by_role("button", name="返回当前研究", exact=True).click()
        page.locator('[data-chart-limit="480"]').click()
        page.locator('[data-timeframe="1d"]').click()
        expect(page.locator(".research-chart-head h2")).to_have_text("BTC · 日线")
        expect(delta).to_contain_text("日度ETF报告方向改变")
        page.get_by_role("button", name="判断留档", exact=True).click()
        page.get_by_role("button", name="保存当前判断", exact=True).click()
        open_saved_reading(page)
        expect(page.locator("[data-reading-status]")).to_contain_text("已读取当时留档")
        assert data["posts"][-1]["output"]["scenarioChanges"] == first
        page.get_by_role("button", name="返回当前研究", exact=True).click()
        page.locator('[data-research-asset="ETH"]').click()
        expect(page.locator(".research-chart-head h2")).to_have_text("ETH · 日线")
        expect(delta).to_have_count(0)
        page.locator('[data-research-asset="BTC"]').click()
        expect(delta).to_be_visible()
        page.locator('[data-product="SWAP"]').click()
        expect(page.locator(".research-source-line")).to_contain_text("SWAP")
        expect(delta).to_have_count(0)
        assert not errors
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        browser.close()


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
async def test_complete_scenario_line_replays_and_survives_chart_preferences(
    publisher, width, height
):
    request, _, _ = await scenario_request(publisher)
    histories = {
        p["snapshot"]["snapshot_id"]: await publisher.history(
            await publisher.snapshot(p["snapshot"]["snapshot_id"])
        )
        for p in request.inputs["data"]["prices"]
    }
    await asyncio.to_thread(scenario_ui, request.inputs, histories, width, height)
