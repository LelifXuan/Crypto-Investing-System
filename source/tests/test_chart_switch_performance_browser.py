"""Check work and cancellation, without a wall-clock threshold on slow CI hosts."""

from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright
from reference_fixtures import install_spot_fixtures
from test_analysis_workbench import capture_errors
from test_workbench_browser_contract import BASE_URL


def test_indicator_values_paint_while_the_plotting_module_is_still_in_flight():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = capture_errors(page)
        install_spot_fixtures(page)
        pending = []
        page.route("**/ui/charts.js*", lambda route: pending.append(route))
        with page.expect_request("**/ui/charts.js*"):
            response = page.goto(BASE_URL + "/stocks/indicators", wait_until="domcontentloaded")
        assert response.status == 200
        root = page.locator("#page-root")
        expect(root).to_have_attribute("data-analysis-availability", "ready")
        expect(page.locator("#analysis-signal-cards .signal-number").first).to_be_visible()
        expect(page.locator("#analysis-quote-source")).to_contain_text("XMU-USDT")
        page.wait_for_function(
            "() => document.querySelectorAll('.analysis-chart-grid canvas').length === 0"
        )
        assert len(pending) == 1
        page.locator('.instrument-pill[data-instrument-id="xamd-usdt"]').click()
        expect(root).to_have_attribute("data-analysis-context", "xamd-usdt:1d:default")
        pending.pop().continue_()
        expect(root).to_have_attribute("data-analysis-fetch-state", "idle")
        expect(page.locator("#analysis-quote-source")).to_contain_text("XAMD-USDT")
        page.wait_for_function("""() =>
            [...document.querySelectorAll('.analysis-chart-grid canvas')].filter(
                c => window.Chart.getChart(c)?.data.labels.length).length === 6""")
        assert not errors
        browser.close()


def test_plot_module_failure_keeps_readings_and_ends_the_transition():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = capture_errors(page)
        install_spot_fixtures(page)
        page.route(
            "**/ui/charts.js*",
            lambda route: route.fulfill(
                content_type="application/javascript",
                body="throw new Error('test chart initialization failure')",
            ),
        )
        response = page.goto(BASE_URL + "/stocks/indicators", wait_until="domcontentloaded")
        assert response.status == 200
        expect(page.locator("#analysis-statusbar")).to_contain_text("绘图模块加载失败")
        expect(page.locator(".analysis-is-transitioning")).to_have_count(0)
        expect(page.locator("#analysis-signal-cards .signal-number").first).to_be_visible()
        expect(page.locator("#page-root")).to_have_attribute("data-analysis-fetch-state", "idle")
        expect(page.locator(".analysis-chart-grid .empty-state")).to_have_count(6)
        assert not errors
        browser.close()


def test_quick_symbol_burst_reads_only_the_final_bundle_within_a_virtual_tenth_second():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = capture_errors(page)
        install_spot_fixtures(page)
        page.clock.install()
        requests = []
        page.on(
            "request",
            lambda r: (
                requests.append(parse_qs(urlsplit(r.url).query)["instrument_id"][0])
                if "/analysis/bundle?" in r.url
                else None
            ),
        )
        page.goto(BASE_URL + "/stocks/indicators")
        expect(page.locator("#page-root")).to_have_attribute("data-analysis-fetch-state", "idle")
        page.clock.pause_at(page.evaluate("new Date(Date.now()+500).toISOString()"))
        assert requests == ["xmu-usdt"]
        page.evaluate("""() => {
            for (const id of ['xwdc-usdt','xamd-usdt','xant-usdt']) {
                document.querySelector('.instrument-pill[data-instrument-id="'+id+'"]').click();
            }
        }""")
        assert requests == ["xmu-usdt"]
        with page.expect_request("**/analysis/bundle?*instrument_id=xant-usdt*"):
            page.clock.run_for(100)
        page.clock.resume()
        page.wait_for_function("""() =>
            document.querySelector('#page-root').dataset.analysisFetchState==='idle'
            && [...document.querySelectorAll('.analysis-chart-grid canvas')]
                .filter(canvas=>window.Chart.getChart(canvas)?.data.labels.length).length===6""")
        expect(page.locator("#analysis-quote-source")).to_contain_text("XANT-USDT")
        assert requests == ["xmu-usdt", "xant-usdt"]
        assert not errors
        browser.close()


def test_structure_revisit_draws_verified_svg_once_and_spot_skips_crypto_modules():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = capture_errors(page)
        scripts = []
        page.on(
            "request",
            lambda r: scripts.append(urlsplit(r.url).path) if r.resource_type == "script" else None,
        )
        install_spot_fixtures(page)
        page.goto(BASE_URL + "/stocks/structure")
        expect(page.locator(".structure-chart-svg")).to_be_visible()
        root = page.locator("#page-root")
        for iid in ["xamd-usdt", "xmu-usdt"]:
            expect(root).to_have_attribute("data-structure-fetch-state", "idle")
            page.locator("[data-dropdown-id=structure-instrument]").click()
            page.evaluate("""() => {
                window.draws=0;
                window.counter?.disconnect();
                window.counter=new MutationObserver(changes=>{
                    for(const change of changes) for(const node of change.addedNodes)
                        if(node.matches?.('.structure-chart-svg'))window.draws++;
                });
                window.counter.observe(document.querySelector('#structure-chart-panel'),{childList:true});
            }""")
            page.locator(f'[role="option"][data-value="{iid}"]').click()
            expect(page.locator(".structure-main-head h2")).to_contain_text(iid.upper())
            expect(root).to_have_attribute("data-structure-fetch-state", "idle")
            expect(page.locator("#structure-chart-state")).to_contain_text("已更新")
            assert page.evaluate("window.draws") == 1
        assert "/static/ui/researchDivergence.js" not in scripts
        assert not errors
        browser.close()
