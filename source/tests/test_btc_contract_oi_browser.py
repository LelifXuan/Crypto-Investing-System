"""A real native comparison is readable without fabricating a legacy window."""

from copy import deepcopy
from datetime import timedelta

from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_btc_contract_oi_history import NOW, comparison_fixture
from test_btc_derivatives_overview_browser import finite_chart, install
from test_btc_futures_visual_browser import visual_payload
from test_workbench_browser_contract import capture_workbench


def test_native_oi_comparison_interval_identity_and_partial_recovery(base_url):
    payload = visual_payload()
    rows = payload["futures"]["rows"]
    rows[0]["oi_comparison"] = comparison_fixture(
        start_at=NOW - timedelta(hours=24, minutes=7), end_value="125.6789"
    )
    # A USD delta without a native quantity/window remains unverified.
    rows[1]["oi_change_pct"] = 1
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
        okx = perps.locator("tr").filter(has_text="OKX")
        expect(okx.locator("[data-oi-change-value]")).to_have_text("25.68%")
        expect(okx.locator(".btc-oi-window")).to_have_text("24h7m")
        expect(okx.locator('[data-futures-field="oi_comparison"]')).to_have_attribute(
            "title", "2026-10-28 07:53 UTC 至 2026-10-29 08:00 UTC · contracts · 来源时间"
        )
        expect(
            perps.locator("tr")
            .filter(has_text="Bybit")
            .locator('[data-futures-field="oi_comparison"]')
        ).to_have_text("—")
        capture_workbench(page, "native-oi-sampled-window")
        state["next"] = deepcopy(state["payload"])
        state["next"]["futures"]["rows"][0]["oi_comparison"] = comparison_fixture()
        wake_reader(page)
        expect(okx.locator("[data-oi-change-value]")).to_have_text("0%")
        # A retained USD notional is independent of the verified native pair.
        state["next"] = deepcopy(state["payload"])
        state["next"]["futures"]["rows"][0]["retained_fields"] = {
            "open_interest_usd": NOW.isoformat()
        }
        wake_reader(page)
        expect(okx.locator("[data-oi-change-value]")).to_have_text("0%")
        # An old native quantity still suppresses the comparison and empty column.
        state["next"] = deepcopy(state["payload"])
        state["next"]["futures"]["rows"][0]["retained_fields"]["native_open_interest"] = (
            NOW.isoformat()
        )
        wake_reader(page)
        expect(perps.locator("thead")).not_to_contain_text("持仓量变化")
        assert details.evaluate("e=>e.open")
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        assert not errors
        browser.close()
