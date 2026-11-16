"""Browser plugin unavailable; rendered native scopes, same-root LKG, save and replay."""

import os
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research
from test_research_participation_client import (
    gapped_participation_state as gapped_participation_state,
)
from test_research_participation_client import (
    participation_state as participation_state,
)
from test_research_publication import publisher as publisher
from test_research_readings_browser import install_capture, open_saved_reading
from test_research_temporal import counts
from test_workbench_browser_contract import BASE_URL

from app.schemas.research_reading import ReadingCaptureRequest
from app.services.research_chart import build_research_chart
from app.services.research_readings import ReadingService


@pytest.fixture
async def participation_ui(participation_state, publisher):
    state = participation_state
    at = datetime.fromisoformat(state["data"]["generated_at"])
    charts = {}
    for view in state["data"]["prices"]:
        snap = await publisher.snapshot(view["snapshot"]["snapshot_id"], as_of=at)
        charts[snap.snapshot_id] = build_research_chart(
            snap, await publisher.history(snap), 120
        ).model_dump(mode="json")
    result = {"state": state, "charts": charts, "fail": False}
    yield result
    baseline = await counts(publisher)
    service = ReadingService(publisher, clock=lambda: at + timedelta(minutes=2))
    for body in result.get("posts", []):
        receipt = await service.capture(
            ReadingCaptureRequest.model_validate(body), tenant_id="local", actor_id="browser"
        )
        assert receipt.participation_attempt_ids
        assert receipt.participation_witness_fact_ids
    assert await counts(publisher) == (baseline[0] + len(result.get("posts", [])), baseline[1])


@pytest.fixture
async def gapped_ui(gapped_participation_state, participation_ui):
    assert participation_ui["state"] is gapped_participation_state
    return participation_ui


def install_participation(page, data):
    install_research(page, data)
    install_capture(page, data)

    def route(call):
        path = unquote(urlsplit(call.request.url).path)
        query = parse_qs(urlsplit(call.request.url).query)
        state = data["state"]
        cutoff = state["data"]["generated_at"]
        if data["fail"]:
            cutoff = (datetime.fromisoformat(cutoff) + timedelta(minutes=1)).isoformat()
        if "/reading" in path:
            return call.fallback()
        if path.endswith("/workbench"):
            value = deepcopy(state["data"])
            value["generated_at"] = cutoff
        elif path.endswith("/participation-comparisons/BTC"):
            data.setdefault("participation_requests", []).append(call.request.url)
            if data["fail"]:
                return call.fulfill(status=503, json={"detail": "fixture_unavailable"})
            value = state["participation"]
        elif path.endswith("/participation/BTC"):
            data.setdefault("participation_requests", []).append(call.request.url)
            assert query["limit"] == ["480"]
            value = deepcopy(state["participationTrace"])
            value["as_of"] = cutoff
            for kind in ("spot_cvd", "swap_cvd", "quantity_oi"):
                value[kind]["as_of"] = cutoff
        elif "/snapshots/" in path and path.endswith("/chart"):
            identity = path.split("/snapshots/", 1)[1].rsplit("/", 1)[0]
            value = data["charts"][identity]
        else:
            value = {}
        call.fulfill(json=value)

    page.route("**/api/v1/research/**", route)


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_native_participation_modes_pair_alignment_and_original_capture_replay(
    participation_ui, width, height, tmp_path
):
    data = participation_ui
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": width, "height": height})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            install_participation(page, data)
            response = page.goto(BASE_URL + "/research-page", wait_until="domcontentloaded")
            assert response.status == 200
            expect(page.locator(".research-context-main")).to_have_attribute(
                "data-reading-version", "research-reading-v27"
            )
            expect(page.locator("[data-participation-focus]")).to_contain_text("量能配对")
            canvas = page.locator("#research-participation-chart")
            expect(canvas).to_have_attribute("data-mode", "obv")
            for mode in ("spot_cvd", "swap_cvd", "quantity_oi", "obv"):
                page.locator(f'[data-participation-mode="{mode}"]').click()
                expect(canvas).to_have_attribute("data-mode", mode)
                assert canvas.get_attribute("data-anchor-times") == page.locator(
                    "#research-candle-chart"
                ).get_attribute("data-participation-anchors")
            page.locator("#research-candle-chart").focus()
            page.locator("#research-candle-chart").press("ArrowLeft")
            expect(page.locator("#research-participation-readout")).to_contain_text("UTC")
            page.get_by_role("button", name="展开判断依据", exact=True).click()
            participation = page.locator('[data-reason="participation"]')
            expect(participation).to_contain_text("数量OI：")
            expect(participation).to_contain_text("中间覆盖")
            expect(participation).not_to_contain_text("仅比较端点存量")
            directory = Path(os.getenv("RESEARCH_SCREENSHOT_DIR", str(tmp_path))) / "participation"
            directory.mkdir(parents=True, exist_ok=True)
            page.evaluate("scrollTo(0,0)")
            page.screenshot(path=str(directory / f"current-{width}x{height}.png"), full_page=True)
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
            page.get_by_role("button", name="判断留档", exact=True).click()
            page.get_by_role("button", name="保存当前判断", exact=True).click()
            open_saved_reading(page)
            expect(page.locator("[data-captured-participation]")).to_contain_text("量能配对")
            page.get_by_role("button", name="按留档规则离线重算", exact=True).click()
            expect(page.locator("[data-reading-verification]")).to_contain_text("重算一致")
            page.locator(".research-reading-capture details summary").click()
            page.evaluate("scrollTo(0,0)")
            page.screenshot(path=str(directory / f"saved-{width}x{height}.png"), full_page=True)
            page.get_by_role("button", name="返回当前研究", exact=True).click()
            page.locator('[data-timeframe="1d"]').click()
            expect(canvas).to_have_attribute("data-mode", "obv")
            expect(page.locator('[data-participation-mode="spot_cvd"]')).to_have_count(0)
            expect(page.locator('[data-participation-mode="quantity_oi"]')).to_have_count(0)
            assert errors == []
        finally:
            browser.close()


