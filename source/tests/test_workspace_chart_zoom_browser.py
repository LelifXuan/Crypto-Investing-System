"""Fixed-frame zoom regression: SVG paint, axes, readout and drag capture."""

import os
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright
from test_workbench_browser_contract import BASE_URL, capture_full_page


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


def test_indicator_paints_before_slow_structure_and_context_then_job_updates_in_place():
    """Hold each request open until peer evidence is painted. No sleeps or timing thresholds."""
    _, _, structure, _ = published_payloads()
    requests, bundles, jobs, contexts, errors = [], [], [], [], []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_payloads(page)
        page.on("pageerror", lambda item: errors.append(item))
        page.on("request", lambda request: requests.append(request.url))
        page.route("**/api/v1/structure/tab/bundle?**", lambda item: bundles.append(item))
        page.route("**/api/v1/trading-workspace/context?**", lambda item: contexts.append(item))
        page.route(
            "**/api/v1/precompute/tasks/test-structure?wait_ms=1500", lambda item: jobs.append(item)
        )
        page.goto(f"{BASE_URL}/crypto?instrument=btc-usdt-perp&horizon=weekly")
        indicators = page.locator('[data-ws-reference="analysis"]')
        patterns = page.locator('[data-ws-reference="structure"]')
        expect(indicators).to_have_attribute("data-source-state", "ready")
        expect(indicators.locator("svg").first).to_be_visible()
        assert bundles and contexts
        expect(patterns.locator("[role=status]").first).to_contain_text("正在更新")
        open_price_details(page)
        page.locator('[data-ws-chart-zoom="in"]').click()
        before = metrics(page)
        price = page.locator("[data-ws-chart-canvas]").element_handle()
        bundles.pop().fulfill(
            json={**structure, "cache_state": "stale", "refresh_task_key": "test-structure"}
        )
        expect(patterns).to_have_attribute("data-source-state", "stale")
        expect(page.locator("[data-ws-chart-slot] .tws-pattern-region")).to_have_count(0)
        expect(patterns.locator("svg").first).to_be_visible()
        assert jobs
        page.route("**/api/v1/structure/tab/bundle?**", lambda route: route.fulfill(json=structure))
        jobs.pop().fulfill(json={"status": "completed"})
        expect(patterns).to_have_attribute("data-source-state", "ready")
        contexts.pop().fulfill(
            json={
                "instrument_id": "btc-usdt-perp",
                "horizon": "weekly",
                "event_timeline": {"summary_events": [{"display_title": "Late event"}]},
            }
        )
        expect(page.locator(".tws-event-tags")).to_contain_text("Late event")
        assert price.evaluate("el => el.isConnected")
        expect(page.locator("[data-ws-chart-slot] .tws-pattern-region")).to_be_visible()
        assert metrics(page)["start"] == before["start"]
        assert metrics(page)["count"] == before["count"]
        assert sum("/trading-workspace/opportunities?" in url for url in requests) == 1
        assert not errors
        screenshot(page, "progressive-evidence.png")
        browser.close()


def test_structure_paints_before_slow_technical_and_daily_references():
    _, analysis, _, _ = published_payloads("traditional")
    held = {}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_payloads(page, "traditional")

        def hold_analysis(route):
            key = "weekly" if "timeframe=1w" in route.request.url else "daily"
            held[key] = route

        page.route("**/api/v1/analysis/bundle?**", hold_analysis)
        page.goto(f"{BASE_URL}/traditional?instrument=xaut-usdt&horizon=weekly")
        patterns = page.locator('[data-ws-reference="structure"]')
        indicators = page.locator('[data-ws-reference="analysis"]')
        expect(patterns).to_have_attribute("data-source-state", "ready")
        expect(patterns.locator("svg").first).to_be_visible()
        assert set(held) == {"weekly", "daily"}
        held["weekly"].fulfill(json=analysis)
        expect(indicators.locator("svg").first).to_be_visible()
        held["daily"].fulfill(json={"instrument_id": "xaut-usdt", "timeframe": "1d"})
        expect(indicators).to_have_attribute("data-source-state", "ready")
        browser.close()


