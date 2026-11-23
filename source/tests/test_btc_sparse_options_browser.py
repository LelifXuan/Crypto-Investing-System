"""Sparse option observations, current levels and reversible chart transitions."""

import os
from copy import deepcopy
from pathlib import Path

from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_btc_derivatives_overview_browser import install
from test_btc_scoped_controls_browser import scoped_payload
from test_workbench_browser_contract import BASE_URL


def sparse_payload():
    payload = scoped_payload()
    payload["data_timestamp"] = "2026-11-19T05:00:00Z"
    chart = payload["options"]["charts"]["options_risk_premium_history"]
    # A long funding-only label list must not count as option history.
    chart["labels"] = [f"2026-06-{index + 1:02d}" for index in range(20)] + [
        "2026-11-18T03:52:00Z",
        "2026-11-19T04:47:00Z",
    ]
    chart["datasets"] = [
        {"label": label, "data": [None] * 20 + values, "value_format": fmt}
        for label, values, fmt in [
            ("25D Skew", [0.05, 0], "raw"),
            ("Put/Call OI", [1.028, 0.935], "ratio"),
            ("Put/Call Volume", [0.89, 0.43], "ratio"),
            ("Call 保护成本", [0.0217, 0.0228], "percent"),
            ("Put 保护成本", [0.0296, 0.0301], "percent"),
            ("借记价差成本", [None, 0.0151], "percent"),
        ]
    ]
    chart["metadata"]["data_points"] = len(chart["labels"])
    payload["options"]["charts"]["key_levels_history"].update(
        status="data_insufficient",
        labels=[],
        datasets=[],
        empty_reason="真实关键价位历史仍在积累中。",
    )
    payload["options"]["maturity_ladder"] = [
        {
            "expiry": "2026-12-25",
            "dte": 36,
            "maturity_band": "near_term",
            "put_wall": 90000,
            "max_pain": 100000,
            "call_wall": 110000,
            "data_status": "ok",
        }
    ]
    return payload


def screenshot(page, name):
    folder = Path(os.getenv("WORKBENCH_SCREENSHOT_DIR", "reports/btc-sparse-options"))
    folder.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(folder / f"{name}.png"), full_page=True)


def test_sparse_values_use_observed_columns_and_current_levels_then_recover_to_chart():
    payload = sparse_payload()
    original = deepcopy(payload)
    state = {"payload": payload}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on(
            "console",
            lambda message: errors.append(message.text) if message.type == "error" else None,
        )
        install(page, state)
        assert page.goto(BASE_URL + "/btc-derivatives-page").status == 200
        sentiment = page.locator('[data-risk-chart-view="sentiment"]')
        cost = page.locator('[data-risk-chart-view="hedge_cost"]')
        expect(sentiment.locator(".btc-risk-snapshot-table thead th")).to_have_count(3)
        expect(cost.locator(".btc-risk-snapshot-table thead th")).to_have_count(3)
        assert sentiment.locator("canvas").count() == cost.locator("canvas").count() == 0
        assert "2026-06" not in sentiment.inner_text()
        expect(sentiment.locator(".btc-chart-head small")).to_contain_text("2 个数据点")
        expect(cost).to_contain_text("3.01%")
        expect(sentiment.locator("tbody tr").first.locator("td").last).to_have_text("0")
        assert cost.bounding_box()["height"] < 300
        levels = page.locator('[data-chart-id="key_levels_history"]')
        expect(levels.locator("h2")).to_have_text("当前关键价位")
        expect(levels.locator("[data-current-key-levels]")).to_contain_text("100,000")
        assert "仍在积累" not in levels.inner_text()
        assert levels.bounding_box()["height"] < 260
        screenshot(page, "sparse-current-levels")

        dense = deepcopy(payload)
        chart = dense["options"]["charts"]["options_risk_premium_history"]
        chart["labels"] = [f"2026-11-{day:02d}" for day in range(15, 20)]
        for series in chart["datasets"]:
            series["data"] = [series["data"][-1]] * 5
        state["payload"] = dense
        wake_reader(page)
        canvas = sentiment.locator("canvas")
        expect(canvas).to_have_count(1)
        page.wait_for_function("""() => {
          const el=document.querySelector('[data-risk-chart-view="sentiment"] canvas');
          return window.Chart?.getChart(el)?.data.labels.length === 5;
        }""")
        canvas.evaluate("el=>window.__sparseTransitionCanvas=el")
        assert sentiment.bounding_box()["height"] < 430
        state["payload"] = payload
        wake_reader(page)
        expect(sentiment.locator(".btc-risk-snapshot-table")).to_be_visible()
        assert page.evaluate("Chart.getChart(window.__sparseTransitionCanvas) === undefined")
        assert payload == original
        page.set_viewport_size({"width": 720, "height": 1000})
        assert not page.evaluate("document.documentElement.scrollWidth > innerWidth + 1")
        screenshot(page, "sparse-narrow")
        missing = deepcopy(payload)
        missing["options"]["maturity_ladder"] = []
        state["payload"] = missing
        wake_reader(page)
        expect(levels.locator("[data-current-key-levels]")).to_have_count(0)
        expect(levels.locator(".btc-chart-empty")).to_be_visible()
        assert levels.bounding_box()["height"] < 240
        assert not errors, errors
        browser.close()
