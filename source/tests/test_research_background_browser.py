"""Joint daily-report/event scenarios, frozen replay and asset isolation.

Price/ETF/flow values are synthetic. The event scenario uses the packaged
official schedule at a fixed future cutoff, not a claim about today's market.
Browser plugin not available; use the owned Playwright backend.
"""

import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research
from test_research_calendar import calendar
from test_research_flow import flow_fixture
from test_research_readings_browser import install_capture, open_saved_reading
from test_workbench_browser_contract import BASE_URL


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
@pytest.mark.parametrize("scenario", ["etf", "event"])
def test_background_enters_main_conflict_or_next_check_and_replays(
    width, height, scenario, monkeypatch
):
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            # ETF-only expectations require a cutoff outside the FOMC window;
            # the separate event scenario deliberately sits before payrolls.
            value = (
                datetime(2026, 11, 6, 13, tzinfo=UTC)
                if scenario == "event"
                else datetime(2026, 10, 26, 12, tzinfo=UTC)
            )
            return value.astimezone(tz) if tz else value.replace(tzinfo=None)

    monkeypatch.setattr("test_research_browser.datetime", FixedDateTime)

    def supplement(payload):
        if payload["series"]["asset"] == "BTC":
            flow = flow_fixture(payload["price"]["to_close_ms"], payload["as_of"])
            if scenario == "event":
                flow["record"]["fact"]["values"]["swap_buy_usd"] = "90"
                flow["swap_delta_usd"] = "-10"
            payload["flow"] = flow
        return payload

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        data = {"history_count": 1000, "observation_transform": supplement}
        install_research(page, data)
        install_capture(page, data)
        stamp = data["price_markets"]["SPOT"]["generated_at"]
        page.route(
            "**/api/v1/research/calendar?**",
            lambda route: route.fulfill(
                json=calendar(datetime.fromisoformat(stamp)).model_dump(mode="json")
            ),
        )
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
                                "fact_id": "fixture-background-etf",
                                "fact": {
                                    "asset": "BTC",
                                    "source": "coinglass",
                                    "metric": "etf_net_flow_daily",
                                    "unit": "USD",
                                    "metadata": {"scope": "provider_etf_roster"},
                                    "event_time": stamp,
                                    "available_at": stamp,
                                    "values": {"net_flow_usd": "-12345"},
                                },
                            },
                        }
                    ],
                }
            ),
        )
        response = page.goto(f"{BASE_URL}/research-page", wait_until="domcontentloaded")
        assert response.status == 200
        expect(page.locator("[data-flow-reading]")).to_contain_text("同一 4H")
        if scenario == "etf":
            expect(page.locator(".research-context-main")).to_contain_text("ETF报告日资金方向")
        else:
            expect(page.locator(".research-context-next")).to_contain_text("美国非农")
            expect(page.locator(".research-context-next")).to_contain_text("原条件")
        expect(page.locator("#research-reasoning-body")).to_be_hidden()
        page.get_by_role("button", name="展开判断依据", exact=True).click()
        expect(page.locator('[data-reason="market_situation"]')).to_contain_text("不是同一4H资金流")
        page.get_by_role("button", name="判断留档", exact=True).click()
        page.get_by_role("button", name="保存当前判断", exact=True).click()
        open_saved_reading(page)
        expect(page.locator(".research-reading-capture")).to_be_visible()
        result = data["posts"][0]["output"]["situation"]
        assert result["groups"]["background"]["etf"]["state"] == "outflow_report"
        assert result["nextCheck"]["kind"] == ("event" if scenario == "event" else "structure")
        page.get_by_role("button", name="按留档规则离线重算", exact=True).click()
        expect(page.locator("[data-reading-verification]")).to_contain_text("重算一致")
        page.locator(".research-reading-capture details summary").click()
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        output = Path(os.getenv("RESEARCH_SCREENSHOT_DIR", "../reports/research-background"))
        output.mkdir(parents=True, exist_ok=True)
        page.screenshot(
            path=str(output / f"background-{scenario}-{width}x{height}.png"), full_page=True
        )
        page.get_by_role("button", name="返回当前研究", exact=True).click()
        page.locator('[data-research-asset="ETH"]').click()
        expect(page.locator(".research-chart-head h2")).to_have_text("ETH · 4H")
        expect(page.locator(".research-context-main")).not_to_contain_text("ETF报告日资金方向")
        assert not errors
        browser.close()
