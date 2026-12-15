"""Browser plugin not available; owned Playwright backend with normalized fixtures.

Flow: source-native IV -> percentage display -> legacy read projection -> automatic
recovery, with independent OI and reading state preserved.
"""

from datetime import timedelta

import pytest
from automatic_read_support import recover_stale_options, wake_reader
from playwright.sync_api import expect, sync_playwright
from test_btc_derivatives_overview_browser import install
from test_btc_option_iv import OPTION_SNAPSHOT_AT, quote, set_quote_prices
from test_workbench_browser_contract import capture_workbench

from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope
from app.services.btc_derivatives.cached_iv_projection import project_cached_iv
from app.services.btc_derivatives.service import BtcDerivativesService
from app.services.btc_derivatives.snapshot_clock import SNAPSHOT_CLOCK_VERSION


def reading(provider="deribit", value="2.5"):
    now = OPTION_SNAPSHOT_AT
    rows = []
    for side, delta in (("call", 0.25), ("put", -0.25)):
        row = quote(provider, value)
        row.option_type = side
        parts = row.instrument.split("-")
        parts[4 if provider == "okx" else 3] = "C" if side == "call" else "P"
        row.instrument = "-".join(parts)
        row.delta, row.open_interest, row.volume_24h = delta, 100, 10
        set_quote_prices(row, 900, 1000, 950, now)
        rows.append(row)
    return (
        BtcDerivativesService()
        .build_dashboard(
            live_snapshot=LiveSnapshotEnvelope(
                snapshot_state="live",
                options=rows,
                data_timestamp=now,
                data_clock_version=SNAPSHOT_CLOCK_VERSION,
                primary_option_provider=provider,
            ),
            expiry_mode="fixed",
            expiry="2026-11-27",
        )
        .model_dump(mode="json")
    )


def iv_chart_reading(page):
    canvas = page.locator("#btc-chart-strike_surface")
    canvas.scroll_into_view_if_needed()
    page.wait_for_function("""() => Chart.getChart(document.getElementById(
        'btc-chart-strike_surface'))?.width > 0""")
    point = canvas.evaluate("""el => {
        const c=Chart.getChart(el), i=c.data.datasets.findIndex(d=>d.label==='Call IV');
        const dot=c.getDatasetMeta(i).data[0], rect=el.getBoundingClientRect();
        return {x:rect.left+dot.x,y:rect.top+dot.y};
    }""")
    page.mouse.move(point["x"], point["y"])
    page.wait_for_function("""() => Chart.getChart(document.getElementById(
        'btc-chart-strike_surface'))?.tooltip?.dataPoints?.some(p=>p.dataset.label==='Call IV')""")
    return canvas.evaluate("""el => {
        const c=Chart.getChart(el), s=c.scales.y_iv;
        return {raw:c.data.datasets.find(d=>d.label==='Call IV').data,
            ticks:s.ticks.map(t=>t.label),min:s.min,max:s.max,
            tooltip:c.tooltip.body.flatMap(part=>part.lines)};
    }""")


@pytest.mark.parametrize(
    "provider,value,display",
    [
        ("deribit", "2.5", "2.5%"),
        ("okx", "3.5", "350%"),
        ("bybit", "3.5", "350%"),
    ],
)
def test_native_iv_units_are_displayed_without_magnitude_guess(base_url, provider, value, display):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440}, reduced_motion="reduce")
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on(
            "console",
            lambda message: errors.append(message.text) if message.type == "error" else None,
        )
        install(page, {"payload": reading(provider, value)})
        assert (
            page.goto(base_url + "/btc-derivatives-page", wait_until="domcontentloaded").status
            == 200
        )
        page.locator(".btc-audit-toggle").click()
        row = page.locator(".btc-maturity-table tbody tr").filter(has_text="2026-11-27")
        expect(row.locator("td").nth(8)).to_have_text(display)
        chart = iv_chart_reading(page)
        expected = 0.025 if provider == "deribit" else 3.5
        assert chart["raw"] == [expected]
        assert chart["min"] < expected < chart["max"]
        assert all(label.endswith("%") for label in chart["ticks"])
        assert f"Call IV: {expected * 100:.2f}%" in chart["tooltip"]
        assert "Call OI: 100" in chart["tooltip"]
        capture_workbench(page, f"btc-iv-native-unit-{provider}")
        assert not errors
        browser.close()


