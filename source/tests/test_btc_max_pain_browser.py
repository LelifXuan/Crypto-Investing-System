"""Browser plugin unavailable; verify payout gaps through repository Playwright."""

from automatic_read_support import recover_stale_options, wake_reader
from playwright.sync_api import expect, sync_playwright
from test_btc_derivatives_overview_browser import install
from test_btc_max_pain_coverage import dashboard, legacy_payload, point
from test_workbench_browser_contract import capture_workbench

from app.services.btc_derivatives.cached_max_pain import project_cached_max_pain


def history():
    return [point(3, 70000), point(2, 75000, version=None), point(1, 80000)]


def preserved_scroll(wrap, before):
    bounds = wrap.evaluate("""el => ({
        left: el.scrollLeft, maximum: Math.max(0, el.scrollWidth-el.clientWidth)
    })""")
    # Removing an unavailable term-share line can narrow the table. Keeping an
    # out-of-range pixel offset is impossible; an actual reset to zero still fails.
    assert abs(bounds["left"] - min(before, bounds["maximum"])) <= 1, (before, bounds)
    return bounds["left"]


def test_partial_oi_withdraws_only_affected_payout_and_auto_recovers_without_moving_reader(
    base_url,
):
    complete = dashboard(history=history()).model_dump(mode="json")
    state = {"payload": complete}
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
        table = page.locator(".btc-maturity-table")
        first = table.locator("tbody tr").first
        second = table.locator("tbody tr").nth(1)
        expect(first.locator(".btc-max-pain")).to_have_text("$80,000")
        expect(second.locator(".btc-max-pain")).to_have_text("$80,000")
        page.locator(".btc-audit-toggle").click()
        page.wait_for_function("""() => window.Chart?.getChart(
            document.getElementById('btc-chart-key_levels_history'))?.width>0""")
        series = page.evaluate("""() => Chart.getChart(document.getElementById(
            'btc-chart-key_levels_history')).data.datasets.find(d=>d.label==='Max Pain')""")
        assert series["data"] == [70000, None, 80000] and series["spanGaps"] is False
        capture_workbench(page, "max-pain-complete-and-history-gap")
        page.set_viewport_size({"width": 1280, "height": 800})
        wrap = page.locator(".btc-maturity-table-wrap")
        wrap.evaluate("el=>el.scrollLeft=el.scrollWidth")
        position = wrap.evaluate("el=>el.scrollLeft")
        assert position > 0
        toggle = page.locator(".btc-audit-toggle")
        toggle.focus()
        state["next"] = dashboard(True, history=history()).model_dump(mode="json")
        with page.expect_response(
            lambda response: "/api/v1/btc-derivatives/dashboard" in response.url
        ):
            wake_reader(page)
        expect(first.locator(".btc-max-pain")).to_have_text("—")
        expect(second.locator(".btc-max-pain")).to_have_text("$80,000")
        expect(first.locator("td").nth(7)).not_to_have_text("—")
        expect(first.locator("td").last).to_contain_text("部分可用")
        expect(second.locator("td").last).not_to_contain_text("部分可用")
        expect(first.locator("td").nth(9)).to_contain_text("2%")
        expect(page.locator('[data-axis="hedge_cost"]')).to_have_attribute("data-available", "true")
        expect(toggle).to_be_focused()
        expect(toggle).to_have_attribute("aria-expanded", "true")
        position = preserved_scroll(wrap, position)
        capture_workbench(page, "max-pain-partial-oi-1280")
        state["next"] = complete
        with page.expect_response(
            lambda response: "/api/v1/btc-derivatives/dashboard" in response.url
        ):
            wake_reader(page)
        expect(first.locator(".btc-max-pain")).to_have_text("$80,000")
        expect(toggle).to_be_focused()
        preserved_scroll(wrap, position)
        assert not errors and not state.get("refreshes")
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        browser.close()


def test_legacy_max_pain_is_withdrawn_until_a_verified_snapshot_recovers(base_url):
    view, refresh = project_cached_max_pain(legacy_payload())
    assert refresh
    term = view["options"]["maturity_ladder"][0]
    assert term["max_pain"] is None
    assert term["max_pain_evidence"]["reason"] == "unverified_oi_coverage"
    assert term["put_wall"] == "80000" and term["total_oi"] == "200"
    assert term["atm_iv"] == 0.5
    assert term["protection_cost"]["put_protection_cost_pct"] == 0.02
    state = {"payload": view}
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
        recover_stale_options(page, state, dashboard(history=history()).model_dump(mode="json"))
        first = page.locator(".btc-maturity-table tbody tr").first
        expect(first.locator("td").nth(4)).to_contain_text("$80,000")
        expect(first.locator("td").nth(6)).to_contain_text("$80,000")
        expect(first.locator(".btc-max-pain")).to_have_text("$80,000")
        expect(first.locator("td").nth(8)).to_have_text("50%")
        expect(first.locator("td").nth(9)).to_contain_text("2%")
        page.locator(".btc-audit-toggle").click()
        capture_workbench(page, "max-pain-legacy-recovered")
        assert not errors
        browser.close()