@pytest.mark.parametrize("outcome", ["completed", "missing"])
def test_monthly_structure_task_updates_visible_week_without_page_reload(outcome):
    _, _, weekly, _ = published_payloads("traditional")
    weekly["snapshot"]["classic_patterns"]["primary"] = None
    task_reads = 0
    weekly_reads = 0
    page_loads = 0

    def structure_response(route):
        nonlocal weekly_reads
        weekly_reads += 1
        higher = {"timeframe": "30d", "status": "pending", "refresh_task_key": "gold-month"}
        if outcome == "completed" and task_reads >= 3:
            higher.update(
                status="no_pattern",
                refresh_task_key=None,
                closed_bars=52,
                last_closed_at="2026-11-01T00:00:00Z",
                swing_summary="月线摆动高点下移",
            )
        route.fulfill(json={**weekly, "higher_timeframe": higher})

    def job_response(route):
        nonlocal task_reads
        task_reads += 1
        route.fulfill(json={"status": outcome if task_reads >= 3 else "running"})

    def navigation():
        nonlocal page_loads
        page_loads += 1

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_payloads(page, "traditional")
        page.route("**/api/v1/structure/tab/bundle?**", structure_response)
        page.route("**/api/v1/precompute/tasks/gold-month?wait_ms=1500", job_response)
        page.on("load", navigation)
        page.goto(f"{BASE_URL}/traditional?instrument=xaut-usdt&horizon=weekly")
        note = page.locator("[data-structure-search]")
        expect(note).to_contain_text("正在读取月线结构")
        expected = "已检查 52 根月线" if outcome == "completed" else "月线结构数据暂不可用"
        expect(note).to_contain_text(expected, timeout=15000)
        assert page_loads == 1 and task_reads == 3
        assert weekly_reads == (2 if outcome == "completed" else 1)
        browser.close()


def open_price_details(page):
    chart = page.locator("details[data-ws-chart-fold]")
    summary = chart.locator(":scope > summary")
    expect(summary).to_be_visible()
    expect(chart).to_have_js_property("open", False)
    expect(chart.locator("[data-ws-chart-canvas]")).to_have_count(0)
    summary.press("Enter")
    expect(chart.locator("[data-ws-chart-canvas]")).to_be_visible()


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


@pytest.mark.parametrize(
    ("market", "path"), [("crypto", "/crypto"), ("traditional", "/traditional")]
)
def test_recent_event_tags_wrap_in_reading_order(market, path):
    events = [
        {"display_title": "ISM Manufacturing (2026-12)", "event_time": "2026-12-01T15:00:00Z"},
        {"display_title": "ISM Services (2026-12)", "event_time": "2026-12-03T15:00:00Z"},
        {
            "display_title": "美国非农就业报告（2026-11）",
            "event_time": "2026-12-04T13:30:00Z",
            "pending_release": True,
        },
    ]
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_payloads(page, market)
        page.route(
            "**/trading-workspace/context?**",
            lambda route: route.fulfill(
                json={
                    "instrument_id": "xaut-usdt" if market == "traditional" else "btc-usdt-perp",
                    "horizon": "weekly",
                    "event_timeline": {"summary_events": events},
                }
            ),
        )
        page.goto(f"{BASE_URL}{path}?horizon=weekly")
        cards = page.locator(".tws-event-tags > li")
        expect(cards.locator("strong")).to_have_text([event["display_title"] for event in events])
        expect(cards.last.locator("time")).to_have_text("2026-12-04 13:30:00 UTC")
        expect(cards.last).to_contain_text("等待公布")
        boxes = [card.bounding_box() for card in cards.all()]
        assert boxes[0]["y"] == boxes[1]["y"] == boxes[2]["y"]
        assert boxes[0]["x"] < boxes[1]["x"] < boxes[2]["x"]
        page.set_viewport_size({"width": 390, "height": 844})
        assert cards.last.bounding_box()["y"] > cards.first.bounding_box()["y"]
        assert page.locator(".tws-event-tags").evaluate("el => el.scrollWidth <= el.clientWidth")
        browser.close()


def screenshot(page, name):
    directory = Path(os.getenv("WORKSPACE_ZOOM_SCREENSHOT_DIR", "reports/workspace-zoom"))
    directory.mkdir(parents=True, exist_ok=True)
    capture_full_page(page, directory / name)


