"""Browser proof of a single reading, not synthetic production market data."""

import os
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research, open_research_evidence
from test_workbench_browser_contract import BASE_URL


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_daily_bull_four_hour_bear_reading_and_evidence_chain(width, height):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        state = {"history_count": 4800, "descending_four": True}
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        install_research(page, state)
        now = state["price_markets"]["SPOT"]["generated_at"]
        page.route(
            "**/api/v1/research/coinglass/BTC*",
            lambda route: route.fulfill(
                json={
                    "asset": "BTC",
                    "sources": [
                        {
                            "metric": "etf",
                            "status": "ready",
                            "record": {
                                "fact_id": "fixture-etf-reading",
                                "fact": {
                                    "asset": "BTC",
                                    "source": "coinglass",
                                    "metric": "etf_net_flow_daily",
                                    "unit": "USD",
                                    "metadata": {"scope": "provider_etf_roster"},
                                    "event_time": now,
                                    "available_at": now,
                                    "values": {"net_flow_usd": "-1234567.89"},
                                },
                            },
                        }
                    ],
                }
            ),
        )
        response = page.goto(f"{BASE_URL}/research-page", wait_until="domcontentloaded")
        assert response.status == 200
        assert "研究" in page.title()
        reading = page.locator("[data-reading-regime]")
        expect(reading).to_have_attribute("data-reading-regime", "countertrend")
        expect(reading.locator("h2")).to_have_text("周线多头主线，4H回调；主多辅空")
        four = page.locator('[data-research-horizon="4h"]')
        expect(four).to_contain_text("逆主线回调 · 偏空")
        expect(four).to_have_attribute("data-horizon-role", "countertrend")
        expect(page.locator('[data-research-horizon="1d"]')).to_have_attribute(
            "data-horizon-role", "aligned"
        )
        expect(four).to_contain_text("不看多")
        expect(four).to_have_attribute("data-horizon-blocked", "false")
        expect(page.locator('[data-research-horizon="1w"]')).to_have_attribute(
            "data-horizon-role", "primary"
        )
        expect(page.locator(".research-context-next")).to_be_visible()
        expect(page.locator(".research-funding-takeaway")).to_contain_text("报告净流出")
        expect(page.locator("#research-reasoning-body")).to_be_hidden()
        page.get_by_role("button", name="展开判断依据", exact=True).click()
        expect(page.locator("#research-reasoning-body")).to_be_visible()
        expect(page.locator('[data-reason="aux_etf"]')).to_contain_text("不确认 4H 入场")
        expect(page.locator('[data-reason="aux_etf"]')).not_to_contain_text("fixture-etf-reading")
        expect(page.locator("#research-reasoning-body")).not_to_contain_text("research-reading-v27")
        expect(reading).to_have_attribute("data-reading-version", "research-reading-v27")
        expect(page.locator(".research-reading-clock")).to_contain_text("UTC")
        assert "research-price:" not in page.locator("#research-reasoning-body").inner_text()
        open_research_evidence(page)
        page.get_by_role("button", name="展开资金与供需原值", exact=True).click()
        expect(page.locator("#research-fundingDetails-body")).to_contain_text("-123.46万")
        page.get_by_role("button", name="查看证据覆盖", exact=True).click()
        expect(page.locator("#research-coverage-body")).to_be_visible()
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        assert page.locator("vite-error-overlay,nextjs-portal").count() == 0
        chart = page.locator("#research-candle-chart").bounding_box()
        if width == 2560:
            assert chart["width"] > 1700 and chart["height"] >= height * 0.65
        output = Path(os.getenv("RESEARCH_SCREENSHOT_DIR", "../reports/research-reading-browser"))
        output.mkdir(parents=True, exist_ok=True)
        page.evaluate("window.scrollTo({top:0,left:0,behavior:'instant'})")
        page.screenshot(path=str(output / f"reading-{width}x{height}.png"), full_page=True)
        page.get_by_role("button", name="收起判断依据", exact=True).click()
        expect(page.locator("#research-reasoning-body")).to_be_hidden()
        for asset in ("HYPE", "ETH", "OKB", "BTC", "ETH"):
            page.locator(f'[data-research-asset="{asset}"]').click()
        expect(page.locator(".research-chart-head h2")).to_have_text("ETH · 4H")
        expect(page.locator("#research-context")).not_to_contain_text("fixture-etf-reading")
        expect(page.locator(".research-funding-takeaway")).not_to_contain_text("净流出")
        page.locator('[data-product="SWAP"]').click()
        expect(page.locator(".research-source-line")).to_contain_text("SWAP")
        expect(reading).to_have_attribute("data-reading-regime", "countertrend")
        page.locator('[data-timeframe="1d"]').click()
        expect(page.locator(".research-chart-head h2")).to_have_text("ETH · 日线")
        expect(reading).to_have_attribute("data-reading-regime", "countertrend")
        assert not errors
        browser.close()
