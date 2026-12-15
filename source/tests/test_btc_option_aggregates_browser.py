"""Browser plugin unavailable; exercise partial aggregate reading via Playwright."""

from dataclasses import replace

import pytest
from automatic_read_support import recover_stale_options, wake_reader
from playwright.sync_api import expect, sync_playwright
from test_btc_derivatives_overview_browser import install
from test_btc_derivatives_wall_max_pain import _quotes
from test_btc_option_aggregates import aggregate, dashboard, legacy_payload, point
from test_workbench_browser_contract import capture_workbench

from app.services.btc_derivatives.cached_option_aggregates import project_cached_option_aggregates


def history():
    quotes = _quotes()
    quotes[4] = replace(quotes[4], open_interest=None)
    return [
        point(4),
        point(3, version=None),
        point(2, coverage=aggregate(quotes)["ratios"]["coverage"]),
        point(1),
    ]


@pytest.mark.parametrize("force_shrink", [False, True])
def test_partial_side_has_no_false_peak_or_term_share_and_recovers_in_place(base_url, force_shrink):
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
        first = page.locator(".btc-maturity-table tbody tr").first
        second = page.locator(".btc-maturity-table tbody tr").nth(1)
        expect(first.locator("td").nth(6)).to_contain_text("$80,000")
        expect(second.locator("td").last).to_contain_text("期限 OI 50%")
        toggle = page.locator(".btc-audit-toggle")
        toggle.click()
        page.wait_for_function("""() => window.Chart?.getChart(document.getElementById(
            'btc-chart-options_risk_premium_history-sentiment'))?.width>0""")
        series = page.evaluate("""() => Chart.getChart(document.getElementById(
            'btc-chart-options_risk_premium_history-sentiment')).data.datasets.map(
            row=>({label:row.label,data:row.data,spanGaps:row.spanGaps}))""")
        oi = next(s for s in series if s["label"] == "Put/Call OI")
        volume = next(s for s in series if s["label"] == "Put/Call Volume")
        assert oi["data"] == [0.8, None, None, 0.8] and oi["spanGaps"] is False
        assert volume["data"] == [32 / 45, None, 32 / 45, 32 / 45] and volume["spanGaps"] is False
        capture_workbench(page, "option-aggregates-complete-history-gaps")
        page.set_viewport_size({"width": 1280, "height": 800})
        # Let the resized viewport and fonts settle before recording scroll state.
        page.evaluate("""async () => {
          await document.fonts.ready;
          await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        }""")
        wrap = page.locator(".btc-maturity-table-wrap")
        position = wrap.evaluate(
            """(el, grow) => {
            if (grow) {
                // Simulate wider previous content; replacement can legitimately
                // reduce the range to which the browser can restore scrollLeft.
                const spacer = document.createElement('div');
                spacer.style.width = `${el.clientWidth + 300}px`;
                spacer.style.height = '1px';
                el.append(spacer);
            }
            el.scrollLeft = 150;
            return el.scrollLeft;
        }""",
            force_shrink,
        )
        assert position > 0
        toggle.focus()
        state["next"] = dashboard("open_interest", history=history()).model_dump(mode="json")
        with page.expect_response(
            lambda response: "/api/v1/btc-derivatives/dashboard" in response.url
        ):
            wake_reader(page)
        expect(first.locator("td").nth(6)).to_have_text("—")
        expect(first.locator("td").nth(4)).to_contain_text("$80,000")
        expect(second.locator("td").nth(6)).to_contain_text("$80,000")
        expect(first.locator("td").last).to_have_text("部分可用")
        assert first.locator("td").last.locator("small").count() == 0
        assert second.locator("td").last.locator("small").count() == 0
        expect(first.locator("td").nth(9)).to_contain_text("2%")
        expect(toggle).to_be_focused()
        expect(toggle).to_have_attribute("aria-expanded", "true")
        actual, limit = wrap.evaluate("el => [el.scrollLeft, el.scrollWidth - el.clientWidth]")
        if force_shrink:
            assert limit < position
        assert actual == min(position, limit)
        position = actual
        capture_workbench(page, "option-aggregates-partial-call-1280")
        state["next"] = complete
        with page.expect_response(
            lambda response: "/api/v1/btc-derivatives/dashboard" in response.url
        ):
            wake_reader(page)
        expect(first.locator("td").nth(6)).to_contain_text("$80,000")
        expect(second.locator("td").last).to_contain_text("期限 OI 50%")
        expect(toggle).to_be_focused()
        actual, limit = wrap.evaluate("el => [el.scrollLeft, el.scrollWidth - el.clientWidth]")
        assert actual == min(position, limit)
        assert not errors and not state.get("refreshes")
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        browser.close()


def test_old_denominator_claims_are_not_displayed_as_complete_observations(base_url):
    payload, refresh = project_cached_option_aggregates(legacy_payload())
    assert refresh
    term = payload["options"]["maturity_ladder"][0]
    assert term["put_wall"] is None and term["call_wall"] is None
    assert term["total_oi"] is None and term["term_oi_share"] is None
    assert term["max_pain"] == "80000"
    assert term["atm_iv"] == 0.5
    assert term["protection_cost"]["put_protection_cost_pct"] == 0.02
    state = {"payload": payload}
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
        expect(first.locator("td").last).to_contain_text("期限 OI 50%")
        page.locator(".btc-audit-toggle").click()
        capture_workbench(page, "option-aggregates-legacy-recovered")
        assert not errors
        browser.close()
