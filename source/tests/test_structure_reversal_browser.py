"""Default chart keeps a developing lower-timeframe reversal alongside its daily context."""

from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api
from test_structure_workbench import structure_payload
from test_workbench_browser_contract import BASE_URL, capture_workbench


def test_forming_four_hour_w_and_daily_m_are_visible_while_range_is_primary():
    payload = structure_payload()
    snapshot = payload["snapshot"]
    snapshot.update(timeframe="4h", instrument_id="btc-usdt-perp")
    # Synthetic short downswing, neckline rally, and a second test at the same low.
    turns = [(178, 127.0), (195, 119.5), (213, 122.5), (230, 119.5), (239, 120.2)]
    for (start, a), (end, b) in zip(turns, turns[1:], strict=False):
        for i in range(start, end + 1):
            close = a + (b - a) * (i - start) / (end - start)
            payload["candles"][i].update(
                open=f"{close - 0.05:.3f}",
                close=f"{close:.3f}",
                low=f"{close - 0.5:.3f}",
                high=f"{close + 0.5:.3f}",
            )
    anchors = [
        dict(role=role, time=payload["candles"][i]["ts_open"], price=price)
        for role, i, price in (
            ("first_extreme", 195, "119"),
            ("neckline", 213, "123"),
            ("second_extreme", 230, "119"),
        )
    ]
    w = dict(
        id="w4",
        pattern_type="double_bottom",
        stage="testing_second_extreme",
        anchors=anchors,
        levels=dict(neckline="123", take_profit_1="127", invalidation="119", pattern_height="4"),
    )
    m = dict(
        id="md",
        pattern_type="double_top",
        stage="confirmed",
        levels=dict(neckline="138", take_profit_1="120", invalidation="156", pattern_height="18"),
    )
    snapshot["classic_patterns"]["reversals"] = [w]
    payload["higher_timeframe"] = dict(
        timeframe="1d",
        status="active",
        last_closed_at="2026-08-10T00:00:00Z",
        reversal_patterns=[m],
        recent_reversals=[],
    )
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.add_init_script(
            "localStorage.setItem('terminal.instrument_id','btc-usdt-perp');"
            "localStorage.setItem('terminal.timeframe','4h');"
        )
        page.route(
            "**/api/v1/**",
            lambda route: (
                route.fulfill(json=payload)
                if "/structure/tab/bundle" in route.request.url
                else fixture_api(route)
            ),
        )
        assert page.goto(BASE_URL + "/structure-page", wait_until="domcontentloaded").status == 200
        four = page.locator('[data-reversal-period="4h"]')
        day = page.locator('[data-reversal-period="1d"]')
        expect(four).to_contain_text("W 底 · 第二底试探中")
        expect(four).to_contain_text("确认后第一目标 127")
        expect(day).to_contain_text("M 顶 · 颈线已确认")
        expect(day).to_contain_text("第一目标 120")
        expect(page.locator(".structure-reversal-context")).to_contain_text("反弹情景")
        expect(page.locator('[data-reversal-anchors="double_bottom"] circle')).to_have_count(3)
        expect(page.locator('[data-reversal-anchors="double_top"]')).to_have_count(0)
        capture_workbench(page, "reversal-daily-m-four-hour-w")
        # On the next publication the completed daily pattern becomes dated context.
        snapshot["classic_patterns"]["reversals"][0]["stage"] = "awaiting_neckline"
        payload["higher_timeframe"].update(
            reversal_patterns=[],
            status="no_pattern",
            recent_reversals=[m | dict(status="completed", ended_at="2026-07-31T00:00:00Z")],
        )
        page.reload(wait_until="domcontentloaded")
        expect(four).to_contain_text("等待颈线确认")
        expect(day).to_contain_text("暂无进行中的 M 顶或 W 底")
        expect(day).to_contain_text("历史 · M 顶 · 已完成 · 当时第一目标 120")
        context = page.locator(".structure-reversal-context")
        expect(context).to_contain_text("日线 M 顶已达目标。4 小时 W 底正在等待收盘突破颈线")
        expect(context).to_contain_text("再评估续跌情景")
        capture_workbench(page, "completed-daily-m-four-hour-w")
        payload["higher_timeframe"]["is_stale"] = True
        page.reload(wait_until="domcontentloaded")
        expect(day).to_have_count(0)
        expect(page.locator(".structure-chart-svg")).to_be_visible()
        expect(context).to_have_count(0)
        assert not errors
        browser.close()
