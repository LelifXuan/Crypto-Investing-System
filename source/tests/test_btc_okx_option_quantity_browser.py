"""Browser plugin unavailable; original clocks and quantity units through Playwright."""

from copy import deepcopy

from automatic_read_support import recover_stale_options, wake_reader
from playwright.sync_api import expect, sync_playwright
from test_btc_derivatives_overview_browser import install
from test_btc_okx_option_quantity import dashboard as make_dashboard
from test_btc_okx_option_quantity import inputs, normalize
from test_workbench_browser_contract import capture_workbench

from app.services.btc_derivatives.cached_option_quantity import project_cached_option_quantity


def reading(*, with_oi=True):
    raw, receipts = inputs()
    for name in ("option_instruments", "option_tickers", "option_summary", "option_open_interest"):
        item = deepcopy(raw[name]["data"][0])
        item["instId"] = item["instId"][:-1] + "C"
        if name == "option_instruments":
            item["optType"] = "C"
        if name == "option_summary":
            item["deltaBS"] = "0.25"
        raw[name]["data"].append(item)
    if not with_oi:
        raw["option_open_interest"]["data"] = []
    return make_dashboard(normalize(raw, receipts)).model_dump(mode="json")


def test_native_btc_oi_recovers_without_replacing_iv_cost_or_reading_state(base_url):
    old = reading()
    old["data_quality"].pop("option_quantity")
    old, changed = project_cached_option_quantity(old)
    assert changed
    projected = old["options"]["maturity_ladder"][0]
    assert projected["max_pain"] is None and projected["total_oi"] is None
    assert projected["atm_iv"] == 0.5
    assert projected["protection_cost"]["put_protection_cost_pct"] == 0.0101
    state = {"payload": old}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440}, reduced_motion="reduce")
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on(
            "console",
            lambda message: errors.append(message.text) if message.type == "error" else None,
        )
        install(page, state)
        assert (
            page.goto(base_url + "/btc-derivatives-page", wait_until="domcontentloaded").status
            == 200
        )
        recover_stale_options(page, state, reading(with_oi=False))
        button = page.locator(".btc-audit-toggle")
        button.click()
        row = page.locator(".btc-maturity-table tbody tr").filter(has_text="2026-11-27")
        expect(row.locator("td").nth(5)).to_have_text("—")
        expect(row.locator("td").nth(8)).to_have_text("50%")
        expect(row.locator("td").nth(9)).to_contain_text("1.01%")
        expect(row.locator("td").nth(9)).to_contain_text("流动性可用")
        capture_workbench(page, "okx-option-quantity-awaiting-oi")
        narrow = page.add_style_tag(content="#page-root { max-width: 1100px; }")
        table = page.locator(".btc-maturity-table-wrap")
        table.evaluate("el=>el.scrollLeft=120")
        scroll = table.evaluate("el=>el.scrollLeft")
        assert scroll > 0
        button.focus()
        state["next"] = reading()
        with page.expect_response(
            lambda response: "/api/v1/btc-derivatives/dashboard" in response.url
        ):
            wake_reader(page)
        expect(row.locator("td").nth(5)).to_have_text("$80,000")
        expect(row.locator("td").nth(8)).to_have_text("50%")
        expect(row.locator("td").nth(9)).to_contain_text("1.01%")
        expect(row.locator("td").nth(9)).to_contain_text("流动性可用")
        expect(row.locator("td").nth(10)).to_contain_text("期限 OI 100%")
        expect(button).to_be_focused()
        expect(button).to_have_attribute("aria-expanded", "true")
        assert table.evaluate("el=>el.scrollLeft") == scroll
        canvas = page.locator("#btc-chart-strike_surface")
        canvas.scroll_into_view_if_needed()
        page.wait_for_function(
            """() => window.Chart?.getChart(
              document.querySelector('#btc-chart-strike_surface'))?.data.datasets.some(
                ds=>ds.label==='Put OI' && ds.data[0]===0.5)"""
        )
        assert (
            page.evaluate(
                """() => Chart.getChart(document.querySelector(
                  '#btc-chart-strike_surface')).options.scales.y_oi.title.text"""
            )
            == "BTC"
        )
        capture_workbench(page, "okx-option-quantity-recovered-narrow")
        assert page.locator("#page-root").evaluate("el => el.scrollWidth <= el.clientWidth")
        narrow.evaluate("el => el.remove()")
        capture_workbench(page, "okx-option-quantity-recovered")
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        assert state["refreshes"] == 1
        assert not errors
        browser.close()
