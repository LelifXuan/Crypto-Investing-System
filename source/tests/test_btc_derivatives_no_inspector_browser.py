"""Metric rows/canvas stay read-only; meaningful context remains beside data.

Browser plugin not available; repository Playwright on an owned isolated backend.
"""

import os
import time
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api
from test_workbench_browser_contract import BASE_URL, _btc_payload, _json


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_derivatives_keeps_context_without_metric_drawers(width, height, tmp_path):
    payload = _btc_payload()
    payload["options"]["charts"]["options_risk_premium_history"] = {
        "status": "ok",
        "title": "期权情绪与保护成本",
        "type": "line",
        "labels": ["2026-08-29T00:00:00Z"],
        "datasets": [
            {
                "label": "Call 保护成本",
                "data": [0.02],
                "value_format": "percent",
                "unit": "percent",
                "y_axis_id": "y_cost",
            }
        ],
        "metadata": {"data_points": 2365, "actual_window": "90D", "providers": ["deribit"]},
    }
    payload["options"]["maturity_ladder"] = [
        {
            "expiry": "2026-09-25",
            "dte": 27,
            "maturity_band": "30D",
            "cycle": "MONTHLY",
            "put_wall": 100000,
            "max_pain": 110000,
            "call_wall": 120000,
            "skew_25d": {"status": "ok", "put_call_skew": 0.01},
            "protection_cost": {"put_protection_cost_pct": 0.02, "liquidity_status": "usable"},
            "data_status": "ok",
            "term_oi_share": 0.4,
        }
    ]
    payload["chart_layout"]["sections"].append(
        {"id": "options", "title": "期权结构", "charts": ["options_risk_premium_history"]}
    )

    def route_api(route):
        if (
            "/btc-derivatives/dashboard" in route.request.url
            and "/refresh" not in route.request.url
        ):
            _json(route, payload)
        else:
            fixture_api(route)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        problems = []
        page.on("pageerror", lambda error: problems.append(str(error)))
        page.on(
            "console",
            lambda msg: problems.append(msg.text) if msg.type in {"warning", "error"} else None,
        )
        page.route("**/api/v1/**", route_api)
        response = page.goto(
            BASE_URL + "/btc-derivatives-page?keep=yes&inspect=btc:metric:open-interest#context"
        )
        assert response.status == 200 and "衍生品" in page.title()
        chart = page.locator('[data-chart-id="leverage_pressure_timeline"] canvas')
        expect(chart).to_be_visible()
        assert (
            "inspect=" not in page.url and "keep=yes" in page.url and page.url.endswith("#context")
        )
        page.evaluate("""() => {
          history.pushState({...history.state,custom:42},'',
            '?keep=yes&inspect=btc:metric:protection-cost#context');
          dispatchEvent(new PopStateEvent('popstate',{state:history.state}));
        }""")
        assert "inspect=" not in page.url and "keep=yes" in page.url
        assert page.evaluate("history.state.custom") == 42
        cost = page.locator('[data-risk-chart-view="hedge_cost"]')
        expect(cost.locator("tbody tr")).to_have_count(1)
        assert "2.00%" in cost.inner_text() and "deribit" in cost.inner_text()
        assert (
            "Gate.io" in page.locator('[data-chart-id="leverage_pressure_timeline"]').inner_text()
        )
        chart.click()
        cost.locator("tbody tr").click()
        row = page.locator(".btc-maturity-table tbody tr")
        row.click()
        assert row.get_attribute("role") is None and row.get_attribute("tabindex") is None
        assert (
            page.locator(
                ".workbench-inspector, [data-workbench-selectable], #btc-open-summary-evidence"
            ).count()
            == 0
        )
        layout = page.locator(".btc-workbench-layout").bounding_box()
        primary = page.locator(".btc-workbench-primary").bounding_box()
        assert primary["width"] >= layout["width"] - 2
        page.locator(".btc-audit-toggle").click()
        expect(page.locator(".btc-evidence-grid")).to_be_visible()
        assert "Funding 与 OI 未形成单边共振" in page.locator(".btc-evidence-grid").inner_text()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        page.evaluate("scrollTo(0,0)")
        # 正式 runner 会设置 WORKBENCH_SCREENSHOT_DIR；直接 pytest 时退回 tmp_path，
        # 不因缺少 runner 环境变量而失败（同 test_automatic_updates_browser 的模式）。
        destination = Path(os.getenv("WORKBENCH_SCREENSHOT_DIR", str(tmp_path)))
        destination.mkdir(parents=True, exist_ok=True)
        # 同 capture()：返回字节后主线程写盘；对同名文件快速重写的偶发
        # OSError EINVAL（AV/过滤驱动类瞬时错误）做有界重试。
        png = page.screenshot(full_page=True)
        target = destination / f"derivatives-no-inspector-{width}x{height}.png"
        for attempt in range(5):
            try:
                target.write_bytes(png)
                break
            except OSError:
                if attempt == 4:
                    raise
                time.sleep(0.005 * (2**attempt))
        assert not problems
        browser.close()
