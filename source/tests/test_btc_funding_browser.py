"""Native periods are data units; no instructional panels or manual maintenance."""

from copy import deepcopy

from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_btc_derivatives_overview_browser import finite_chart, install
from test_btc_futures_visual_browser import visual_payload
from test_workbench_browser_contract import capture_workbench


def test_native_funding_units_and_same_publication_metadata_recovery(base_url):
    payload = visual_payload()
    rows = payload["futures"]["rows"]
    rows[0].update(
        funding_rate=0.0001, funding_period_minutes=480, funding_rate_kind="current_period"
    )
    rows[1].update(
        funding_rate=0.0000125, funding_period_minutes=60, funding_rate_kind="current_period"
    )
    rows[2].update(funding_rate=0.0002, funding_period_minutes=480, funding_rate_kind="accumulated")
    state = {"payload": payload}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440}, reduced_motion="reduce")
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        install(page, state)
        response = page.goto(base_url + "/btc-derivatives-page", wait_until="domcontentloaded")
        assert response.status == 200
        finite_chart(page)
        details = page.locator("[data-futures-details]")
        details.locator("summary").click()
        perps = details.locator('[data-futures-product="perpetual"]')

        def cell(venue):
            return (
                perps.locator("tr")
                .filter(has_text=venue)
                .locator('[data-futures-field="funding_rate"]')
            )

        expect(cell("OKX")).to_contain_text("/8h")
        expect(cell("Bybit")).to_contain_text("/1h")
        expect(cell("Binance")).to_contain_text("8h累计")
        expect(
            details.locator('[data-futures-product="future"] [data-futures-field="funding_rate"]')
        ).to_have_count(0)
        # A read projection can change only metadata without advancing generated_at.
        state["next"] = deepcopy(state["payload"])
        state["next"]["futures"]["rows"][0]["funding_period_minutes"] = None
        wake_reader(page)
        expect(cell("OKX")).to_contain_text("周期未确认")
        expect(cell("OKX").locator("[data-funding-value]")).to_have_text("0.01%")
        state["next"] = deepcopy(state["payload"])
        state["next"]["futures"]["rows"][0].update(funding_period_minutes=240, funding_rate=0)
        wake_reader(page)
        expect(cell("OKX")).to_contain_text("/4h")
        expect(cell("OKX").locator("[data-funding-value]")).to_have_text("0%")
        assert details.evaluate("e=>e.open")
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        capture_workbench(page, "native-funding-periods")
        assert not errors
        browser.close()
