"""Decimal candle strings render correct chart data and release chart instances."""

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright
from test_gold_direction_card import LONG_PAYLOAD, _route_gold

from app.api.v1.endpoints.gold import _compute_ema


@pytest.mark.parametrize("flat", [False, True])
def test_decimal_chart_series_and_spa_cleanup(base_url, tmp_path, flat):
    rows = [
        {
            "ts_open": (datetime(2026, 6, 1, tzinfo=UTC) + timedelta(days=i)).isoformat(),
            "open": str(100 if flat else 100 + i),
            "high": str(101 if flat else 101 + i),
            "low": str(99 if flat else 99 + i),
            "close": str(100 if flat else 100 + i),
            "volume": "42.123456789012345678",
        }
        for i in range(60)
    ]
    payload = dict(LONG_PAYLOAD)
    payload["chart_series_or_chart_token"] = {
        "snapshot_id": "gfixture",
        "path": "/api/v1/gold/workbench/charts/gfixture",
        "count": len(rows),
    }
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/api/v1/**", lambda route: route.fulfill(status=200, json={}))
            _route_gold(page, payload)
            page.route(
                "**/api/v1/gold/workbench/charts/**",
                lambda route: route.fulfill(status=200, json={"candles": rows}),
            )
            response = page.goto(f"{base_url}/gold-allocation-page", wait_until="domcontentloaded")
            assert response and response.status == 200
            page.wait_for_function(
                """flat => window.Chart &&
                  (flat ? ['price','volume'] : ['price','bollinger','volume','rsi']).every(
                    id => window.Chart.getChart(document.getElementById(`gold-canvas-${id}`)))""",
                arg=flat,
                timeout=30000,
            )
            chart_values = page.evaluate(
                """() => {
                  const sets = id => window.Chart.getChart(
                    document.getElementById(`gold-canvas-${id}`)).data.datasets;
                  const read = id => {
                    const canvas = document.getElementById(`gold-canvas-${id}`);
                    return canvas ? window.Chart.getChart(canvas) : null;
                  };
                  const maybe = id => read(id)?.data.datasets[0].data ?? null;
                  return {ma: sets('price')[1].data, sma200: sets('price')[2].data,
                          ema20: sets('price')[3].data,
                          vegas: read('vegas').data.datasets.map(d => d.data),
                          boll: maybe('bollinger'), volume: sets('volume')[0].data,
                          rsi: maybe('rsi')};
                }"""
            )
            assert chart_values["ma"][:49] == [None] * 49
            assert chart_values["ma"][49] == (100 if flat else 124.5)
            assert chart_values["sma200"] == [None] * len(rows)
            assert chart_values["ema20"][:19] == [None] * 19
            assert chart_values["ema20"][-1] == pytest.approx(
                _compute_ema([float(row["close"]) for row in rows], 20)
            )
            assert all(values == [None] * len(rows) for values in chart_values["vegas"][1:])
            assert chart_values["volume"][0] == pytest.approx(42.123456789012345678)
            if flat:
                assert chart_values["boll"] is None and chart_values["rsi"] is None
                expect(page.locator("#gold-chart-bollinger")).to_contain_text("暂无可计算数据")
                expect(page.locator("#gold-chart-rsi")).to_contain_text("暂无可计算数据")
            else:
                assert chart_values["boll"][18] is None
                assert chart_values["boll"][19] == pytest.approx(0.9118772355)
                assert chart_values["rsi"][:14] == [None] * 14
                assert chart_values["rsi"][14:] == pytest.approx([100] * (len(rows) - 14))
            screenshot_dir = Path(os.environ.get("WORKBENCH_SCREENSHOT_DIR", tmp_path))
            screenshot_dir.mkdir(parents=True, exist_ok=True)
            page.screenshot(
                path=str(screenshot_dir / f"gold-decimal-charts-flat-{flat}.png"), full_page=True
            )
            page.locator('[data-page-link="knowledge-base"]').click()
            expect(page.locator(".knowledge-sections")).to_be_visible(timeout=15000)
            assert (
                page.evaluate(
                    """() => Object.values(window.Chart.instances).filter(
                    c => c.canvas?.id?.startsWith('gold-canvas-')).length"""
                )
                == 0
            )
            assert not errors
        finally:
            browser.close()


def test_isolated_rsi_and_bollinger_values_remain_visible(base_url):
    rows = [
        {
            "ts_open": (datetime(2026, 6, 1, tzinfo=UTC) + timedelta(days=i)).isoformat(),
            "open": "100",
            "high": "101",
            "low": "79" if i == 29 else "99",
            "close": "80" if i == 29 else "100",
            "volume": "42",
        }
        for i in range(30)
    ]
    payload = dict(LONG_PAYLOAD)
    payload["chart_series_or_chart_token"] = {
        "snapshot_id": "gfixture",
        "path": "/api/v1/gold/workbench/charts/gfixture",
        "count": len(rows),
    }
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            page.route("**/api/v1/**", lambda route: route.fulfill(json={}))
            _route_gold(page, payload)
            page.route(
                "**/api/v1/gold/workbench/charts/**",
                lambda route: route.fulfill(json={"candles": rows}),
            )
            page.goto(f"{base_url}/gold-allocation-page", wait_until="domcontentloaded")
            page.wait_for_function(
                """() => window.Chart && ['bollinger','rsi','macd'].every(
                  id => window.Chart.getChart(document.getElementById(`gold-canvas-${id}`)))""",
                timeout=30000,
            )
            values = page.evaluate(
                """() => {
                  const chart = id => window.Chart.getChart(
                    document.getElementById(`gold-canvas-${id}`));
                  const boll = chart('bollinger'), rsi = chart('rsi'), macd = chart('macd');
                  return {boll: boll.data.datasets[0].data,
                          bollRadius: boll.data.datasets[0].pointRadius,
                          bollMin: boll.scales.y.min, rsi: rsi.data.datasets[0].data,
                          rsiRadius: rsi.data.datasets[0].pointRadius,
                          macd: macd.data.datasets.map(dataset => dataset.data)};
                }"""
            )
            assert values["boll"][-1] < -0.2 and values["bollMin"] <= values["boll"][-1]
            assert values["bollRadius"][-1] > 0
            assert values["rsi"][-1] == 0 and values["rsiRadius"][-1] > 0
            assert values["macd"][0] == [None] * 30
            assert values["macd"][1][:25] == [None] * 25
            assert values["macd"][2] == [None] * 30
            expect(page.locator("#gold-chart-macd")).to_contain_text("信号线需 34 根")
        finally:
            browser.close()
