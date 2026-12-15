"""Real routing and chart components with deterministic reference responses."""

from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright
from reference_fixtures import install_spot_fixtures
from test_analysis_workbench import capture_errors, install_fixture
from test_workbench_browser_contract import BASE_URL


def test_same_modules_rebind_on_market_switch_and_preserve_the_stock_selection():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = capture_errors(page)
        install_fixture(page, {})
        install_spot_fixtures(page)
        hints = []

        def hint(route):
            hints.append(route.request.post_data_json)
            route.fulfill(json={"status": "queued", "queued_keys": []})

        page.route("**/precompute/hint", hint)

        def navigate(pid):
            page.locator(f'.app-sidebar [data-page-link="{pid}"]').click()
            expect(page.locator("body")).to_have_attribute("data-page", pid)

        def pills(codes):
            expect(page.locator(".instrument-pill strong")).to_have_text(codes)

        stock_codes = ["MU", "WDC", "AMD", "NVDA", "ANT"]
        response = page.goto(BASE_URL + "/stocks/indicators?instrument=xnvda-usdt&timeframe=1M")
        assert response.status == 200
        pills(stock_codes)
        expect(page.locator("#analysis-quote-source")).to_contain_text("XNVDA-USDT")
        expect(page.locator("#analysis-mark-price")).to_have_text("341")
        page.evaluate("window.sameDocument = true")
        for _ in range(40):
            if hints:
                break
            page.wait_for_timeout(100)
        assert hints and hints[0]["instrument_id"] == "xnvda-usdt"
        assert hints[0]["timeframe"] == "1h"
        assert all(not h["visible"] and h["timeframe"] != "30d" for h in hints)
        with page.expect_request(
            lambda req: "/analysis/bundle" in req.url and "xant-usdt" in req.url
        ):
            page.locator('[data-instrument-id="xant-usdt"]').click()
        expect(page.locator("#analysis-quote-source")).to_contain_text("XANT-USDT")
        assert parse_qs(urlsplit(page.url).query)["instrument"] == ["xant-usdt"]
        navigate("traditional-analysis")
        pills(["XQQQ", "XAUT"])
        page.locator('[data-instrument-id="xaut-usdt"]').click()
        expect(page.locator("#analysis-quote-source")).to_contain_text("XAUT-USDT")
        navigate("market-analysis")
        pills(["BTC", "ETH", "HYPE", "OKB"])
        expect(page.locator("#analysis-quote-title")).to_have_text("标记价格")
        navigate("stock-analysis")
        pills(stock_codes)
        expect(page.locator(".instrument-pill.is-active strong")).to_have_text("ANT")
        navigate("stock-structure")
        title = page.locator(".structure-main-head h2")
        expect(title).to_contain_text("ANT · 1M")
        expect(title).to_contain_text("XANT-USDT")
        expect(page.locator(".structure-chart-svg").first).to_be_visible()
        navigate("traditional-structure")
        expect(title).to_contain_text("XAUT · 1d")
        page.go_back()
        expect(title).to_contain_text("XANT-USDT")
        assert page.evaluate("window.sameDocument")
        assert not errors
        browser.close()


def test_legacy_reference_links_redirect_with_query_unchanged():
    with sync_playwright() as p:
        api = p.request.new_context(base_url=BASE_URL)
        for old, new in (("indicators-page", "indicators"), ("structure-page", "structure")):
            for iid in ("xqqq-usdt", "xaut-usdt"):
                query = f"instrument={iid}&timeframe=1w&keep=a%2Fb"
                res = api.get(f"/{old}?{query}", max_redirects=0)
                assert res.status == 307
                assert res.headers["location"] == f"/traditional/{new}?{query}"
        api.dispose()
