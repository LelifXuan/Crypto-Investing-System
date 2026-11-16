"""Browser plugin not available: Playwright verifies the remaining reference pages.

Reference -> same frozen observation -> disclosure and matching-market navigation;
isolated controller harness covers late responses, failures, scope and teardown.
"""

import os
from copy import deepcopy
from pathlib import Path

import pytest
from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from retained_monitoring_component import install_retained_monitoring
from test_analysis_closed_browser import payload as analysis_payload
from test_command_palette_browser_contract import fixture_api
from test_research_browser import install_research
from test_research_divergence_reader import archived_case
from test_research_publication import publisher as publisher
from test_research_reference import reference_case as reference_case
from test_research_workbench_api import api as api
from test_structure_workbench import structure_payload
from test_workbench_browser_contract import BASE_URL

from app.services.research_reference_evolution import ResearchReferenceEvolutionService


@pytest.fixture
async def reference_payloads(reference_case):
    _, workbench, _ = reference_case
    service = ResearchReferenceEvolutionService(workbench)
    btc = (await service.read(asset="BTC", product="SWAP")).model_dump(mode="json")
    for timeframe in ("1d", "4h"):
        await archived_case(
            workbench.publications,
            asset="ETH",
            timeframe=timeframe,
            product="SWAP",
            shift_days=100 if timeframe == "4h" else 0,
        )
    eth = (await service.read(asset="ETH", product="SWAP")).model_dump(mode="json")
    return {"BTC": btc, "ETH": eth}


def route_reference_api(page, payloads, calls):
    def route(request):
        url = request.request.url
        if "/research/reference-divergence-evolution/" in url:
            calls.append(url)
            asset = url.split("reference-divergence-evolution/", 1)[1].split("?", 1)[0]
            request.fulfill(json=payloads[asset])
        elif "/analysis/bundle" in url:
            request.fulfill(json=analysis_payload())
        elif "/structure/tab/bundle" in url:
            request.fulfill(json=structure_payload())
        else:
            fixture_api(request)

    page.route("**/api/v1/**", route)


@pytest.mark.parametrize("width,height", [(2560, 1440), (1280, 800)])
def test_indicators_omit_divergence_without_requests_on_refresh_or_spa(
    reference_payloads, tmp_path, width, height
):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        install_retained_monitoring(page)
        page.add_init_script("localStorage.setItem('terminal.timeframe','4h')")
        calls, errors = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        route_reference_api(page, reference_payloads, calls)
        response = page.goto(f"{BASE_URL}/indicators-page", wait_until="domcontentloaded")
        assert response.status == 200 and "技术指标" in page.title()

        def settled():
            expect(page.locator("#analysis-signal-cards > .signal-card")).to_have_count(9)
            expect(page.locator("#page-root")).to_have_attribute(
                "data-analysis-fetch-state", "idle"
            )
            page.wait_for_function("""() => [...document.querySelectorAll(
                '.analysis-chart-grid canvas')].filter(c => Chart.getChart(c)).length >= 6""")
            expect(page.locator("[data-research-reference]")).to_have_count(0)
            assert "同源背离" not in page.locator("#page-root").inner_text()
            assert not calls

        settled()
        with page.expect_response(lambda r: "/analysis/bundle" in r.url):
            page.locator('[data-instrument-id="eth-usdt-perp"]').click()
        settled()
        with page.expect_response(lambda r: "/analysis/bundle" in r.url):
            page.locator('[data-dropdown-id="analysis-timeframe"]').click()
            page.get_by_role("option", name="1h", exact=True).click()
        settled()
        with page.expect_response(lambda r: "/analysis/bundle" in r.url):
            wake_reader(page)
        settled()
        # Reference observations on the destination support 4h/1d, not 1h.
        with page.expect_response(lambda r: "/analysis/bundle" in r.url):
            page.locator('[data-dropdown-id="analysis-timeframe"]').click()
            page.get_by_role("option", name="4h", exact=True).click()
        settled()
        page.locator('a[href="/structure-page"]').first.evaluate("el => el.click()")
        expect(page.locator("[data-research-reference]")).to_contain_text("DIF底背离")
        assert calls
        calls.clear()
        page.locator('a[href="/indicators-page"]').first.evaluate("el => el.click()")
        page.wait_for_url("**/indicators-page")
        settled()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        assert page.locator("vite-error-overlay,nextjs-portal").count() == 0
        directory = (
            Path(os.getenv("VERIFY_SCREENSHOT_DIR", str(tmp_path))) / "analysis-no-divergence"
        )
        directory.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(directory / f"{width}x{height}.png"), full_page=True)
        assert not errors
        browser.close()