@pytest.mark.parametrize("has_budget", [False, True], ids=["empty", "budget-only"])
def test_conditions_fold_exposes_empty_state_and_published_budget_on_request(has_budget):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_payloads(page, "crypto")
        if has_budget:
            main, _, _, _ = published_payloads("crypto")
            main["budget_policies"] = [{"report_currency": "USD", "capital_basis": "NET_EQUITY"}]
            page.route(
                "**/trading-workspace/opportunities?**", lambda route: route.fulfill(json=main)
            )
        page.goto(f"{BASE_URL}/crypto?horizon=weekly")
        panel = page.locator('details[data-region="conditions"]')
        summary = panel.locator(":scope > summary")
        expect(summary).to_be_visible()
        expect(panel).to_have_js_property("open", False)
        expect(panel.locator("[data-ws-condition-state]")).to_be_hidden()
        summary.press("Enter")
        expect(panel).to_have_js_property("open", True)
        expect(panel.locator("[data-ws-condition-state]")).to_be_visible()
        if has_budget:
            budget = panel.locator(".tws-condition-budget")
            expect(budget.get_by_role("heading", name="预算与限制")).to_be_visible()
            expect(budget.get_by_text("USD", exact=True)).to_be_visible()
        screenshot(page, f"conditions-empty-budget-{has_budget}.png")
        summary.press("Space")
        expect(panel).to_have_js_property("open", False)
        browser.close()


@pytest.mark.parametrize("plan_state", ["blocked", "saved", "creatable"])
def test_conditions_fold_follows_the_selected_saved_plan(plan_state):
    main, _, _, _ = published_payloads("traditional")
    opportunity_id = "condition-fold-test"
    main["opportunities"] = [
        {
            "opportunity_id": opportunity_id,
            "market": "commodity",
            "primary_horizon": "weekly",
            "direction": "long",
            "state": "triggered",
            "trigger": {"entry_zone_low": "3814.56"},
            "invalidation": {"protective_stop": "3717"},
        }
    ]
    if plan_state == "creatable":
        main["opportunities"][0]["trigger"].update(entry_zone_high="3890", target="4000")
        # Only this case represents a currently verified, creatable opportunity.
        # The saved/blocked cases intentionally retain their legacy unknown state.
        main["opportunities"][0].update(
            triggered_at="2026-11-02T00:00:00Z",
            current_validity={
                "status": "verified",
                "reason": "trigger_path_checked",
                "checked_through": "2026-11-09T00:00:00Z",
                "review_published_at": "2026-11-09T00:05:00Z",
            },
        )
    else:
        main["plans"] = [
            {
                "plan_id": "frozen-plan",
                "opportunity_id": opportunity_id if plan_state == "saved" else "other-opportunity",
                "instrument_id": main["instrument_id"],
            }
        ]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_payloads(page, "traditional")
        page.route("**/trading-workspace/opportunities?**", lambda route: route.fulfill(json=main))
        page.route(
            "**/opportunities/condition-fold-test/judgments?**",
            lambda route: route.fulfill(json={"judgments": []}),
        )
        page.goto(f"{BASE_URL}/traditional?horizon=weekly")
        panel = page.locator('details[data-region="conditions"]')
        summary = panel.locator(":scope > summary")
        expect(panel.locator(".tws-opportunity")).to_be_attached()
        expect(panel).to_have_js_property("open", plan_state == "saved")
        if plan_state != "saved":
            summary.click()
        expect(panel.get_by_text("入场区间下沿", exact=True).first).to_be_visible()
        expect(panel.get_by_text("保护止损", exact=True).first).to_be_visible()
        if plan_state == "creatable":
            entry_low = panel.locator('input[data-ws-plan-field="entry_zone_low"]')
            expect(entry_low).to_be_visible()
            expect(entry_low).to_have_value("3814.56")
            expect(panel.locator('input[data-ws-plan-field="amount"]')).to_be_editable()
            screenshot(page, "conditions-plan-editor.png")
            panel.locator('input[data-ws-plan-field="amount"]').fill("250")
            panel.locator('[data-ws-plan-action="preview"]').click()
            readback = "**/trading-workspace/plans/created-plan"
            pending = []
            page.route(
                re.compile(r"/trading-workspace/plans/?$"),
                lambda route: route.fulfill(json={"plan_id": "created-plan"}),
            )
            page.route(readback, lambda route: pending.append(route))
            with page.expect_request(readback):
                panel.locator('[data-ws-plan-action="save"]').click()
            summary.click()
            expect(panel).to_have_js_property("open", False)
            pending[0].fulfill(
                json={
                    "plan_id": "created-plan",
                    "opportunity_id": opportunity_id,
                    "instrument_id": main["instrument_id"],
                    "status": "draft",
                }
            )
            expect(panel.locator("[data-ws-plan-id]")).to_have_text("created-plan")
            expect(panel).to_have_js_property("open", True)
        elif plan_state == "saved":
            expect(panel.locator("[data-ws-saved-plan]")).to_be_visible()
            expect(panel.locator("[data-ws-plan-id]")).to_have_text("frozen-plan")
            screenshot(page, "conditions-saved-plan.png")
            summary.press("Space")
            page.get_by_role("button", name="读取信号记录").click()
            expect(page.locator("[data-ws-judgment-section]")).to_have_attribute(
                "data-ws-judgment-stage", "ready"
            )
            expect(panel).to_have_js_property("open", False)
            daily = {**main, "horizon": "daily", "opportunities": [], "plans": []}
            page.route(
                "**/trading-workspace/opportunities?**horizon=daily**",
                lambda route: route.fulfill(json=daily),
            )
            page.locator('[data-ws-horizon="daily"]').click()
            expect(panel.locator("[data-ws-condition-state]")).to_be_attached()
            expect(panel).to_have_js_property("open", False)
            page.locator('[data-ws-horizon="weekly"]').click()
            expect(panel.locator("[data-ws-plan-id]")).to_be_visible()
            expect(panel).to_have_js_property("open", True)
        else:
            blockers = panel.locator("[data-ws-plan-blocker]").first
            expect(blockers).to_be_visible()
            page.get_by_role("button", name="读取信号记录").click()
            expect(page.locator("[data-ws-judgment-section]")).to_have_attribute(
                "data-ws-judgment-stage", "ready"
            )
            expect(panel).to_have_js_property("open", True)
            expect(blockers).to_be_visible()
            screenshot(page, "conditions-plan-blockers-expanded.png")
            summary.press("Space")
            expect(blockers).to_be_hidden()
        browser.close()