def test_failed_comparison_keeps_same_price_root_and_archives_original_cutoff(participation_ui):
    data = participation_ui
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            install_participation(page, data)
            page.goto(BASE_URL + "/research-page", wait_until="domcontentloaded")
            expect(page.locator("[data-participation-focus]")).to_contain_text("归档比较")
            data["fail"] = True
            wake_reader(page)
            expect(page.locator("[data-participation-focus]")).to_contain_text("上次核验")
            page.get_by_role("button", name="判断留档", exact=True).click()
            page.get_by_role("button", name="保存当前判断", exact=True).click()
            open_saved_reading(page)
            body = data["posts"][-1]
            # The codec may pool evidence, so inspect exactly what the server decodes.
            from app.services.research_capture_pool_v4 import expand_reading_inputs

            state = expand_reading_inputs(body["inputs"])
            assert state["participationError"] is True
            assert state["participation"]["as_of"] == data["state"]["participation"]["as_of"]
            assert state["data"]["generated_at"] != state["participation"]["as_of"]
            page.get_by_role("button", name="返回当前研究", exact=True).click()
            page.locator('[data-research-asset="ETH"]').click()
            expect(page.locator("[data-participation-focus]")).to_have_count(0)
            expect(page.locator("#research-participation-chart")).to_have_count(0)
        finally:
            browser.close()


def test_actual_source_gap_and_fast_indicator_switches_keep_the_curve_readable(gapped_ui):
    data = gapped_ui
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            install_participation(page, data)
            page.goto(BASE_URL + "/research-page", wait_until="domcontentloaded")
            expect(page.locator("#research-participation-chart")).to_have_attribute(
                "data-mode", "obv"
            )
            before = len(data["participation_requests"])
            for _ in range(5):
                for mode in ("spot_cvd", "quantity_oi", "swap_cvd", "obv"):
                    page.locator(f'[data-participation-mode="{mode}"]').click()
            page.locator('[data-participation-mode="spot_cvd"]').click()
            canvas = page.locator("#research-participation-chart")
            expect(canvas).to_have_attribute("data-segment-count", "2")
            expect(canvas).to_have_attribute("data-trace-count", "19")
            expect(page.locator("[data-participation-comparison]")).to_contain_text("不跨缺口比较")
            assert len(data["participation_requests"]) == before
            page.get_by_role("button", name="判断留档", exact=True).click()
            page.get_by_role("button", name="保存当前判断", exact=True).click()
            open_saved_reading(page)
            page.get_by_role("button", name="按留档规则离线重算", exact=True).click()
            expect(page.locator("[data-reading-verification]")).to_contain_text("重算一致")
        finally:
            browser.close()


@pytest.mark.parametrize("exit_kind", ["asset", "spa"])
def test_pending_participation_requests_abort_on_scope_change_and_spa_exit(
    participation_ui, exit_kind
):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            install_participation(page, participation_ui)
            held, failed = [], []
            page.route("**/api/v1/research/participation*/BTC?*", lambda route: held.append(route))
            page.on("requestfailed", lambda request: failed.append(request.url))
            page.goto(BASE_URL + "/research-page", wait_until="domcontentloaded")
            for _ in range(100):
                if len(held) == 2:
                    break
                page.wait_for_timeout(50)
            assert len(held) == 2
            if exit_kind == "asset":
                page.locator('[data-research-asset="ETH"]').click()
                expect(page.locator('[data-research-asset="ETH"]')).to_have_attribute(
                    "aria-pressed", "true"
                )
            else:
                page.get_by_role("button", name="展开配置与参考", exact=True).click()
                page.get_by_role("link", name="知识百科", exact=True).click()
                expect(page.locator(".knowledge-workspace")).to_be_visible()
            for _ in range(100):
                if len([url for url in failed if "/participation" in url]) == 2:
                    break
                page.wait_for_timeout(50)
            assert len([url for url in failed if "/participation" in url]) == 2
            assert len(held) == 2
            expect(page.locator("#research-participation-chart")).to_have_count(0)
        finally:
            browser.close()
