"""Holdings charts must not turn missing prices into apparent returns."""

import asyncio
import os
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright
from test_ashare_etf_equity_curve import _fetch, _make_point, _StubHistoryService
from test_etf_page_data_display_browser import install_etf_data

from app.schemas.etf_equity_curve import EtfEquityCurveResponse
from app.services.ashare_etf_equity import PositionRequest, build_equity_curve


def _holdings_payload(case):
    first, second, third = (date(2026, 8, n) for n in (1, 2, 3))
    one = [first, third] if case != "no_common" else [first]
    two = [second, third] if case != "no_common" else [second]
    source = {"563010": _fetch("563010", "SH", [_make_point(day, 1.0) for day in one])}
    if case != "missing":
        source["512660"] = _fetch("512660", "SH", [_make_point(day, 2.0) for day in two])
    result = asyncio.run(
        build_equity_curve(
            history_service=_StubHistoryService(source),
            positions=[
                PositionRequest("563010.SH", "563010", 100, Decimal("1")),
                PositionRequest("512660.SH", "512660", 200, Decimal("2")),
            ],
            cash=Decimal("50"),
            from_date=first,
            to_date=third,
        )
    )
    return EtfEquityCurveResponse.model_validate(result).model_dump(mode="json")


@pytest.mark.parametrize("case", ["late_start", "missing", "no_common"])
def test_holdings_coverage_reaches_the_rendered_page(base_url, case):
    payload = _holdings_payload(case)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on(
            "console",
            lambda message: errors.append(message.text) if message.type == "error" else None,
        )
        page.add_init_script("""localStorage.setItem('ashare.etf.dca.rebalance.v1',
          JSON.stringify({holdingsCash:'50', positions:{
            '563010.SH':{shares:100,costPrice:'1'},
            '512660.SH':{shares:200,costPrice:'2'}
          }}));""")
        install_etf_data(page)
        page.route("**/api/v1/ashare-etf/equity-curve", lambda route: route.fulfill(json=payload))
        response = page.goto(base_url + "/ashare-etf-page", wait_until="domcontentloaded")
        assert response.status == 200
        page.locator("#etf-equity-mode-holdings").click()
        root = page.locator("#etf-equity-curve")
        if case == "late_start":
            expect(root).to_contain_text("实际估值从 2026-08-03 开始")
            expect(root.locator(".etf-equity-stat").filter(has_text="累计收益率")).to_contain_text(
                "0%"
            )
            expect(root.locator("#etf-equity-canvas")).to_be_visible()
            chart = page.locator("#etf-equity-canvas").evaluate("""canvas => {
                const chart = window.Chart.getChart(canvas);
                return {labels: chart.data.labels,
                    pointRadius: chart.data.datasets[0].pointRadius,
                    centered: chart.options.scales.x.offset,
                    yLabels: chart.scales.y.ticks.map(tick => tick.label)};
            }""")
            assert chart["labels"] == ["2026-08-03"]
            assert chart["pointRadius"] > 0
            assert chart["centered"] is True
            assert len(set(chart["yLabels"])) > 1
            if output := os.getenv("WORKBENCH_SCREENSHOT_DIR"):
                page.evaluate(
                    "document.querySelector('#etf-equity-from-date').value = '2026-08-01'"
                )
                destination = Path(output)
                destination.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(destination / "etf-holdings-coverage.png"), full_page=True)
        elif case == "missing":
            expect(root).to_contain_text("已覆盖部分收益率")
            expect(root).to_contain_text("已覆盖部分最大回撤")
            expect(root).to_contain_text("部分持仓缺少行情，不代表完整账户")
        else:
            expect(root).to_contain_text("持仓在所选区间没有共同可用行情")
            expect(root.locator("#etf-equity-canvas")).to_have_count(0)
        assert not errors
        browser.close()


def test_holdings_drawdown_card_shows_the_actual_peak_then_trough(base_url):
    dates = [date(2026, 8, day) for day in range(1, 5)]
    points = [
        _make_point(day, price) for day, price in zip(dates, (1.0, 3.0, 1.8, 2.8), strict=True)
    ]
    service = _StubHistoryService(
        {code: _fetch(code, "SH", points) for code in ("563010", "512660")}
    )
    result = asyncio.run(
        build_equity_curve(
            history_service=service,
            positions=[
                PositionRequest("563010.SH", "563010", 100, Decimal("1")),
                PositionRequest("512660.SH", "512660", 200, Decimal("1")),
            ],
            cash=Decimal("0"),
            from_date=dates[0],
            to_date=dates[-1],
        )
    )
    payload = EtfEquityCurveResponse.model_validate(result).model_dump(mode="json")
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.add_init_script("""localStorage.setItem('ashare.etf.dca.rebalance.v1',
          JSON.stringify({positions:{
            '563010.SH':{shares:100,costPrice:'1'},
            '512660.SH':{shares:200,costPrice:'1'}
          }}));""")
        install_etf_data(page)
        page.route("**/api/v1/ashare-etf/equity-curve", lambda route: route.fulfill(json=payload))
        page.goto(base_url + "/ashare-etf-page", wait_until="domcontentloaded")
        page.locator("#etf-equity-mode-holdings").click()
        card = page.locator(".etf-equity-stat").filter(has_text="最大回撤")
        expect(card).to_contain_text("-40%")
        expect(card).to_contain_text("峰 900（2026-08-02）")
        expect(card).to_contain_text("谷 540（2026-08-03）")
        browser.close()
