"""Fixed-frame zoom regression: SVG paint, axes, readout and drag capture."""

import os
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright
from test_workbench_browser_contract import BASE_URL


def published_payloads(market="crypto"):
    instrument = {
        "instrument_id": "btc-usdt-perp",
        "market": "crypto",
        "asset": "BTC",
        "venue": "gateio",
        "product": "linear_perp",
        "quote_currency": "USDT",
        "settle_currency": "USDT",
        "calendar_id": "crypto-24x7",
    }
    if market == "traditional":
        instrument.update(
            instrument_id="xaut-usdt", market=market, asset="XAUT", venue="OKX", product="spot"
        )
    rows = []
    end = datetime(2026, 11, 9, tzinfo=UTC)
    for index in range(220):
        price = Decimal(16000 + index * 310 + (index % 30) * 300)
        rows.append(
            {
                "instrument_id": instrument["instrument_id"],
                "timeframe": "1w",
                "ts_open": (end - timedelta(weeks=219 - index)).isoformat(),
                "open": str(price - 150),
                "high": str(price + 400),
                "low": str(price - 500),
                "close": str(price) + ".123456789",
                "volume": "2000",
                "source": "test:zoom-regression",
            }
        )
    series_id = f"{instrument['instrument_id']}:1w:trade:{instrument['venue']}"
    main = {
        "market": market,
        "instrument_id": instrument["instrument_id"],
        "horizon": "weekly",
        "instruments": [instrument],
        "opportunities": [],
        "plans": [],
        "snapshot_id": "zoom-snapshot",
        "availability": "ready",
        "published_views": [
            {
                "snapshot_id": "zoom-snapshot",
                "system_availability": "ready",
                "as_of": end.isoformat(),
            }
        ],
        "series": [
            {
                "series_id": series_id,
                "instrument_id": instrument["instrument_id"],
                "bar_interval": "1w",
                "provider": "gateio",
            }
        ],
        "observations": [
            {"scope": series_id, "event_time": row["ts_open"], "value": row["close"]}
            for row in rows
        ],
        "freshness": {"state": "fresh", "last_bar_close": end.isoformat()},
    }

    def point(index, price):
        return {"time": rows[index]["ts_open"], "price": str(price)}

    primary = {
        "display_role": "primary",
        "renderable": True,
        "display_name": "上升通道",
        "status": "forming",
        "direction_bias": "bullish",
        "explanation": {
            "status_text": "形态形成中",
            "summary": "低点抬高，关注通道下沿。",
            "evidence": ["低点抬高"],
            "key_levels": [
                {"label": "突破确认位", "value": "90000"},
                {"label": "失效位", "value": "62000"},
                {"label": "止损位", "value": "62000"},
            ],
        },
        "region": {
            "polygon_points": [
                point(150, 60000),
                point(219, 95000),
                point(219, 85000),
                point(150, 50000),
            ]
        },
        "lines": [
            {"points": [point(150, 60000), point(219, 95000)]},
            {"points": [point(150, 50000), point(219, 85000)]},
        ],
    }
    analysis = {
        "instrument_id": instrument["instrument_id"],
        "timeframe": "1w",
        "candles": rows,
        "cache_state": "ready",
        "freshness_state": "fresh",
        "core_indicator_series": {},
        "secondary_indicator_series": {},
    }
    structure = {
        "candles": rows,
        "cache_state": "ready",
        "freshness_state": "fresh",
        "snapshot": {
            "instrument_id": instrument["instrument_id"],
            "timeframe": "1w",
            "systems": [],
            "geometry": [],
            "classic_patterns": {"version": "classic-pattern-region-v2", "primary": primary},
        },
    }
    return main, analysis, structure, rows


def install_payloads(page, market="crypto"):
    main, analysis, structure, rows = published_payloads(market)
    instrument_id = main["instrument_id"]

    def route_api(route):
        url = route.request.url
        if "/trading-workspace/versions" in url:
            route.fulfill(
                json={
                    "instrument_id": instrument_id,
                    "instruments": {market: [instrument_id]},
                    "capabilities": {
                        market: {"weekly": True, "daily": True, "h4": market == "crypto"}
                    },
                }
            )
        elif "/trading-workspace/opportunities" in url:
            route.fulfill(json=main)
        elif "/analysis/bundle" in url:
            route.fulfill(json=analysis)
        elif "/structure/tab/bundle" in url:
            route.fulfill(json=structure)
        elif "/trading-workspace/context" in url:
            route.fulfill(json={"instrument_id": instrument_id, "horizon": "weekly"})
        elif "/trading-workspace/plans" in url:
            route.fulfill(json={"plans": []})
        else:
            route.continue_()

    page.route("**/api/v1/**", route_api)
    return rows


