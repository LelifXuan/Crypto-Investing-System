"""Browser plugin not available; Playwright checks the new macro reading flow.

The flow under test is research -> bound actual/forecast/price interpretation ->
details and saved replay -> failed reread retains LKG -> scope switch clears it.
These are synthetic archived inputs, not a real-source acceptance claim.
"""

import os
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from automatic_read_support import wake_reader
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research
from test_research_macro_capture import macro_request
from test_research_publication import publisher as publisher
from test_research_readings_browser import install_capture, open_saved_reading
from test_workbench_browser_contract import BASE_URL

from app.schemas.research_price import ResearchPriceSnapshot
from app.services.research_chart import build_research_chart


@pytest.fixture
async def release_ui(publisher):
    request = await macro_request(publisher)
    charts, histories = {}, {}
    for view in request.inputs["data"]["prices"]:
        snapshot = ResearchPriceSnapshot.model_validate(view["snapshot"])
        history = await publisher.history(snapshot)
        histories[snapshot.snapshot_id] = history
        charts[snapshot.snapshot_id] = build_research_chart(snapshot, history, 120).model_dump(
            mode="json"
        )
    return {"inputs": request.inputs, "charts": charts, "histories": histories}


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_macro_releases_bound_reading_saved_replay_lkg_and_scope(
    width, height, release_ui, tmp_path
):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        state, errors, console_errors, failed_requests = {}, [], [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on(
            "console",
            lambda msg: (
                console_errors.append((msg.text, msg.location.get("url", "")))
                if msg.type == "error"
                else None
            ),
        )
        page.on("requestfailed", lambda request: failed_requests.append(request.url))
        install_research(page, state)
        install_capture(page, state)
        state["price_markets"]["SPOT"] = release_ui["inputs"]["data"]
        state["price_histories"].update(release_ui["histories"])
        state["price_snapshots"].update(
            {
                view["snapshot"]["snapshot_id"]: view["snapshot"]
                for view in release_ui["inputs"]["data"]["prices"]
            }
        )

        def read_release(route):
            state.setdefault("release_requests", []).append(route.request.url)
            if state.get("release_failure"):
                route.abort("failed")
            elif urlsplit(route.request.url).path.endswith("/BTC"):
                params = parse_qs(urlsplit(route.request.url).query)
                assert params["as_of"] == [release_ui["inputs"]["data"]["generated_at"]]
                assert params["product"] == ["SPOT"]
                route.fulfill(json=release_ui["inputs"]["macroReleases"])
            else:
                route.fulfill(body="null", content_type="application/json")

        def chart(route):
            identity = unquote(urlsplit(route.request.url).path.split("/")[-2])
            route.fulfill(json=release_ui["charts"][identity])

        page.route("**/api/v1/research/macro-release-context/**", read_release)
        page.route("**/api/v1/research/snapshots/**/chart**", chart)
        response = page.goto(BASE_URL + "/research-page", wait_until="domcontentloaded")
        assert response.status == 200
        expect(page.locator(".research-context-main")).to_have_attribute(
            "data-reading-version", "research-reading-v27"
        )
        macro = page.locator("[data-macro-reading]")
        expect(macro).to_contain_text("CPI")
        expect(macro).to_contain_text("核心环比高于所存预期0.1个百分点")
        expect(macro).to_contain_text("BTC公告前后4H收盘上涨10%")
        expect(macro).to_contain_text("BTC公告前后4H收盘下跌10%")
        expect(macro).not_to_contain_text("当前不计算超预期")
        expect(page.locator("#research-reasoning-body")).to_be_hidden()
        page.get_by_role("button", name="展开判断依据", exact=True).click()
        details = page.locator("#research-reasoning-body")
        expect(details).to_contain_text("预期来源：")
        expect(details).to_contain_text("端点距公告前30分钟、后210分钟")
        expect(details).to_contain_text("公布0.3% / 预期0.2% / 差+0.1个百分点")
        page.get_by_role("button", name="查看证据覆盖", exact=True).click()
        expect(page.locator('[data-coverage="macro_forecast"]')).to_contain_text(
            "8 项公布值，2 项具名来源预期对照"
        )
        out = Path(os.getenv("RESEARCH_SCREENSHOT_DIR", str(tmp_path)))
        out.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(out / f"macro-release-{width}x{height}.png"), full_page=True)
        page.get_by_role("button", name="判断留档", exact=True).click()
        page.get_by_role("button", name="保存当前判断", exact=True).click()
        open_saved_reading(page)
        body = state["posts"][0]
        assert body["inputs"]["macroReleases"] == release_ui["inputs"]["macroReleases"]
        assert body["inputs"]["macroReleasesError"] is False
        assert body["output"]["macroReleases"]["status"] == "observed"
        expect(page.locator("[data-captured-macro]")).to_contain_text("核心环比高于所存预期")
        page.get_by_role("button", name="按留档规则离线重算", exact=True).click()
        expect(page.locator("[data-reading-verification]")).to_contain_text("重算一致")
        page.get_by_role("button", name="返回当前研究", exact=True).click()
        state["release_failure"] = True
        # This fixture intentionally reuses the same immutable cutoff. Remove
        # the valid transport cache to exercise a failed network reread; normal
        # production workbench refreshes advance generated_at instead.
        page.evaluate("""async()=>{const {invalidateCache}=await import('/static/core/api.js');
          invalidateCache('/research/macro-release-context/');}""")
        wake_reader(page)
        expect(macro).to_contain_text("上次宏观观察")
        expect(macro).to_contain_text("BTC公告前后4H收盘上涨10%")
        expect(page.locator('[data-coverage="macro_forecast"]')).to_contain_text("上次证据")
        state["release_failure"] = False
        wake_reader(page)
        expect(macro).not_to_contain_text("上次宏观观察")
        expect(page.locator('[data-coverage="macro_forecast"]')).to_contain_text("已有发布")
        page.locator('[data-research-asset="ETH"]').click()
        expect(macro).not_to_contain_text("BTC公告前后")
        expect(page.locator('[data-coverage="macro_forecast"]')).to_contain_text("缺少观测")
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        assert not errors
        assert failed_requests and all(
            "/research/macro-release-context/BTC" in url for url in failed_requests
        )
        assert all(
            text == "Failed to load resource: net::ERR_FAILED"
            and "/research/macro-release-context/BTC" in url
            for text, url in console_errors
        )
        browser.close()


