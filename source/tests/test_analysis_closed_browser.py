"""Rendered closed-input publication, missingness and refresh identity contracts."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from automatic_read_support import wake_reader
from closed_reference_fixture import closed_reference_payload
from playwright.sync_api import expect, sync_playwright
from test_analysis_workbench import capture_errors
from test_command_palette_browser_contract import fixture_api
from test_workbench_browser_contract import BASE_URL, capture_workbench

from app.schemas.market import CandleRead
from app.services.closed_candles import REFERENCE_INPUT_CONTRACT


def payload(kind="down"):
    n = 8 if kind == "short" else 120
    now = datetime.now(UTC)
    end = now.replace(hour=now.hour // 4 * 4, minute=0, second=0, microsecond=0)
    rows = []
    for i in range(n):
        close = Decimal(1000 if kind == "flat" else 1000 + i if kind == "up" else 2000 - i)
        rows.append(
            CandleRead(
                candle_id=i,
                instrument_id="btc-usdt-perp",
                timeframe="4h",
                ts_open=end - timedelta(hours=4 * (n - i)),
                open=close,
                close=close,
                high=close + (0 if kind == "flat" else 2),
                low=close - (0 if kind == "flat" else 2),
                volume=Decimal(1),
                source="synthetic:closed-browser",
            )
        )
    result = closed_reference_payload(rows, "btc-usdt-perp", as_of=now)
    result.update(
        instrument_id="btc-usdt-perp",
        timeframe="4h",
        view_window="default",
        status="ready",
        cache_state="fresh",
        freshness_state="fresh",
        decision_state="ready",
        data_origin="snapshot",
        candle_contract_version=REFERENCE_INPUT_CONTRACT,
        input_metadata=result["_closed_input"],
        last_closed_at=end.isoformat(),
        source_updated_at=rows[-1].ts_open.isoformat(),
        snapshot_at=now.isoformat(),
        mark=None,
    )
    return result


def install(page, state):
    def route_api(route):
        url = route.request.url
        if "/analysis/bundle" in url:
            state.setdefault("reads", []).append(state["current"]["publication_id"])
            route.fulfill(json=state["current"])
        elif "/precompute/hint" in url:
            hint = route.request.post_data_json
            assert 1 <= hint["priority"] <= 9
            # Only count refreshes for the visible bundle. Slow screenshots
            # may also catch idle jobs for the other symbols and intervals.
            if hint["reason"] == "analysis_matrix_idle_warmup":
                assert not hint["visible"]
                assert (hint["instrument_id"], hint["timeframe"]) != ("btc-usdt-perp", "4h")
            else:
                state["hint_count"] = state.get("hint_count", 0) + 1
            route.fulfill(json={"status": "queued", "queued_keys": ["closed-browser-job"]})
        elif "/precompute/tasks/" in url:
            if state.get("mode") == "new":
                state["current"] = state["next"]
            elif state.get("mode") == "unchanged":
                state["current"] = deepcopy(state["next"])
                state["current"]["publication_id"] = state["original"]
            route.fulfill(
                json={
                    "status": (
                        "error"
                        if state.get("mode") == "error"
                        else "missing"
                        if state.get("mode") == "unknown"
                        else "completed"
                    ),
                    "last_error": "synthetic producer failure",
                }
            )
        else:
            fixture_api(route)

    page.route("**/api/v1/**", route_api)
    page.add_init_script("localStorage.setItem('terminal.timeframe','4h')")


@pytest.mark.parametrize("viewport", [(2560, 1440), (2560, 1600), (390, 844)])
@pytest.mark.parametrize("kind", ["short", "flat", "down"])
def test_missing_ratios_do_not_become_oversold_or_zero_cost(viewport, kind):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": viewport[0], "height": viewport[1]})
        state = {"current": payload(kind)}
        install(page, state)
        errors = capture_errors(page)
        response = page.goto(BASE_URL + "/indicators-page", wait_until="domcontentloaded")
        assert response.status == 200
        expect(page.locator("#analysis-signal-cards > .signal-card")).to_have_count(9)

        def card(name):
            return page.locator(f'[data-workbench-id="analysis:{name}"]').filter(
                has=page.locator(".signal-number")
            )

        rsi = card("rsi")
        if kind in {"short", "flat"}:
            expect(rsi.locator(".signal-number")).to_have_text("待确认")
            expect(rsi).to_contain_text("待确认")
            expect(rsi).not_to_contain_text("超卖")
            expect(page.locator(".analysis-chart-rsi .analysis-chart-empty")).to_have_text(
                "RSI 暂无可用数据"
            )
            expect(card("kdj")).to_contain_text("待确认")
            expect(card("cci").locator(".signal-number")).to_have_text("—")
            expect(card("cci")).not_to_contain_text("超跌修复")
        else:
            expect(rsi.locator(".signal-number")).to_have_text("0")
            expect(page.locator(".analysis-chart-rsi .analysis-chart-empty")).to_have_count(0)
        if kind == "short":
            expect(card("vwap")).to_contain_text("待确认")
            expect(card("macd")).to_contain_text("待确认")
            expect(page.locator(".analysis-chart-macd .analysis-chart-empty")).to_have_text(
                "MACD 暂无可用数据"
            )
            assert (
                page.locator("#analysis-macd-chart").evaluate(
                    "canvas => Chart.getChart(canvas).options.scales.y.display"
                )
                is False
            )
            values = page.evaluate("""() => Chart.getChart(document.querySelector(
                '#analysis-price-chart')).data.datasets.filter(d=>d.label.includes('VWAP'))
                .map(d=>d.data)""")
            assert values and all(v is None for series in values for v in series)
        else:
            expect(page.locator(".analysis-chart-macd .analysis-chart-empty")).to_have_count(0)
        assert page.title() and page.url.endswith("/indicators-page")
        expect(page.locator("#page-root")).to_have_attribute("data-analysis-fetch-state", "idle")
        assert not state.get("hint_count")
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        assert not page.locator(".analysis-skeleton-card").count()
        capture_workbench(page, f"closed-{kind}-{viewport[0]}x{viewport[1]}")
        assert errors == []
        browser.close()


def test_empty_indicator_charts_recover_when_full_history_arrives():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        first = payload("short")
        state = {
            "current": first,
            "original": first["publication_id"],
            "next": payload("down"),
            "mode": "new",
        }
        install(page, state)
        errors = capture_errors(page)
        page.goto(BASE_URL + "/indicators-page")
        expect(page.locator(".analysis-chart-macd .analysis-chart-empty")).to_be_visible()
        expect(page.locator(".analysis-chart-rsi .analysis-chart-empty")).to_be_visible()
        state["current"]["status"] = "stale"
        wake_reader(page)
        expect(page.locator(".analysis-chart-macd .analysis-chart-empty")).to_have_count(0)
        expect(page.locator(".analysis-chart-rsi .analysis-chart-empty")).to_have_count(0)
        expect(page.locator('[data-workbench-id="analysis:rsi"] .signal-number')).to_have_text("0")
        for chart_id in ("analysis-macd-chart", "analysis-rsi-chart"):
            assert (
                page.locator(f"#{chart_id}").evaluate(
                    "canvas => Chart.getChart(canvas).options.scales.y.display"
                )
                is True
            )
        assert not errors
        browser.close()


@pytest.mark.parametrize("mode", ["new", "unchanged", "error", "unknown"])
def test_completed_task_requires_a_new_publication_and_failure_hides_old_charts(mode):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        first = payload("up")
        state = {
            "current": first,
            "original": first["publication_id"],
            "next": payload("down"),
            "mode": mode,
        }
        install(page, state)
        errors = capture_errors(page)
        page.goto(BASE_URL + "/indicators-page")
        value = page.locator(
            '#analysis-signal-cards [data-workbench-id="analysis:rsi"] .signal-number'
        )
        expect(value).to_have_text("100")
        expect(page.locator("#page-root")).to_have_attribute("data-analysis-fetch-state", "idle")
        state["current"]["status"] = "stale"
        wake_reader(page)
        if mode == "new":
            expect(value).to_have_text("0")
            assert state["current"]["publication_id"] != state["original"]
            expect(page.locator(".analysis-recovery-note")).to_have_count(0)
        else:
            expect(page.locator(".analysis-recovery-note")).to_contain_text("暂不可用")
            expect(value).to_have_count(0)
            expect(page.locator(".analysis-chart-grid canvas, .chart-skeleton")).to_have_count(0)
            if mode == "unchanged":
                assert state["current"]["publication_id"] == state["original"]
                assert state["current"]["core_indicator_series"]["rsi_14"][-1] == "0"

        expect(page.locator("#page-root")).to_have_attribute("data-analysis-fetch-state", "idle")
        assert state.get("hint_count") == 1
        assert (
            len(state["reads"]) >= 2 if mode in {"new", "unchanged"} else len(state["reads"]) >= 1
        )
        capture_workbench(page, f"closed-refresh-{mode}")
        assert errors == []
        browser.close()
