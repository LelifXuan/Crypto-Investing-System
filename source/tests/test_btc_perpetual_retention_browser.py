"""Browser plugin not available: own backend and repository Playwright.

Open contracts -> inspect product-specific data -> automatic updates retain
each table's scroll and focus -> old values stay hidden -> navigate away.
"""

from copy import deepcopy
from datetime import datetime, timezone

from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_btc_contract_oi_history import comparison_fixture
from test_btc_derivatives_overview_browser import finite_chart, install
from test_btc_futures_visual_browser import visual_payload
from test_workbench_browser_contract import capture_workbench, reveal_tools


def test_contract_groups_keep_applicable_values_and_reading_position(base_url):
    payload = visual_payload()
    old = "2026-10-24T11:55:00Z"
    payload["futures"]["rows"][0]["retained_fields"] = {"open_interest_usd": old}
    for index in range(32):
        payload["futures"]["rows"].append(
            {
                "exchange": "deribit",
                "instrument": f"BTC-TERM-{index}",
                "expiry": "2026-12-25",
                "mark_price": "100",
                "open_interest_usd": "1000",
                "basis_pct": 0.01,
                "timestamp": old,
                "normalization_version": "futures-oi.v2",
            }
        )
    state = {"payload": payload}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440}, reduced_motion="reduce")
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        install(page, state)
        response = page.goto(base_url + "/btc-derivatives-page", wait_until="domcontentloaded")
        assert response.status == 200
        finite_chart(page)
        details = page.locator("[data-futures-details]")
        summary = details.locator("summary")
        summary.focus()
        summary.press("Enter")
        perps = details.locator('[data-futures-product="perpetual"]')
        dated = details.locator('[data-futures-product="future"]')
        expect(perps.locator("thead")).to_contain_text("资金费率")
        expect(dated.locator("thead")).not_to_contain_text("资金费率")
        expect(details.locator('[data-futures-field="oi_comparison"]')).to_have_count(0)
        old_cell = (
            perps.locator("tr")
            .filter(has_text="OKX")
            .locator('[data-futures-field="open_interest_usd"]')
        )
        expect(old_cell).to_have_text("—")
        expect(old_cell).to_have_attribute("data-field-state", "unavailable")
        expect(perps).not_to_contain_text("旧值")
        # Only current amounts enter the comparison chart; the retained venue is
        # still part of the coverage denominator but its amount stays hidden.
        expect(page.locator('[data-oi-provider="okx"]')).to_have_count(0)
        expect(page.locator('[data-oi-currency="USD"]')).to_contain_text("0/1")
        expect(page.locator('[data-oi-currency="USDT"]')).to_contain_text("1/2")
        scroll = dated.locator(".btc-table-wrap")
        scroll.evaluate("e=>e.scrollTop=420")
        initial = scroll.evaluate("e=>e.scrollTop")
        assert initial == 420
        for index in range(5):
            state["next"] = deepcopy(state["payload"])
            state["next"]["generated_at"] = datetime.now(timezone.utc).isoformat()
            state["next"]["futures"]["rows"][1]["mark_price"] = str(101 + index)
            wake_reader(page)
            expect(
                perps.locator("tr")
                .filter(has_text="Bybit")
                .locator('[data-futures-field="mark_price"]')
            ).to_have_text(f"{101 + index} USDT")
            expect(summary).to_be_focused()
            assert scroll.evaluate("e=>e.scrollTop") == initial
            assert details.evaluate("e=>e.open")
        state["next"] = deepcopy(state["payload"])
        state["next"]["futures"]["rows"][0].pop("retained_fields")
        state["next"]["futures"]["rows"][0]["oi_change_pct"] = 0
        state["next"]["futures"]["rows"][0]["oi_comparison"] = comparison_fixture()
        wake_reader(page)
        expect(old_cell).to_have_attribute("data-field-state", "ready")
        expect(old_cell).to_have_text("$6,000,000,000")
        expect(perps.locator("thead")).to_contain_text("持仓量变化")
        expect(
            perps.locator("tr").filter(has_text="OKX").locator("[data-oi-change-value]")
        ).to_have_text("0%")
        expect(page.locator('[data-oi-provider="okx"]')).to_have_count(1)
        capture_workbench(page, "contract-retention-groups")
        reveal_tools(page)
        page.locator('[data-page-link="knowledge-base"]').click()
        expect(page.locator(".knowledge-sections")).to_be_visible()
        assert not errors
        browser.close()
