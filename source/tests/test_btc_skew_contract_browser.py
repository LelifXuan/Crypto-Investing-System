"""Browser plugin not available; owned Playwright backend and deterministic inputs.

Flow: incomplete selected term -> automatic recovery -> same-expiry RR appears,
with the original table disclosure and the independent history series preserved.
"""

from datetime import datetime, timedelta

from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_btc_derivatives_overview_browser import install
from test_btc_derivatives_skew_fallback import dashboard
from test_workbench_browser_contract import capture_workbench

from app.services.btc_derivatives.chart_builder import build_consolidated_dashboard_charts
from app.services.btc_derivatives.option_iv import IV_VERSION
from app.services.btc_derivatives.skew_contract import SKEW_VERSION


def payload(complete=False, samples=4):
    result = dashboard(complete).model_dump(mode="json")
    now = datetime.fromisoformat(result["data_timestamp"])
    points = [
        {
            "timestamp": (now - timedelta(days=i)).isoformat(),
            "skew_25d": 0.1,
            "skew_25d_source": "provider" if i != 1 else "cross_expiry",
            "skew_25d_contract_version": SKEW_VERSION if i != 1 else None,
            "option_iv_contract_version": IV_VERSION if i != 1 else None,
            "put_call_oi_ratio": 1.5,
        }
        for i in range(samples - 1, -1, -1)
    ]
    charts = build_consolidated_dashboard_charts(
        price_history=[],
        futures_rows=[],
        basis_points=[],
        atm_iv_points=[],
        strike_rows=[],
        history=[],
        risk_history=points,
        spot_price=63000,
        call_wall=None,
        put_wall=None,
        max_pain=None,
    )["charts"]
    chart = charts["options_risk_premium_history"]
    chart["metadata"] = {
        **result["options"]["charts"]["options_risk_premium_history"]["metadata"],
        **chart["metadata"],
        "data_points": len(points),
    }
    result["options"]["charts"]["options_risk_premium_history"] = chart
    return result


def test_selected_term_recovers_without_stitching_or_losing_reading_state(base_url):
    state = {"payload": payload()}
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
        page.locator(".btc-audit-toggle").click()
        table = page.locator(".btc-maturity-table")
        selected = table.locator("tbody tr").filter(has_text="2026-09-25")
        other = table.locator("tbody tr").filter(has_text="2026-08-28")
        expect(selected.locator("td").nth(7)).to_have_text("—")
        expect(selected.locator(".btc-term-state")).to_have_text("待确认")
        expect(other.locator("td").nth(7)).to_contain_text("-10%")
        capture_workbench(page, "btc-25d-incomplete-selected-term")
        button = page.locator(".btc-audit-toggle")
        button.focus()
        state["next"] = payload(True)
        with page.expect_response(
            lambda response: "/api/v1/btc-derivatives/dashboard" in response.url
        ):
            wake_reader(page)
        expect(page.locator("#page-root")).to_have_attribute("data-btc-fetch-state", "idle")
        expect(selected.locator("td").nth(7)).to_contain_text("-10%")
        expect(selected.locator(".btc-term-state")).to_have_text("下行保护")
        expect(button).to_be_focused()
        expect(button).to_have_attribute("aria-expanded", "true")
        page.wait_for_function("""() => {
            const id = 'btc-chart-options_risk_premium_history-sentiment';
            return window.Chart?.getChart(document.getElementById(id));
        }""")
        data = page.evaluate("""() => Chart.getChart(document.querySelector(
            '#btc-chart-options_risk_premium_history-sentiment')).data.datasets.map(
            row => ({label:row.label,data:row.data,spanGaps:row.spanGaps}))""")
        skew = next(row for row in data if row["label"] == "25D Skew")
        oi = next(row for row in data if row["label"] == "Put/Call OI")
        assert skew["data"] == [0.1, 0.1, None, 0.1] and skew["spanGaps"] is False
        assert oi["data"] == [1.5] * 4
        capture_workbench(page, "btc-25d-recovered-same-term")
        page.set_viewport_size({"width": 1280, "height": 800})
        capture_workbench(page, "btc-25d-recovered-same-term-1280")
        assert not errors
        browser.close()


def test_sparse_history_keeps_unverified_point_empty_in_snapshot_table(base_url):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440}, reduced_motion="reduce")
        install(page, {"payload": payload(samples=3)})
        page.goto(base_url + "/btc-derivatives-page", wait_until="domcontentloaded")
        card = page.locator('[data-risk-chart-view="sentiment"]')
        expect(card.locator("table")).to_be_visible()
        row = card.locator("tbody tr").filter(has_text="25D Skew")
        expect(row.locator("td")).to_have_text(["25D Skew", "0.1", "—", "0.1"])
        assert card.locator("canvas").count() == 0
        capture_workbench(page, "btc-25d-sparse-history-gap")
        browser.close()
