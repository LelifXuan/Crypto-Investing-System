"""Production normalizer -> dashboard -> native clock tooltips, local scope and SPA.

Browser plugin unavailable; repository Playwright, caller-owned backend only.
Synthetic raw source facts are explicit; this is not live market coverage.
"""

from copy import deepcopy
from datetime import timedelta

from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_btc_derivatives_overview_browser import install
from test_btc_history_inputs import AS_OF, START, inputs, stamp
from test_btc_scoped_controls_browser import choose
from test_workbench_browser_contract import capture_workbench

from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope, NormalizedPerpSnapshot
from app.services.btc_derivatives.live_service import _empty_dashboard
from app.services.btc_derivatives.sources.history_inputs import normalize_binance_history


def native_payload():
    raw = inputs()
    for row in raw["funding_history"]:
        if (
            stamp(START + timedelta(days=35))
            <= row["fundingTime"]
            < stamp(START + timedelta(days=36))
        ):
            row["fundingRate"] = "-0.0035"
    source = LiveSnapshotEnvelope(
        snapshot_state="live",
        data_timestamp=AS_OF,
        perps=[
            NormalizedPerpSnapshot(
                provider="deribit",
                instrument="BTC-PERPETUAL",
                mark_price="81000",
                collected_at=AS_OF,
                provider_timestamp=AS_OF,
            )
        ],
        price_history=normalize_binance_history(raw, as_of=AS_OF),
    )
    return _empty_dashboard(
        source, expiry_mode="fixed", maturity_bucket="60D", window=None, strike_range_pct="30"
    ).model_dump(mode="json")


def chart(page):
    page.wait_for_function("""() => {
      const el=document.querySelector('#btc-chart-leverage_pressure_timeline');
      const c=window.Chart?.getChart(el);
      return c?.scales.y_price && c?.data.datasets.length
        && c.width > el.parentElement.clientWidth * .85
        && c.chartArea.width > c.width * .8 && c.height > 0;
    }""")
    return page.locator("#btc-chart-leverage_pressure_timeline")


def test_native_daily_history_clock_projection_scope_and_recovery(base_url):
    payload = native_payload()
    state = {"payload": payload}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 2560, "height": 1440}, reduced_motion="reduce")
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.on(
            "console",
            lambda message: errors.append(message.text) if message.type == "error" else None,
        )
        install(page, state)
        response = page.goto(base_url + "/btc-derivatives-page", wait_until="domcontentloaded")
        assert response.status == 200
        canvas = chart(page)
        expect(
            page.locator('[data-chart-id="leverage_pressure_timeline"] .btc-chart-head small')
        ).to_contain_text("Binance · BTC USDT 永续")
        actual = canvas.evaluate("""el=>{
          const c=Chart.getChart(el), i=c.data.labels.indexOf('2026-09-05');
          const labels=c.data.datasets.map(d=>d.label);
          const callbacks=c.options.plugins.tooltip.callbacks;
          return {labels,points:c.data.labels.length,
            rate:c.data.datasets.find(d=>d.label==='日均结算费率').data[i],
            priceClock:callbacks.afterLabel({dataset:c.data.datasets[0],dataIndex:i}),
            oiClock:callbacks.afterLabel({dataset:c.data.datasets[1],dataIndex:i}),
            quote:callbacks.label({dataset:c.data.datasets[0],parsed:{y:c.data.datasets[0].data[i]}})};
        }""")
        assert actual["labels"] == ["BTC 标记价", "Binance OI", "日均结算费率"]
        assert actual["points"] == 30
        assert actual["rate"] == -0.0035  # actual settled daily mean, not a Z score
        assert actual["priceClock"] == "2026-09-05 23:59:59 UTC"
        assert actual["oiClock"] == "2026-09-06 00:00:00 UTC"
        assert actual["quote"] == "BTC 标记价: 81,000.12 USDT"
        choose(page, "btc-window", "短期 30D")
        chart(page)
        page.wait_for_function(
            "Chart.getChart(document.querySelector('#btc-chart-leverage_pressure_timeline'))"
            "?.data.labels.length===30"
        )
        assert canvas.evaluate("""el=>{
          const c=Chart.getChart(el); return c.data.labels[0]==='2026-08-13'
            && c.data.datasets[0].observedAt[0].startsWith('2026-08-13T23:59:59');
        }""")
        capture_workbench(page, "native-history-daily-scope")
        state["next"] = deepcopy(state["payload"])
        state["next"]["futures"]["charts"]["leverage_pressure_timeline"]["datasets"][2]["data"] = [
            None
        ] * actual["points"]
        state["next"]["futures"]["charts"]["leverage_pressure_timeline"]["datasets"][3]["data"] = [
            None
        ] * actual["points"]
        wake_reader(page)
        page.wait_for_function(
            "Chart.getChart(document.querySelector('#btc-chart-leverage_pressure_timeline'))"
            "?.data.datasets.length===2"
        )
        assert canvas.evaluate(
            "el=>{const c=Chart.getChart(el);"
            "return !c.scales.y_funding && c.options.scales.y_oi.ticks.display;}"
        )
        assert canvas.evaluate("el=>Chart.getChart(el).data.labels.length") == 30
        page.locator('[data-shell-action="toggle-tools"]').click()
        page.locator('[data-page-link="knowledge-base"]').click()
        page.wait_for_url("**/knowledge-page")
        expect(canvas).to_have_count(0)
        assert not errors
        browser.close()
