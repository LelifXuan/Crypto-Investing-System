"""Exercise out-of-order publication on the caller's isolated workspace server."""

import json
from datetime import UTC, datetime, timedelta

from playwright.sync_api import expect, sync_playwright
from test_workbench_browser_contract import BASE_URL
from test_workspace_chart_zoom_browser import (
    install_payloads,
    metrics,
    open_price_details,
    published_payloads,
    screenshot,
)


def _hold_weekly_analysis(page):
    held = []

    def respond(route):
        if "timeframe=1w" in route.request.url:
            held.append(route)
        else:
            route.fulfill(json={"instrument_id": "btc-usdt-perp", "timeframe": "1d"})

    page.route("**/api/v1/analysis/bundle?**", respond)
    return held


def _open_workspace(page):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    page.on("response", lambda res: errors.append(res.url) if res.status >= 400 else None)
    url = f"{BASE_URL}/crypto?instrument=btc-usdt-perp&horizon=weekly"
    assert page.goto(url, wait_until="domcontentloaded").status == 200
    return errors


def test_late_analysis_replaces_both_fallback_windows_and_preserves_zoom():
    _, analysis, structure, rows = published_payloads()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_payloads(page)
        held = _hold_weekly_analysis(page)
        partial = {**structure, "snapshot": None, "candles": rows[-36:-4]}
        page.route("**/api/v1/structure/tab/bundle?**", lambda route: route.fulfill(json=partial))
        errors = _open_workspace(page)
        preview = page.locator("[data-ws-structure-chart]")
        # The incomplete structure cannot supply OHLC. Zoom the independently
        # verified workspace close series before the indicator bundle arrives.
        expect(preview.locator(".tws-reference-candle")).to_have_count(0)
        open_price_details(page)
        canvas = page.locator("[data-ws-chart-canvas]")
        original = canvas.element_handle()
        canvas.press("+")
        zoomed = metrics(page)
        assert 12 <= zoomed["count"] < len(rows)
        assert len(held) == 1
        held.pop().fulfill(json=analysis)
        expect(preview.locator(".tws-reference-candle")).to_have_count(80)
        expect(preview.locator("figcaption")).to_contain_text(rows[-1]["ts_open"][:10])
        slot = page.locator("[data-ws-chart-slot]")
        expect(slot).to_have_attribute("data-ws-chart-points", str(len(rows)))
        model = json.loads(slot.locator("[data-ws-chart-model]").text_content())
        assert model["priceCandles"][-1]["close"] == rows[-1]["close"]
        assert original.evaluate("el => el.isConnected")
        assert metrics(page)["count"] == zoomed["count"]
        assert metrics(page)["start"] + zoomed["count"] == len(rows)
        screenshot(page, "workspace-sync-late-analysis.png")
        assert not errors
        browser.close()


def test_empty_replacement_drops_old_chart_and_later_price_window_remounts():
    main, analysis, structure, rows = published_payloads()
    main["observations"] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_payloads(page)
        held = _hold_weekly_analysis(page)
        jobs = []
        partial = {
            **structure,
            "snapshot": None,
            "candles": rows[-3:],
            "cache_state": "missing",
            "refresh_task_key": "sync-structure",
        }
        page.route("**/trading-workspace/opportunities?**", lambda route: route.fulfill(json=main))
        page.route("**/api/v1/structure/tab/bundle?**", lambda route: route.fulfill(json=partial))
        page.route(
            "**/api/v1/precompute/tasks/sync-structure?wait_ms=1500",
            lambda route: jobs.append(route),
        )
        errors = _open_workspace(page)
        page.locator("[data-ws-chart-fold] > summary").click()
        canvas = page.locator("[data-ws-chart-canvas]")
        expect(canvas).to_have_count(0)
        expect(page.locator(".tws-reference-candle")).to_have_count(0)
        assert len(jobs) == 1
        partial.update(candles=[], refresh_task_key=None)
        jobs.pop().fulfill(json={"status": "completed"})
        slot = page.locator("[data-ws-chart-slot]")
        expect(slot).to_have_attribute("data-ws-chart-state", "empty")
        expect(page.locator("[data-ws-structure-chart]")).to_have_count(0)
        expect(page.locator("[data-ws-chart-model]")).to_have_count(0)
        expect(canvas).to_have_count(0)
        screenshot(page, "workspace-sync-empty.png")
        assert len(held) == 1
        held.pop().fulfill(json=analysis)
        expect(slot).to_have_attribute("data-ws-chart-state", "ready")
        expect(page.locator(".tws-reference-candle")).to_have_count(80)
        canvas.press("ArrowRight")
        expect(page.locator("[data-ws-chart-readout]")).to_contain_text(rows[1]["close"])
        screenshot(page, "workspace-sync-recovered.png")
        assert not errors
        browser.close()


