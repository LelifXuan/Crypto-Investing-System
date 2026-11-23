"""No price-only canvas; zero rates remain data and refresh restores the chart."""

from copy import deepcopy

from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_btc_derivatives_overview_browser import install
from test_btc_native_history_browser import chart, native_payload
from test_workbench_browser_contract import capture_workbench


def test_price_only_history_collapses_and_real_derivatives_recover(base_url):
    payload = native_payload()
    timeline = payload["futures"]["charts"]["leverage_pressure_timeline"]
    timeline["metadata"]["history_contract"].update(state="legacy", window_as_of=None)
    payload["data_timestamp"] = "2026-09-12T08:00:00Z"
    for series in timeline["datasets"]:
        if series["label"] != "BTC 价格":
            series["data"] = [None] * len(timeline["labels"])
    state = {"payload": payload}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        install(page, state)
        assert page.goto(base_url + "/btc-derivatives-page").status == 200
        card = page.locator('[data-chart-id="leverage_pressure_timeline"]')
        expect(card.locator("canvas")).to_have_count(0)
        expect(card).to_contain_text("暂无可用持仓和资金费率历史")
        assert card.bounding_box()["height"] < 160
        recovered = deepcopy(payload)
        series = recovered["futures"]["charts"]["leverage_pressure_timeline"]["datasets"]
        series[1]["data"] = ["1234567890"] * len(timeline["labels"])
        series[3]["data"] = ["0"] * len(timeline["labels"])
        series[3]["data"][-1] = "-0.00000863"
        state["payload"] = recovered
        wake_reader(page)
        canvas = chart(page)
        actual = canvas.evaluate("""el=>{
          const c=Chart.getChart(el),d=c.data.datasets.at(-1);
          return {count:c.data.labels.length,last:c.data.labels.at(-1),
            labels:c.data.datasets.map(d=>d.label),
            fee:c.options.plugins.tooltip.callbacks.label({dataset:d,parsed:{y:-0.00000863}}),
            oiTicks:c.options.scales.y_oi.ticks.display};
        }""")
        assert actual["count"] == 30 and actual["last"] == "2026-09-11"
        assert actual["labels"] == ["BTC 标记价", "Binance OI", "日均结算费率"]
        assert actual["fee"] == "日均结算费率: -0.0009%"
        assert actual["oiTicks"]
        capture_workbench(page, "leverage-restored")
        state["payload"] = payload
        wake_reader(page)
        expect(card.locator("canvas")).to_have_count(0)
        assert not errors
        browser.close()