def test_new_macro_request_aborts_on_scope_change_and_spa_exit(release_ui):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state, held, failures, errors = {}, [], [], []
        install_research(page, state)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("requestfailed", lambda request: failures.append(request.url))
        page.route("**/api/v1/research/macro-release-context/**", lambda route: held.append(route))
        with page.expect_request(lambda r: "/macro-release-context/BTC" in r.url):
            page.goto(BASE_URL + "/research-page", wait_until="domcontentloaded")
        # A held detail fetch must not prevent selecting another scope.
        with page.expect_request(lambda r: "/macro-release-context/ETH" in r.url):
            page.locator('[data-research-asset="ETH"]').click()
        expect(page.locator('[data-research-asset="ETH"]')).to_have_attribute(
            "aria-pressed", "true"
        )
        try:
            held[0].fulfill(json=release_ui["inputs"]["macroReleases"])
        except PlaywrightError:
            pass  # Chromium can discard the old cancelled route first.
        expect(page.locator("[data-macro-reading]")).not_to_contain_text("CPI")
        page.get_by_role("button", name="展开配置与参考", exact=True).click()
        page.get_by_role("link", name="知识百科", exact=True).click()
        page.wait_for_url("**/knowledge-page")
        expect(page.locator(".knowledge-workspace")).to_be_visible()
        assert sum("/macro-release-context/" in url for url in failures) == 2
        assert len(held) == 2 and not errors
        browser.close()
