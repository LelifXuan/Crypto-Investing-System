"""Browser plugin not available: owned Playwright backend, synthetic price input.

Flow: default research -> same-input geometry and reason -> capture/replay ->
switch chart preferences/market without changing canonical interpretation.
"""

import asyncio
import os
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research
from test_research_classic_capture import classic_request
from test_research_publication import publisher as publisher
from test_research_readings_browser import install_capture, open_saved_reading
from test_workbench_browser_contract import BASE_URL


def verify_ui(inputs, histories, width, height, *, stale=False):
    has_context = inputs["observations"].get("indicator_context") is not None
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        errors, queries = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on(
            "console",
            lambda message: errors.append(message.text) if message.type == "error" else None,
        )
        page.on(
            "request",
            lambda request: (
                queries.append(parse_qs(urlsplit(request.url).query))
                if "/research/observations/BTC" in request.url
                else None
            ),
        )
        data = {"history_count": 1000, "stale": stale}
        install_research(page, data)
        market = data["price_markets"]["SPOT"]
        market["generated_at"] = inputs["data"]["generated_at"]
        market["prices"] = inputs["data"]["prices"] + [
            v for v in market["prices"] if v["series"]["asset"] != "BTC"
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
        install_capture(page, data)
        response = page.goto(BASE_URL + "/research-page", wait_until="domcontentloaded")
        assert response.status == 200 and page.title()
        expect(page.locator("[data-reading-version]")).to_have_attribute(
            "data-reading-version", "research-reading-v27"
        )
        canvas = page.locator("#research-candle-chart")
        expect(canvas).to_have_attribute("data-classic-geometry", re.compile(r"snapshotId"))
        geometry = canvas.evaluate("el=>JSON.parse(el.dataset.classicGeometry)")
        assert geometry["polygon"][0] == geometry["upper"][0]
        assert geometry["polygon"][32] == geometry["upper"][-1]
        assert geometry["polygon"][33] == geometry["lower"][-1]
        assert geometry["polygon"][-1] == geometry["lower"][0]
        assert geometry["upper"][-1]["x"] - geometry["upper"][0]["x"] > 100
        assert any(q.get("include_classic") == ["true"] for q in queries)
        assert any(q.get("include_indicator_context") == ["true"] for q in queries)
        if stale:
            assert geometry["stale"] is True
            page.get_by_role("button", name="展开判断依据", exact=True).click()
            expect(page.locator('[data-reason="classic"]')).to_have_count(0)
            assert not errors, errors
            browser.close()
            return
        expect(page.locator("#research-reasoning-body")).to_be_hidden()
        folder = Path(
            os.environ.get("RESEARCH_SCREENSHOT_DIR") or os.environ["WORKBENCH_SCREENSHOT_DIR"]
        )
        folder.mkdir(parents=True, exist_ok=True)
        page.evaluate(
            "async()=>{scrollTo({top:0,left:0,behavior:'instant'});"
            "await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))}"
        )
        prefix = "indicator-context" if has_context else "classic"
        page.screenshot(path=str(folder / f"{prefix}-default-{width}x{height}.png"), full_page=True)
        page.get_by_role("button", name="展开判断依据", exact=True).click()
        reason = page.locator('[data-reason="classic"]')
        expect(reason).to_contain_text("通道")
        expect(reason).to_contain_text("下边界")
        expect(reason).not_to_contain_text("research-price:")
        if has_context:
            context_reason = page.locator('[data-reason="indicator_context"]')
            expect(context_reason).to_contain_text("ADX")
            expect(context_reason).to_contain_text("VWAP")
            expect(context_reason).to_contain_text("KDJ")
            expect(context_reason).to_contain_text("CCI")
            expect(context_reason).not_to_contain_text("不是持仓成本")
            expect(context_reason).to_contain_text("近5根")
            expect(context_reason).not_to_contain_text("research-indicator-context-v1")
        page.get_by_role("button", name="判断留档", exact=True).click()
        page.get_by_role("button", name="保存当前判断", exact=True).click()
        open_saved_reading(page)
        expect(page.locator(".research-reading-capture")).to_be_visible()
        first = data["posts"][-1]["output"]
        assert first["situation"]["groups"]["classic"]["state"] == "observed"
        if has_context:
            assert first["situation"]["groups"]["indicatorContext"]["state"] == "observed"
        page.get_by_role("button", name="按留档规则离线重算", exact=True).click()
        expect(page.locator("[data-reading-verification]")).to_contain_text("重算一致")
        page.locator(".research-reading-capture details summary").click()
        expect(page.locator('.research-reading-capture [data-reason="classic"]')).to_be_visible()
        page.evaluate(
            "async()=>{scrollTo({top:0,left:0,behavior:'instant'});"
            "await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))}"
        )
        page.screenshot(
            path=str(folder / f"{prefix}-expanded-{width}x{height}.png"), full_page=True
        )
        page.get_by_role("button", name="返回当前研究", exact=True).click()
        page.locator('[data-chart-limit="480"]').click()
        page.locator('[data-chart-scale="log"]').click()
        page.locator('[data-timeframe="1d"]').click()
        expect(page.locator(".research-chart-head h2")).to_have_text("BTC · 日线")
        day = next(
            v["snapshot"]["snapshot_id"]
            for v in inputs["data"]["prices"]
            if v["series"]["timeframe"] == "1d"
        )
        page.wait_for_function(
            "sid=>JSON.parse(document.querySelector('#research-candle-chart').dataset.classicGeometry||'null')?.snapshotId===sid",
            arg=day,
        )
        page.get_by_role("button", name="判断留档", exact=True).click()
        page.get_by_role("button", name="保存当前判断", exact=True).click()
        open_saved_reading(page)
        expect(page.locator("[data-reading-status]")).to_contain_text("已读取当时留档")
        assert (
            data["posts"][-1]["output"]["situation"]["groups"]["classic"]
            == first["situation"]["groups"]["classic"]
        )
        if has_context:
            assert (
                data["posts"][-1]["output"]["situation"]["groups"]["indicatorContext"]
                == first["situation"]["groups"]["indicatorContext"]
            )
        page.get_by_role("button", name="返回当前研究", exact=True).click()
        page.locator('[data-research-asset="ETH"]').click()
        expect(page.locator(".research-chart-head h2")).to_have_text("ETH · 日线")
        expect(reason).to_have_count(0)
        if has_context:
            expect(context_reason).to_have_count(0)
        expect(page.locator("#research-candle-chart")).to_have_attribute(
            "data-classic-geometry", ""
        )
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        assert not errors, errors
        browser.close()


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
async def test_geometry_same_input_reason_capture_replay_and_chart_preferences(
    publisher, width, height
):
    request, _ = await classic_request(publisher)
    histories = {
        v["snapshot"]["snapshot_id"]: await publisher.history(
            await publisher.snapshot(v["snapshot"]["snapshot_id"])
        )
        for v in request.inputs["data"]["prices"]
    }
    await asyncio.to_thread(verify_ui, request.inputs, histories, width, height)


async def test_lkg_geometry_is_retained_without_current_market_classification(publisher):
    request, _ = await classic_request(publisher)
    histories = {
        v["snapshot"]["snapshot_id"]: await publisher.history(
            await publisher.snapshot(v["snapshot"]["snapshot_id"])
        )
        for v in request.inputs["data"]["prices"]
    }
    await asyncio.to_thread(verify_ui, request.inputs, histories, 2560, 1440, stale=True)