@pytest.mark.parametrize("market", ["crypto", "traditional"])
def test_judgment_fold_survives_response_rerender(market):
    main, _, _, _ = published_payloads(market)
    main["opportunities"] = [
        {"opportunity_id": "fold-test", "primary_horizon": "weekly", "market": market}
    ]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        install_payloads(page, market)
        page.route("**/trading-workspace/opportunities?**", lambda route: route.fulfill(json=main))
        pending = []
        endpoint = "**/opportunities/fold-test/judgments?**"
        page.route(endpoint, lambda route: pending.append(route))
        response = page.goto(f"{BASE_URL}/{market}?horizon=weekly")
        assert response.status == 200
        section = page.locator("[data-ws-judgment-section]")
        toggle = section.locator("button[data-ws-judgment-toggle]")
        body = section.locator("#tws-judgment-body")
        expect(toggle).to_have_attribute("aria-controls", "tws-judgment-body")
        expect(toggle).to_have_attribute("aria-expanded", "true")
        assert not pending
        with page.expect_request(endpoint):
            body.get_by_role("button", name="读取信号记录").click()
        expect(section).to_have_attribute("data-ws-judgment-stage", "loading")
        toggle.click()
        expect(toggle).to_have_attribute("aria-expanded", "false")
        expect(body).to_be_hidden()
        assert len(pending) == 1
        pending[0].fulfill(json={"judgments": [{"judgment_id": "frozen-record", "side": "long"}]})
        expect(section).to_have_attribute("data-ws-judgment-stage", "ready")
        expect(toggle).to_have_text("展开")
        expect(body).to_be_hidden()
        toggle.press("Enter")
        expect(toggle).to_have_attribute("aria-expanded", "true")
        expect(body.locator("[data-ws-judgment-facts]")).to_be_visible()
        toggle.press("Space")
        expect(body).to_be_hidden()
        toggle.click()
        expect(body.locator("[data-ws-judgment-facts]")).to_be_visible()
        assert len(pending) == 1
        assert not errors
        screenshot(page, f"judgment-expanded-{market}.png")
        browser.close()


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
        # Measure in one scroll position after keyboard navigation in the readings.
        grid = page.locator(".tws-grid").bounding_box()
        reading = page.locator('[data-region="readings"]').bounding_box()
        chart = page.locator('[data-region="chart"]').bounding_box()
        controls = page.locator('[data-region="left-list"]').bounding_box()
        conditions = page.locator('[data-region="conditions"]').bounding_box()
        assert abs(chart["width"] - grid["width"]) < 2
        assert controls["y"] + controls["height"] <= reading["y"] < chart["y"]
        assert controls["height"] < 60
        assert reading["y"] + reading["height"] <= conditions["y"]
        assert conditions["y"] + conditions["height"] <= chart["y"]
        assert conditions["height"] < 130
        assert page.locator(".tws-left, .tws-right").count() == 0
        open_price_details(page)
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
        canvas.evaluate("el => el.scrollIntoView({block: 'center', behavior: 'instant'})")
        box = canvas.bounding_box()
        pointer_x, pointer_y = box["x"] + box["width"] * 0.4, box["y"] + box["height"] * 0.5
        assert canvas.evaluate(
            "(el, [x, y]) => el.contains(document.elementFromPoint(x, y))", [pointer_x, pointer_y]
        )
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
        page.locator(".tws-technical-readings article").first.wait_for()
        open_price_details(page)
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
            gaps=["short_tool_missing", "no_verifiable_target"],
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
        expect(page.locator('[data-ws-reference="structure"]')).to_have_attribute(
            "data-source-state", "failed"
        )
        # 2026-11-21（Codex 复核 T02）：周线「该级别不提供结构确认」是**永久限制**，
        # 结构数据读取失败是**临时缺数**。两者可以同时成立，必须并列说明——旧断言
        # 要求只显示"分析尚未就绪"，会让读者把永久限制当成"再等等就好"。
        page.locator('details[data-region="conditions"] > summary').click()
        condition_text = page.locator(".tws-condition-empty").inner_text()
        assert "该交易级别暂不提供结构确认" in condition_text
        assert "分析尚未就绪，交易条件待确认。" in condition_text
        open_price_details(page)
        expect(page.locator(".tws-candle")).to_have_count(220)
        assert page.locator(".tws-pattern-region").count() == 0
        assert page.locator(".tws-gap-status").bounding_box()["height"] < 35
        for text in ("周 K 聚合", "做空能力", "当前仅评估多头", "归档真实值"):
            assert text not in page.locator(".tws-root").inner_text()
        screenshot(page, "traditional-missing-structure.png")
        assert not errors, errors
        browser.close()