def metrics(page):
    return page.locator("[data-ws-chart-slot]").evaluate("""slot => {
      const svg = slot.querySelector('svg');
      const rect = svg.getBoundingClientRect();
      const label = svg.querySelector('.tws-chart-axis');
      return {
        start: Number(slot.dataset.wsChartStart), count: Number(slot.dataset.wsChartCount),
        box: svg.getAttribute('viewBox'), width: rect.width, height: rect.height,
        font: getComputedStyle(label).fontSize, overflow: getComputedStyle(svg).overflow,
        clip: svg.querySelector('[data-ws-chart-plot]').getAttribute('clip-path'),
        candles: svg.querySelectorAll('.tws-candle').length,
        prices: [...svg.querySelectorAll('.tws-chart-axis')].slice(-2)
          .map(label => Number(label.textContent)),
      };
    }""")


def screenshot(page, name):
    directory = Path(os.getenv("WORKSPACE_ZOOM_SCREENSHOT_DIR", "reports/workspace-zoom"))
    directory.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(directory / name), full_page=True)


@pytest.mark.parametrize("market", ["crypto", "traditional"])
def test_zoom_is_a_bounded_data_window_and_preserves_readout(market):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        rows = install_payloads(page, market)
        path = "/traditional" if market == "traditional" else "/crypto"
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on(
            "console",
            lambda message: errors.append(message.text) if message.type == "error" else None,
        )
        page.on(
            "response",
            lambda response: (
                errors.append(f"HTTP {response.status} {response.url}")
                if response.status >= 400
                else None
            ),
        )
        response = page.goto(f"{BASE_URL}{path}?horizon=weekly", wait_until="domcontentloaded")
        assert response.status == 200
        expected_page = (
            "trading-workspace-traditional" if market == "traditional" else "trading-workspace"
        )
        assert page.locator("body").get_attribute("data-page") == expected_page
        page.locator(".tws-candle").first.wait_for()
        page.locator(".tws-technical-readings article").first.wait_for()
        expect(page.locator("[data-ws-mini-chart]")).to_have_count(6)
        expect(page.locator("[data-ws-structure-chart] svg")).to_have_count(1)
        mini = page.locator('[data-ws-mini-chart="rsi"]')
        mini.focus()
        last_reading = mini.locator("output").inner_text()
        page.keyboard.press("Home")
        assert mini.locator("output").inner_text() != last_reading
        expect(mini.locator("[data-ws-mini-crosshair]")).not_to_have_attribute("hidden", "")
        page.keyboard.press("End")
        assert mini.locator("output").inner_text() == last_reading
        # Scope controls use a short row; chart spans the content width and
        # conditions follow it instead of reserving two empty side columns.
        #
        # 2026-11-21：上面的 ``mini.focus()`` 会把页面滚到技术指标区，之后
        # ``bounding_box()`` 返回的是**视口相对**坐标；而 ``.tws-grid`` 的
        # 高度又大于视口，于是 chart 顶部为负、conditions 已进入视口，
        # 两个框落在不同滚动阶段，得出"重叠"的假失败（实测差 11px）。
        # 先把页面滚回顶部再用同一坐标系测量。
        page.evaluate("() => window.scrollTo(0, 0)")
        page.wait_for_timeout(200)
        grid = page.locator(".tws-grid").bounding_box()
        chart = page.locator('[data-region="chart"]').bounding_box()
        controls = page.locator('[data-region="left-list"]').bounding_box()
        conditions = page.locator('[data-region="conditions"]').bounding_box()
        assert abs(chart["width"] - grid["width"]) < 2
        assert controls["y"] + controls["height"] <= chart["y"]
        assert controls["height"] < 60
        assert conditions["y"] >= chart["y"] + chart["height"]
        assert conditions["height"] < 130
        assert page.locator(".tws-left, .tws-right").count() == 0
        initial = metrics(page)
        assert initial["count"] == initial["candles"] == 220
        _, _, view_width, view_height = map(float, initial["box"].split())
        assert abs(view_width - initial["width"]) <= 1
        assert abs(view_height - initial["height"]) <= 1
        model = page.locator("[data-ws-chart-model]").text_content()
        screenshot(page, f"{market}-before.png")
        for _ in range(6):
            page.locator('[data-ws-chart-zoom="in"]').click()
        zoomed = metrics(page)
        assert 12 <= zoomed["count"] < 100
        assert zoomed["start"] + zoomed["count"] == 220
        assert zoomed["candles"] == zoomed["count"]
        assert (
            zoomed["prices"][0] - zoomed["prices"][1] < initial["prices"][0] - initial["prices"][1]
        )
        for field in ("box", "width", "height", "font"):
            assert zoomed[field] == initial[field], (field, initial, zoomed)
        assert zoomed["overflow"] == "hidden"
        assert zoomed["clip"] == "url(#tws-plot-clip)"
        assert page.locator("[data-ws-chart-model]").text_content() == model
        screenshot(page, f"{market}-zoomed.png")

        # Read at one screen location before/after wheel zoom: the pointed bar
        # remains anchored, rather than shifting with a stretched SVG viewport.
        canvas = page.locator("[data-ws-chart-canvas]")
        box = canvas.bounding_box()
        pointer_x, pointer_y = box["x"] + box["width"] * 0.4, box["y"] + box["height"] * 0.5
        page.mouse.move(pointer_x, pointer_y)
        before = page.locator("[data-ws-chart-readout]").inner_text()
        before_index = int(re.search(r"第 (\d+)/", before)[1]) - 1
        page.mouse.wheel(0, -120)
        page.mouse.move(pointer_x + 0.1, pointer_y)
        after = page.locator("[data-ws-chart-readout]").inner_text()
        after_index = int(re.search(r"第 (\d+)/", after)[1]) - 1
        assert abs(after_index - before_index) <= 1
        assert f"收盘 {rows[after_index]['close']}" in after

        # A captured drag outside the card clamps at each end and cannot paint
        # candles/levels into the sidebar, toolbar, caption or page footer.
        for destination, expected_start in [(box["x"] + 10000, 0), (box["x"] - 10000, None)]:
            page.mouse.move(pointer_x, pointer_y)
            page.mouse.down()
            page.mouse.move(destination, pointer_y, steps=4)
            page.mouse.up()
            current = metrics(page)
            expected = 220 - current["count"] if expected_start is None else expected_start
            assert current["start"] == expected
            assert current["box"] == initial["box"]
        screenshot(page, f"{market}-after-drag.png")

        canvas.focus()
        for _ in range(40):
            page.keyboard.press("+")
        assert metrics(page)["count"] == 12
        expect(page.locator('[data-ws-chart-zoom="in"]')).to_be_disabled()
        for _ in range(60):
            page.keyboard.press("ArrowLeft")
        assert metrics(page)["start"] < 220 - 12
        page.keyboard.press("Home")
        assert metrics(page)["start"] == 0
        assert metrics(page)["count"] == 220
        expect(page.locator('[data-ws-chart-zoom="out"]')).to_be_disabled()
        screenshot(page, f"{market}-reset.png")
        assert page.locator("[data-ws-chart-model]").text_content() == model
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.locator('a[href="/context"]').first.click()
        page.locator(".mc-root").wait_for()
        page.locator(f'a[href="{path}"]').first.click()
        page.locator(".tws-candle").first.wait_for()
        assert metrics(page)["count"] == 220
        page.locator('[data-ws-chart-zoom="in"]').click()
        assert metrics(page)["count"] == 176
        before_collapse = metrics(page)
        page.locator('[data-shell-action="toggle-sidebar"]').click()
        page.wait_for_function(
            """previousWidth => {
          const svg = document.querySelector('[data-ws-chart-svg]');
          return svg.getBoundingClientRect().width > previousWidth + 50 &&
            Math.abs(svg.getBoundingClientRect().width - svg.viewBox.baseVal.width) <= 1;
        }""",
            arg=before_collapse["width"],
        )
        assert metrics(page)["count"] == 176
        assert metrics(page)["font"] == before_collapse["font"]
        screenshot(page, f"{market}-after-spa.png")
        assert not errors, errors
        browser.close()