def test_native_daily_readings_never_replace_the_utc_workspace_window():
    main, analysis, structure, rows = published_payloads("traditional")
    main["horizon"] = "daily"
    instrument = main["instrument_id"]
    series = main["series"][0]
    series["bar_interval"] = "1d"
    series["series_id"] = series["series_id"].replace(":1w:", ":1d:")
    series["provider"] = "okx"
    shifted = {}
    for i, (bar, observation) in enumerate(zip(rows, main["observations"], strict=True)):
        utc = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=i)
        observation.update(scope=series["series_id"], event_time=utc.isoformat())
        native_open = utc.replace(hour=16).isoformat()
        shifted[bar["ts_open"]] = native_open
        bar.update(timeframe="1d", ts_open=native_open, source="okx:history-candles")
    primary = structure["snapshot"]["classic_patterns"]["primary"]
    for points in [
        primary["region"]["polygon_points"],
        *(line["points"] for line in primary["lines"]),
    ]:
        for point in points:
            point["time"] = shifted[point["time"]]
    main["freshness"]["last_bar_close"] = (utc + timedelta(days=1)).isoformat()
    main["published_views"][0]["as_of"] = main["freshness"]["last_bar_close"]
    main["freshness"]["last_bar_open"] = main["observations"][-1]["event_time"]
    analysis.update(timeframe="1d")
    structure["snapshot"].update(timeframe="1d")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        page.on(
            "response",
            lambda response: errors.append(response.url) if response.status >= 400 else None,
        )
        install_payloads(page, "traditional")
        page.route("**/trading-workspace/opportunities?**", lambda route: route.fulfill(json=main))
        page.route(
            "**/trading-workspace/context?**",
            lambda route: route.fulfill(json={"instrument_id": instrument, "horizon": "daily"}),
        )
        page.route("**/api/v1/analysis/bundle?**", lambda route: route.fulfill(json=analysis))
        page.route("**/api/v1/structure/tab/bundle?**", lambda route: route.fulfill(json=structure))
        url = f"{BASE_URL}/traditional?instrument={instrument}&horizon=daily"
        assert page.goto(url, wait_until="domcontentloaded").status == 200
        expect(page.locator("[data-ws-native-day]")).to_have_count(2)
        expect(page.locator(".tws-technical-readings article")).to_have_count(6)
        expect(page.locator(".tws-structure-card").first).to_be_visible()
        preview = page.locator("[data-ws-structure-chart]")
        expect(preview.locator(".tws-reference-candle")).to_have_count(80)
        expect(preview.locator(".tws-pattern-region")).to_have_count(1)
        expect(preview.locator(".tws-structure-levels")).to_have_count(0)
        open_price_details(page)
        expect(page.locator('[data-ws-price-source="workspace"]')).to_be_visible()
        model = json.loads(page.locator("[data-ws-chart-model]").text_content())
        assert model["observations"][-1]["event_time"] == main["freshness"]["last_bar_open"]
        assert not model["priceCandles"] and not model["structureOverlays"]
        assert not model["priceReference"]["levels"]
        screenshot(page, "workspace-sync-daily.png")
        assert not errors
        browser.close()
