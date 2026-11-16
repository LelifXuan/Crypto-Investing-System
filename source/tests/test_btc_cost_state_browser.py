"""Browser plugin unavailable; Playwright checks the actual research readouts."""

from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_btc_derivatives_overview_browser import install
from test_btc_option_iv import cost_dashboard
from test_workbench_browser_contract import capture_workbench


def test_neutral_cost_and_observed_oi_peaks_survive_automatic_read(base_url):
    payload = cost_dashboard(1600).model_dump(mode="json")
    state = {"payload": payload}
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
        cost = page.locator('[data-axis="hedge_cost"]')
        expect(cost).to_have_attribute("data-available", "true")
        expect(cost).to_contain_text("Put 保护报价估算 2%")
        expect(cost).to_contain_text("暂不评价贵便宜")
        row = page.locator(".btc-maturity-table tbody tr").first
        expect(page.locator(".btc-maturity-table thead")).to_contain_text("Put OI 峰值")
        expect(row.locator("td").nth(4)).to_have_text("$80,000 OI 100%")
        expect(row.locator("td").nth(6)).to_have_text("$80,000 OI 100%")
        expect(row.locator("td").nth(9)).to_contain_text("2%")
        text = page.locator(".btc-maturity-table").inner_text()
        assert not any(value in text for value in ("强度", "集群", "可信", "有效墙"))
        toggle = page.locator(".btc-audit-toggle")
        toggle.click()
        capture_workbench(page, "cost-and-peaks")
        page.set_viewport_size({"width": 1280, "height": 800})
        table = page.locator(".btc-maturity-table-wrap")
        table.evaluate("el=>el.scrollLeft=120")
        position = table.evaluate("el=>el.scrollLeft")
        assert position > 0
        toggle.focus()
        updated = cost_dashboard(1600).model_dump(mode="json")
        updated["options"]["maturity_ladder"][0].update(
            put_wall=None, put_wall_concentration=None, data_status="partial"
        )
        state["next"] = updated
        with page.expect_response(
            lambda response: "/api/v1/btc-derivatives/dashboard" in response.url
        ):
            wake_reader(page)
        expect(row.locator("td").nth(4)).to_have_text("—")
        expect(cost).to_have_attribute("data-available", "true")
        expect(toggle).to_have_attribute("aria-expanded", "true")
        expect(toggle).to_be_focused()
        assert table.evaluate("el=>el.scrollLeft") == position
        capture_workbench(page, "cost-and-peaks-partial-1280")
        assert not errors and not state.get("refreshes")
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        browser.close()
