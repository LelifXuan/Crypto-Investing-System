"""Browser plugin unavailable; owned Playwright instance, explicit fixtures."""

from automatic_read_support import recover_stale_options, wake_reader
from playwright.sync_api import expect, sync_playwright
from test_btc_bybit_catalog_browser import reading as bybit_reading
from test_btc_derivatives_overview_browser import install
from test_btc_protection_contract_browser import reading
from test_workbench_browser_contract import capture_workbench

from app.services.btc_derivatives.cached_option_price import project_cached_option_price


def test_old_conversion_recovers_automatically_without_losing_independent_readings(base_url):
    old = reading()
    old["data_quality"].pop("option_price")
    old, changed = project_cached_option_price(old)
    assert changed
    projected = old["options"]["maturity_ladder"][0]
    assert projected["atm_iv"] is None  # ATM needs a verified index.
    assert projected["protection_cost"]["put_protection_cost_pct"] is None
    assert projected["skew_25d"]["risk_reversal"] == 0
    assert projected["term_oi_share"] == 1
    state = {"payload": old}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440}, reduced_motion="reduce")
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        install(page, state)
        assert (
            page.goto(base_url + "/btc-derivatives-page", wait_until="domcontentloaded").status
            == 200
        )
        recover_stale_options(page, state, reading(put_delta=-0.50))
        button = page.locator(".btc-audit-toggle")
        button.click()
        row = page.locator(".btc-maturity-table tbody tr").filter(has_text="2026-11-27")
        expect(row.locator("td").nth(8)).to_have_text("50%")
        expect(row.locator("td").nth(9)).to_have_text("—")
        expect(row.locator("td").nth(10)).to_contain_text("期限 OI 100%")
        capture_workbench(page, "option-price-outside-delta-band")
        button.focus()
        state["next"] = reading()
        with page.expect_response(
            lambda response: "/api/v1/btc-derivatives/dashboard" in response.url
        ):
            wake_reader(page)
        expect(row.locator("td").nth(8)).to_have_text("50%")
        expect(row.locator("td").nth(7)).to_contain_text("0%")
        expect(row.locator("td").nth(9)).to_contain_text("1.25%")
        expect(button).to_be_focused()
        expect(button).to_have_attribute("aria-expanded", "true")
        capture_workbench(page, "option-price-recovered")
        assert state["refreshes"] == 1
        assert not errors
        browser.close()


def test_native_stablecoin_strikes_are_never_shown_as_usd(base_url):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440}, reduced_motion="reduce")
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        install(page, {"payload": bybit_reading()})
        assert (
            page.goto(base_url + "/btc-derivatives-page", wait_until="domcontentloaded").status
            == 200
        )
        page.locator(".btc-audit-toggle").click()
        row = page.locator(".btc-maturity-table tbody tr").filter(has_text="2026-11-27")
        expect(row.locator("td").nth(5)).to_have_text("80,000 USDT")
        expect(row.locator("td").nth(4)).to_contain_text("80,000 USDT")
        expect(row.locator("td").nth(6)).to_contain_text("80,000 USDT")
        expect(row.locator("td").nth(9)).to_contain_text("1.25%")
        capture_workbench(page, "option-price-native-usdt")
        page.set_viewport_size({"width": 1280, "height": 800})
        capture_workbench(page, "option-price-native-usdt-1280")
        assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
        assert not errors
        browser.close()