@pytest.mark.parametrize("route", ["structure-page", "monitoring-page"])
@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_reference_pages_render_same_observation_and_compact_details(
    reference_payloads, tmp_path, route, width, height
):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        install_retained_monitoring(page)
        page.add_init_script("""localStorage.setItem('terminal.instrument_id','btc-usdt-perp');
            localStorage.setItem('terminal.timeframe','4h');""")
        calls, errors = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        route_reference_api(page, reference_payloads, calls)
        response = page.goto(f"{BASE_URL}/{route}", wait_until="domcontentloaded")
        assert response.status == 200
        host = page.locator("[data-research-reference]")
        timeframe = "1d" if route == "monitoring-page" else "4h"
        expect(host).to_have_attribute("data-reference-scope", f"BTC:SWAP:{timeframe}")
        expect(host).to_contain_text("DIF底背离")
        expect(host).to_contain_text("OKX 合约")
        expect(host.locator("details")).not_to_have_attribute("open", "")
        host.locator("summary").click()
        expect(host.locator("details")).to_have_attribute("open", "")
        expect(host).to_contain_text("验证位")
        expect(host).to_contain_text("证据收盘")
        expect(host).to_contain_text("核验截止")
        link = host.get_by_role("link", name="在研究工作台核验同一市场")
        href = link.get_attribute("href")
        assert "asset=BTC" in href and "product=SWAP" in href and f"timeframe={timeframe}" in href
        assert all("product=SWAP" in call for call in calls)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        directory = Path(os.getenv("VERIFY_SCREENSHOT_DIR", str(tmp_path))) / "reference-divergence"
        directory.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(directory / f"{route}-{width}x{height}.png"), full_page=True)
        assert not errors
        browser.close()


def test_reference_link_opens_matching_canonical_market(reference_payloads):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_retained_monitoring(page)
        install_research(page, {})
        page.route(
            "**/api/v1/research/reference-divergence-evolution/**",
            lambda route: route.fulfill(json=reference_payloads["BTC"]),
        )
        page.goto(f"{BASE_URL}/monitoring-page", wait_until="domcontentloaded")
        host = page.locator("[data-research-reference]")
        host.locator("summary").click()
        host.get_by_role("link", name="在研究工作台核验同一市场").click()
        page.wait_for_url("**/research-page?asset=BTC&product=SWAP&timeframe=1d")
        expect(page.locator('[data-product="SWAP"]')).to_have_attribute("aria-pressed", "true")
        expect(page.locator('[data-timeframe="1d"]')).to_have_attribute("aria-pressed", "true")
        page.goto(f"{BASE_URL}/research-page?asset=ETH&product=SWAP&timeframe=4h")
        expect(page.locator('[data-research-asset="ETH"]')).to_have_attribute(
            "aria-pressed", "true"
        )
        expect(page.locator('[data-product="SWAP"]')).to_have_attribute("aria-pressed", "true")
        browser.close()


def test_controller_scope_abort_late_response_lkg_and_new_root(reference_payloads):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_retained_monitoring(page)
        route_reference_api(page, reference_payloads, [])
        page.goto(f"{BASE_URL}/monitoring-page", wait_until="domcontentloaded")
        page.locator("[data-research-reference]").wait_for()
        page.evaluate("""async () => {
          const {mountResearchDivergence} = await import('/static/ui/researchDivergence.js');
          const root = document.createElement('section'); root.id='reference-harness';
          root.innerHTML='<div id="reference-anchor"></div>'; document.body.append(root);
          const h={root,selection:{instrumentId:'btc-usdt-perp',timeframe:'4h'},
            requests:[],lifetime:new AbortController()};
          h.controller=mountResearchDivergence({root,anchor:'#reference-anchor',signal:h.lifetime.signal,
            selection:()=>h.selection, api:(path,options)=>new Promise((resolve,reject)=>
              h.requests.push({path,options,resolve,reject}))});
          window.referenceHarness=h; void h.controller.update();
        }""")
        host = page.locator("#reference-harness [data-research-reference]")
        page.evaluate(
            """() => {const h=referenceHarness;
              h.selection={instrumentId:'eth-usdt-perp',timeframe:'4h'};
              void h.controller.update();} """
        )
        assert page.evaluate("referenceHarness.requests[0].options.signal.aborted")
        page.evaluate(
            "value => referenceHarness.requests[0].resolve(value)", reference_payloads["BTC"]
        )
        expect(host).not_to_contain_text("DIF底背离")
        page.evaluate(
            "value => referenceHarness.requests[1].resolve(value)", reference_payloads["ETH"]
        )
        expect(host).to_contain_text("ETH · OKX 合约")
        expect(host).to_contain_text("DIF底背离")
        page.evaluate(
            """() => {const h=referenceHarness;void h.controller.update({force:true});
              h.requests[2].reject(new Error('fixture transport failure'));} """
        )
        expect(host).to_contain_text("上次证据 · 本次读取失败")
        expect(host).to_contain_text("DIF底背离")
        changed = deepcopy(reference_payloads["ETH"])
        changed["data"]["prices"][1]["snapshot"]["snapshot_id"] = "research-price:" + "f" * 64
        changed.update(divergences=None, status="source_unavailable")
        page.evaluate("() => {void referenceHarness.controller.update({force:true});}")
        page.evaluate("value => referenceHarness.requests[3].resolve(value)", changed)
        expect(host).not_to_contain_text("DIF底背离")
        page.evaluate(
            """() => {const h=referenceHarness;h.selection.timeframe='1h';
              void h.controller.update();} """
        )
        expect(host).to_contain_text("本资产或周期尚未接入")
        assert page.evaluate("referenceHarness.requests.length") == 4
        page.evaluate(
            """() => {const h=referenceHarness;h.selection.timeframe='4h';
              void h.controller.update();h.lifetime.abort();} """
        )
        assert page.evaluate("referenceHarness.requests[4].options.signal.aborted")
        page.evaluate(
            "value => referenceHarness.requests[4].resolve(value)", reference_payloads["ETH"]
        )
        expect(host).to_be_empty()
        browser.close()
