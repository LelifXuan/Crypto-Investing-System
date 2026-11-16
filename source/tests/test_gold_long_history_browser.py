"""Long-history indicators use real data while charts keep a readable window."""

import copy
import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from playwright.sync_api import expect, sync_playwright
from test_gold_direction_card import LONG_PAYLOAD, _route_gold

from app.api.v1.endpoints.gold import _compute_ema, _compute_rsi
from app.quant.indicators import ema_series


def test_gold_long_vegas_history_and_bounded_visible_window(base_url, tmp_path):
    rows = []
    for index in range(900):
        close = Decimal(f"{2000 + index * 0.05 + 8 * math.sin(index / 13):.8f}")
        rows.append(
            {
                "ts_open": (datetime(2022, 1, 1, tzinfo=UTC) + timedelta(days=index)).isoformat(),
                "open": str(close),
                "high": str(close + 1),
                "low": str(close - 1),
                "close": str(close),
                "volume": "42",
                "source": "synthetic:gold",
            }
        )
    payload = copy.deepcopy(LONG_PAYLOAD)
    payload["chart_series_or_chart_token"] = {
        "snapshot_id": "gfixture",
        "path": "/api/v1/gold/workbench/charts/gfixture",
        "count": len(rows),
        "history_interrupted": True,
    }
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/api/v1/**", lambda route: route.fulfill(json={}))
            _route_gold(page, payload)
            page.route(
                "**/api/v1/gold/workbench/charts/**",
                lambda route: route.fulfill(json={"candles": rows}),
            )
            page.goto(f"{base_url}/gold-allocation-page", wait_until="domcontentloaded")
            page.wait_for_function(
                """() => window.Chart && ['price','vegas','rsi'].every(
                  id => window.Chart.getChart(document.getElementById(`gold-canvas-${id}`)))""",
                timeout=30000,
            )
            values = page.evaluate(
                """() => {
                  const get = id => window.Chart.getChart(
                    document.getElementById(`gold-canvas-${id}`));
                  return {labels:get('price').data.labels,
                          ema20:get('price').data.datasets[3].data,
                          vegas676:get('vegas').data.datasets[4].data,
                          rsi:get('rsi').data.datasets[0].data};
                }"""
            )
            assert len(values["labels"]) == 220
            assert values["labels"][0] == rows[-220]["ts_open"]
            closes = [Decimal(row["close"]) for row in rows]
            assert values["vegas676"][-1] == pytest.approx(
                float(ema_series(closes, 676).series[-1])
            )
            decision_closes = [float(value) for value in closes[-220:]]
            assert values["ema20"][-1] == pytest.approx(_compute_ema(decision_closes, 20))
            assert values["rsi"][-1] == pytest.approx(_compute_rsi(decision_closes, 14))
            expect(page.locator("#gold-chart-vegas")).to_contain_text("预热")
            note = page.locator(".gold-chart-history-note")
            expect(note).to_contain_text("最近连续")
            note_bounds = note.bounding_box()
            chart_bounds = page.locator("#gold-chart-price").bounding_box()
            banner = page.locator(".gold-chart-stale-banner")
            if banner.count():
                # A stale-quote warning may sit between the history note and the chart;
                # it must remain a compact banner rather than a full chart-height row.
                banner_bounds = banner.bounding_box()
                assert banner_bounds["height"] < 80
                assert 0 <= banner_bounds["y"] - note_bounds["y"] - note_bounds["height"] < 60
                assert 0 <= chart_bounds["y"] - banner_bounds["y"] - banner_bounds["height"] < 60
            else:
                assert chart_bounds["y"] - note_bounds["y"] - note_bounds["height"] < 60
            page.locator("details").evaluate_all("items => items.forEach(item => item.open = true)")
            page.screenshot(path=str(tmp_path / "gold-long-history.png"), full_page=True)
            assert not errors
        finally:
            browser.close()
