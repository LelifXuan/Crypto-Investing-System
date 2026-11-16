"""A missing option-skew value must not be presented as a balanced market."""

from copy import deepcopy

from playwright.sync_api import expect, sync_playwright
from test_btc_derivatives_overview_browser import install
from test_btc_option_iv import cost_dashboard
from test_workbench_browser_contract import BASE_URL


def test_maturity_table_distinguishes_missing_zero_and_observed_skew(tmp_path):
    original = cost_dashboard(1600).model_dump(mode="json")
    cases = [
        (None, None, "unavailable", "DATA_INSUFFICIENT", "待确认", "—"),
        ("", None, "unavailable", "DATA_INSUFFICIENT", "待确认", "—"),
        (True, None, "unavailable", "DATA_INSUFFICIENT", "待确认", "—"),
        (0, 0, "provider", "BALANCED", "方向平衡", "0%"),
        (0.05, -0.05, "provider", "DOWNSIDE_PROTECTION", "下行保护", "-5%"),
        (-0.05, 0.05, "unavailable", "UPSIDE_DEMAND", "上行需求", "5%"),
    ]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            state = {}
            install(page, state)
            for skew, reversal, source, direction, label, ratio in cases:
                payload = deepcopy(original)
                row = payload["options"]["maturity_ladder"][0]
                row["skew_25d"].update(
                    status="ok", put_call_skew=skew, risk_reversal=reversal, delta_source=source
                )
                state["payload"] = payload
                assert page.goto(f"{BASE_URL}/btc-derivatives-page").status == 200
                first = page.locator(".btc-maturity-table tbody tr").first
                direction_cell = first.locator("td").nth(3).locator(".btc-term-state")
                expect(direction_cell).to_have_attribute("data-state", direction)
                expect(direction_cell).to_have_text(label)
                rr_cell = first.locator("td").nth(7)
                expect(rr_cell).to_contain_text(ratio)
                if reversal is None:
                    expect(rr_cell.locator("small")).to_have_count(0)
                elif source == "unavailable":
                    expect(rr_cell).to_contain_text("Delta 来源待确认")
                if skew is None:
                    page.locator("details").evaluate_all(
                        "items => items.forEach(item => item.open = true)"
                    )
                    guide = page.locator(".page-guide-fab")
                    if guide.count() and guide.get_attribute("aria-expanded") == "false":
                        guide.click()
                    page.screenshot(
                        path=str(tmp_path / "btc-maturity-skew-missing.png"), full_page=True
                    )
            assert not errors
        finally:
            browser.close()