@pytest.mark.parametrize("change_market_symbol", [False, True])
def test_expand_during_cold_read_is_scoped_to_original_selection(change_market_symbol):
    held, errors = [], []
    main, _, _, _ = published_payloads()
    ids = [f"{name}-usdt-perp" for name in ("btc", "eth", "hype", "okb")]

    def versions(route):
        selected = ids[1] if ids[1] in route.request.url else ids[0]
        route.fulfill(
            json={
                "instrument_id": selected,
                "instruments": {"crypto": ids},
                "capabilities": {"crypto": {"weekly": True}},
            }
        )

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_payloads(page)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("response", lambda r: errors.append(r.url) if r.status >= 400 else None)
        page.route("**/trading-workspace/versions?**", versions)
        page.route("**/trading-workspace/opportunities?**", lambda route: held.append(route))
        assert (
            page.goto(f"{BASE_URL}/crypto?horizon=weekly", wait_until="domcontentloaded").status
            == 200
        )
        choices = page.locator("[data-ws-instrument]")
        expect(choices).to_have_count(4)
        assert choices.evaluate_all("items => items.map(e=>e.dataset.wsInstrument)") == ids
        fold = page.locator("[data-ws-chart-fold]")
        fold.locator("summary").click()
        expect(fold).to_have_js_property("open", True)
        assert len(held) == 1
        if change_market_symbol:
            with page.expect_request("**/trading-workspace/opportunities?*eth-usdt-perp*"):
                choices.nth(1).click()
            expect(fold).to_have_js_property("open", False)
            assert "instrument=eth-usdt-perp" in page.url
            expect(page.locator("[data-ws-chart-canvas]")).to_have_count(0)
        else:
            held[0].fulfill(json=main)
            expect(page.locator("[data-ws-chart-canvas]")).to_be_visible()
            expect(fold).to_have_js_property("open", True)
            expect(choices.first).to_have_attribute("aria-current", "true")
        assert not errors
        browser.close()