def test_legacy_iv_disappears_without_dropping_oi_and_recovers_automatically(base_url):
    raw = reading()
    raw["data_quality"]["option_iv"] = {}
    raw["options"]["maturity_ladder"][0]["atm_iv"] = 2.5
    old, changed = project_cached_iv(raw)
    assert changed
    projected = old["options"]["maturity_ladder"][0]
    assert projected["atm_iv"] is None and projected["skew_25d"]["risk_reversal"] is None
    assert projected["protection_cost"]["put_protection_cost_pct"] is None
    assert projected["max_pain"] == "80000"
    surface = old["options"]["charts"]["strike_surface"]["datasets"]
    data = {series["label"]: series["data"] for series in surface}
    assert data["Call OI"] == data["Put OI"] == [100]
    assert data["Call IV"] == data["Put IV"] == [None]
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
        recover_stale_options(page, state, reading(value=None))
        page.locator(".btc-audit-toggle").click()
        row = page.locator(".btc-maturity-table tbody tr").filter(has_text="2026-11-27")
        expect(row.locator("td").nth(7)).to_have_text("—")
        expect(row.locator("td").nth(8)).to_have_text("—")
        expect(row.locator("td").nth(9)).to_have_text("—")
        expect(page.locator(".btc-evidence-grid")).not_to_contain_text("保护成本处于可观察区间")
        expect(page.locator(".btc-evidence-grid")).to_contain_text("保护成本待确认")
        expect(row.locator("td").nth(5)).to_have_text("$80,000")
        page.wait_for_function("""() => {
            const canvas = document.getElementById('btc-chart-strike_surface');
            return window.Chart?.getChart(canvas);
        }""")
        values = page.evaluate("""() => Chart.getChart(document.getElementById(
            'btc-chart-strike_surface')).data.datasets.map(d=>({label:d.label,data:d.data}))""")
        assert any(item["label"] == "Call OI" and item["data"] == [100] for item in values)
        assert all(
            all(value is None for value in item["data"])
            for item in values
            if item["label"] in {"Call IV", "Put IV"}
        )
        assert (
            page.locator("#btc-chart-strike_surface").evaluate(
                "el=>Chart.getChart(el).scales.y_iv.options.display"
            )
            is False
        )
        capture_workbench(page, "btc-iv-missing-independent-oi")
        button = page.locator(".btc-audit-toggle")
        button.focus()
        state["next"] = reading()
        with page.expect_response(
            lambda response: "/api/v1/btc-derivatives/dashboard" in response.url
        ):
            wake_reader(page)
        expect(page.locator("#page-root")).to_have_attribute("data-btc-fetch-state", "idle")
        expect(row.locator("td").nth(8)).to_have_text("2.5%")
        expect(button).to_have_attribute("aria-expanded", "true")
        expect(button).to_be_focused()
        chart = iv_chart_reading(page)
        assert chart["raw"] == [0.025] and "Call IV: 2.50%" in chart["tooltip"]
        capture_workbench(page, "btc-iv-unit-recovered")
        narrow = page.add_style_tag(content="#page-root { max-width: 1100px; }")
        capture_workbench(page, "btc-iv-unit-recovered-narrow")
        assert page.locator("#page-root").evaluate("el => el.scrollWidth <= el.clientWidth")
        narrow.evaluate("el => el.remove()")
        assert state["refreshes"] == 1
        assert not errors
        browser.close()


def test_percent_tooltip_keeps_zero_cost_and_missing_history_distinct(base_url):
    payload = reading()
    chart = payload["options"]["charts"]["options_risk_premium_history"]
    now = OPTION_SNAPSHOT_AT
    chart.update(
        status="ok",
        labels=[(now - timedelta(days=6 - i)).isoformat() for i in range(6)],
        datasets=[
            {
                "label": "Put 保护成本",
                "data": [0, None, 0.0125, 0.02, 0.015, 0.01],
                "value_format": "percent",
                "y_axis_id": "y_cost",
                "style": {"spanGaps": False},
            }
        ],
    )
    chart["metadata"]["data_points"] = 6
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440}, reduced_motion="reduce")
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on(
            "console",
            lambda message: errors.append(message.text) if message.type == "error" else None,
        )
        install(page, {"payload": payload})
        page.goto(base_url + "/btc-derivatives-page", wait_until="domcontentloaded")
        page.locator(".btc-audit-toggle").click()
        canvas = page.locator("#btc-chart-options_risk_premium_history-hedge_cost")
        canvas.scroll_into_view_if_needed()
        page.wait_for_function("""() => Chart.getChart(document.getElementById(
            'btc-chart-options_risk_premium_history-hedge_cost'))?.width > 0""")
        point = canvas.evaluate("""el => {
            const c=Chart.getChart(el), dot=c.getDatasetMeta(0).data[0];
            const rect=el.getBoundingClientRect();
            return {x:rect.left+dot.x,y:rect.top+dot.y};
        }""")
        page.mouse.move(point["x"], point["y"])
        page.wait_for_function("""() => Chart.getChart(document.getElementById(
            'btc-chart-options_risk_premium_history-hedge_cost'))?.tooltip?.opacity > 0""")
        actual = canvas.evaluate("""el => {
            const c=Chart.getChart(el);
            return {data:c.data.datasets[0].data,missing:c.getDatasetMeta(0).data[1].skip,
                spanGaps:c.data.datasets[0].spanGaps,body:c.tooltip.body.flatMap(p=>p.lines)};
        }""")
        assert actual["data"] == [0, None, 0.0125, 0.02, 0.015, 0.01]
        assert actual["missing"] and actual["spanGaps"] is False
        assert "Put 保护成本: 0.00%" in actual["body"]
        capture_workbench(page, "btc-percent-zero-cost-and-history-gap")
        assert not errors
        browser.close()