def test_traditional_missing_structure_keeps_ohlc_and_reports_failure():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_payloads(page, "traditional")
        main, _, structure, _ = published_payloads("traditional")
        main.update(
            gaps=["short_tool_missing", "candle_stale"],
            structure_source="unconfirmed",
            structure_reason="series_timeframe_not_supported",
        )
        structure.update(snapshot=None, cache_state="missing", refresh_task_key="structure:xaut")
        page.route("**/trading-workspace/opportunities?*", lambda route: route.fulfill(json=main))
        page.route("**/structure/tab/bundle?*", lambda route: route.fulfill(json=structure))
        page.route(
            "**/precompute/tasks/*",
            lambda route: route.fulfill(
                json={"status": "error", "last_error": "provider_refresh_unavailable"}
            ),
        )
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{BASE_URL}/traditional?horizon=weekly", wait_until="domcontentloaded")
        page.locator(".tws-candle").first.wait_for()
        expect(page.locator('[data-ws-reference="structure"]')).to_have_attribute(
            "data-source-state", "failed"
        )
        # 2026-11-21（Codex 复核 T02）：周线「该级别不提供结构确认」是**永久限制**，
        # 结构数据读取失败是**临时缺数**。两者可以同时成立，必须并列说明——旧断言
        # 要求只显示"分析尚未就绪"，会让读者把永久限制当成"再等等就好"。
        condition_text = page.locator(".tws-condition-empty").inner_text()
        assert "该交易级别暂不提供结构确认" in condition_text
        assert "分析尚未就绪，交易条件待确认。" in condition_text
        assert page.locator(".tws-candle").count() == 220
        assert page.locator(".tws-pattern-region").count() == 0
        assert page.locator(".tws-gap-status").bounding_box()["height"] < 35
        for text in ("周 K 聚合", "做空能力", "当前仅评估多头", "归档真实值"):
            assert text not in page.locator(".tws-root").inner_text()
        screenshot(page, "traditional-missing-structure.png")
        assert not errors, errors
        browser.close()
