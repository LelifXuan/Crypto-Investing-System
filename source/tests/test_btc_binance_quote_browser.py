"""Synthetic packets -> DTO -> currency groups, native fallback and automatic reads.

Browser plugin not available; repository Playwright, owned backend only.
"""

from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_btc_binance_funding_browser import payload
from test_btc_derivatives_overview_browser import install
from test_btc_native_history_browser import chart
from test_workbench_browser_contract import capture_workbench, reveal_tools


def mixed_payload():
    result = payload(8)
    result["futures"]["rows"].append(
        {
            "exchange": "deribit",
            "instrument": "BTC-PERPETUAL",
            "timestamp": result["data_timestamp"],
            "normalization_version": "futures-oi.v2",
            "open_interest_usd": "2000000",
            "mark_price": "80001",
        }
    )
    return result


def test_quote_groups_and_native_quantity_recover_without_mixed_totals(base_url):
    state = {"payload": mixed_payload()}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440}, reduced_motion="reduce")
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        install(page, state)
        assert (
            page.goto(base_url + "/btc-derivatives-page", wait_until="domcontentloaded").status
            == 200
        )
        chart(page)
        visual = page.locator('[data-futures-view="oi"]')
        expect(visual.locator('[data-oi-currency="USD"]')).to_contain_text("$2M")
        expect(visual.locator('[data-oi-currency="USDT"]')).to_contain_text("8M USDT")
        expect(visual).not_to_contain_text("$10M")
        details = page.locator("[data-futures-details]")
        details.locator("summary").click()
        row = details.locator("tr").filter(has_text="Binance")
        expect(row.locator('[data-futures-field="mark_price"]')).to_have_text("80,000 USDT")
        expect(row.locator('[data-futures-field="open_interest_quote"]')).to_have_text(
            "8,000,000 USDT"
        )
        expect(row).to_contain_text("/8h")
        capture_workbench(page, "quote-groups-desktop")
        for stage in ("native", "zero", "recovered"):
            next_payload = mixed_payload()
            if stage == "native":
                next_payload["futures"]["rows"][0]["open_interest_quote"] = None
            if stage == "zero":
                next_payload["futures"]["rows"][0]["open_interest_quote"] = "0"
            state["next"] = next_payload
            wake_reader(page)
            if stage == "native":
                expect(row.locator('[data-futures-field="native_open_interest"]')).to_have_text(
                    "100 BTC"
                )
                expect(visual.locator('[data-oi-currency="USDT"]')).to_contain_text("已覆盖 0/1")
            else:
                expect(row.locator('[data-futures-field="open_interest_quote"]')).to_have_text(
                    "0 USDT" if stage == "zero" else "8,000,000 USDT"
                )
            assert details.evaluate("e=>e.open")
        page.set_viewport_size({"width": 1280, "height": 800})
        capture_workbench(page, "quote-groups-1280")
        assert page.locator("#btc-refresh").count() == 0
        reveal_tools(page)
        page.locator('[data-page-link="knowledge-base"]').click()
        page.wait_for_url("**/knowledge-page")
        expect(page.locator("[data-futures-details]")).to_have_count(0)
        assert not errors
        browser.close()
