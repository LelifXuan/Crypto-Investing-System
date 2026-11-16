"""v15 momentum UI, eight-module replay and display/market isolation.

Browser plugin not available: project Playwright + an owned isolated backend.
Synthetic route capture is UI proof; canonical captures are tested separately.
"""

import asyncio
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research
from test_research_momentum_capture import momentum_request
from test_research_publication import publisher as publisher
from test_research_readings_browser import install_capture, open_saved_reading, worker_tracker
from test_workbench_browser_contract import BASE_URL


def verify_momentum_ui(inputs, histories, width, height, *, bad=False):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        errors, queries = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on(
            "request",
            lambda r: (
                queries.append(parse_qs(urlsplit(r.url).query))
                if "/observations/BTC" in r.url
                else None
            ),
        )
        data = {"history_count": 1000}
        install_research(page, data)
        market = data["price_markets"]["SPOT"]
        market["generated_at"] = inputs["data"]["generated_at"]
        market["prices"] = inputs["data"]["prices"] + [
            view for view in market["prices"] if view["series"]["asset"] != "BTC"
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
        if bad:
            inputs["observations"]["momentum"]["four_hour"]["input_hash"] = "f" * 64
        install_capture(page, data)
        worker_tracker(page)
        response = page.goto(BASE_URL + "/research-page", wait_until="domcontentloaded")
        assert response.status == 200 and page.title()
        expect(page.locator(".research-chart-head h2")).to_have_text("BTC · 4H")
        expect(page.locator("[data-reading-version]")).to_have_attribute(
            "data-reading-version", "research-reading-v27"
        )
        expect(page.locator("#research-reasoning-body")).to_be_hidden()
        page.get_by_role("button", name="展开判断依据", exact=True).click()
        reason = page.locator('[data-reason="momentum"]')
        if bad:
            expect(reason).to_have_count(0)
            assert not errors
            browser.close()
            return
        expect(reason).to_contain_text("4H：")
        expect(reason).to_contain_text("日线：")
        expect(reason).to_contain_text("MACD")
        expect(reason).to_contain_text("BOLL")
        expect(reason).not_to_contain_text("不增加独立确认")
        assert any(q.get("include_momentum") == ["true"] for q in queries)
        expect(page.locator("#research-context")).not_to_contain_text("crypto-momentum-v1")
        expect(page.locator("#research-context")).not_to_contain_text("research-price:")
        page.get_by_role("button", name="判断留档", exact=True).click()
        page.get_by_role("button", name="保存当前判断", exact=True).click()
        open_saved_reading(page)
        expect(page.locator(".research-reading-capture")).to_be_visible()
        output = data["posts"][-1]["output"]
        assert (
            output["momentumTakeaway"]
            and output["situation"]["groups"]["momentum"]["state"] == "observed"
        )
        page.get_by_role("button", name="按留档规则离线重算", exact=True).click()
        expect(page.locator("[data-reading-verification]")).to_contain_text("重算一致")
        assert page.evaluate("window.readingWorkers") == 0
        page.locator(".research-reading-capture details summary").click()
        expect(page.locator('.research-reading-capture [data-reason="momentum"]')).to_be_visible()
        page.evaluate("""async()=>{window.scrollTo({top:0,left:0,behavior:'instant'});
          await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));}""")
        folder = Path(os.environ["RESEARCH_SCREENSHOT_DIR"])
        folder.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(folder / f"momentum-{width}x{height}.png"), full_page=True)
        page.get_by_role("button", name="返回当前研究", exact=True).click()
        page.locator('[data-chart-limit="480"]').click()
        page.locator('[data-timeframe="1d"]').click()
        expect(page.locator(".research-chart-head h2")).to_have_text("BTC · 日线")
        page.get_by_role("button", name="判断留档", exact=True).click()
        page.get_by_role("button", name="保存当前判断", exact=True).click()
        open_saved_reading(page)
        expect(page.locator("[data-reading-status]")).to_contain_text("已读取当时留档")
        latest = data["posts"][-1]["output"]
        assert latest["momentumTakeaway"] == output["momentumTakeaway"]
        assert (
            latest["situation"]["groups"]["momentum"] == output["situation"]["groups"]["momentum"]
        )
        assert latest["scenarioChanges"] == output["scenarioChanges"]
        page.get_by_role("button", name="返回当前研究", exact=True).click()
        page.locator('[data-research-asset="ETH"]').click()
        expect(page.locator(".research-chart-head h2")).to_have_text("ETH · 日线")
        expect(reason).to_have_count(0)
        page.locator('[data-research-asset="BTC"]').click()
        expect(reason).to_be_visible()
        page.locator('[data-product="SWAP"]').click()
        expect(page.locator(".research-source-line")).to_contain_text("SWAP")
        expect(reason).to_have_count(0)
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        assert not errors
        browser.close()


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
async def test_momentum_replay_and_chart_market_lifecycle(publisher, width, height):
    request, _ = await momentum_request(publisher)
    histories = {
        view["snapshot"]["snapshot_id"]: await publisher.history(
            await publisher.snapshot(view["snapshot"]["snapshot_id"])
        )
        for view in request.inputs["data"]["prices"]
    }
    await asyncio.to_thread(verify_momentum_ui, request.inputs, histories, width, height)


async def test_bad_momentum_identity_does_not_break_price_or_create_a_signal(publisher):
    request, _ = await momentum_request(publisher)
    histories = {
        view["snapshot"]["snapshot_id"]: await publisher.history(
            await publisher.snapshot(view["snapshot"]["snapshot_id"])
        )
        for view in request.inputs["data"]["prices"]
    }
    await asyncio.to_thread(verify_momentum_ui, request.inputs, histories, 2560, 1440, bad=True)
