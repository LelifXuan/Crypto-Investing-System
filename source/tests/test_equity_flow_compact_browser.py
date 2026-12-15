"""Compact equity panel geometry, drawer state and no-request interactions."""

from playwright.sync_api import expect, sync_playwright
from test_analysis_workbench import capture_errors
from test_equity_matrix_browser import install_responses
from test_equity_matrix_browser import publications as publications
from test_equity_progress_browser import frame
from test_workbench_browser_contract import BASE_URL


def _visible_tables(page):
    return page.locator("#equity-flows").evaluate(
        """el => [...el.querySelectorAll('table')]
        .filter(t => t.checkVisibility() && t.getBoundingClientRect().height > 0
          && !t.closest('details:not([open])')).length"""
    )


def test_compact_flow_market_drawer_geometry_and_state(publications):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = capture_errors(page)
        requests = []
        page.on(
            "request",
            lambda r: requests.append(r.url) if "/analysis/equity-flows" in r.url else None,
        )
        cash, board = publications["xmu-usdt"]
        next(row for row in board["rows"] if row["symbol"] == "MU")["window_net_pct"] = "-5"
        install_responses(page, publications)
        assert (
            page.goto(BASE_URL + "/stocks/structure?instrument=xmu-usdt&timeframe=1d").status == 200
        )
        page.locator("[data-equity-jump]").click()
        flow = page.locator("[data-eq-chart=flow]")
        expect(flow).to_be_visible()
        expect(page.locator("[data-eq-window]")).to_have_count(3)
        expect(page.locator("[data-eq-window='20']")).to_contain_text("20 / 20")
        assert _visible_tables(page) == 0
        # Select a historical day; drawer and range interactions must keep it.
        flow.focus()
        flow.press("Home")
        selected = flow.get_attribute("data-index")
        assert selected == "0"
        page.locator("[data-market-toggle]").click()
        market = page.locator("[data-eq-market]")
        expect(market.locator("[data-eq-market-card]")).to_be_visible()
        expect(market.locator("[data-market-group=equity] .eq-market-row")).to_have_count(5)
        expect(market.locator("[data-market-group=etf] .eq-market-row")).to_have_count(3)
        expect(market.locator('[data-market-symbol="MU"]')).to_have_attribute(
            "aria-current", "true"
        )
        expect(market.locator("[data-eq-market-summary]")).to_contain_text("截至")
        expect(market.locator("[data-eq-market-summary]")).to_contain_text("原股 5/5")
        expect(page.locator("[data-eq-benchmark=SOXX]")).to_have_attribute("aria-pressed", "true")
        expect(page.locator("[data-eq-comparison-chart]")).to_be_visible()
        geometry = page.evaluate("""() => {
          const panel = document.querySelector('#equity-flows');
          const top = panel.getBoundingClientRect().top + scrollY;
          const box = selector => {
            const el = document.querySelector(selector);
            const r = el.getBoundingClientRect();
            return {top: Math.round(r.top + scrollY - top),
              bottom: Math.round(r.bottom + scrollY - top)};
          };
          return {flow: box('[data-eq-chart=flow]'),
            pair: box('[data-eq-comparison-chart]')};
        }""")
        assert geometry["flow"]["top"] <= 650
        assert geometry["flow"]["bottom"] <= 1440
        assert geometry["pair"]["bottom"] <= 1440
        assert _visible_tables(page) == 0
        before_requests = len(requests)
        # Mode switch is client-side: no new request and the same shared scale values change.
        expect(market.locator('[data-market-symbol="MU"] .eq-market-reading')).to_have_text("-10%")
        page.locator("[data-eq-market-mode=window]").click()
        expect(page.locator("[data-eq-market-mode=window]")).to_have_attribute(
            "aria-pressed", "true"
        )
        expect(market.locator('[data-market-symbol="MU"] .eq-market-reading')).to_have_text("-5%")
        expect(market.locator("[data-eq-market-summary]")).to_contain_text("累计净占比")
        expect(market.locator("[data-eq-market-summary]")).to_contain_text("SPY 缺 1 个交易日")
        expect(market.locator("[data-eq-market-summary]")).not_to_contain_text("无缺口")
        # Drawer opens the full 12-column table and restores trigger/selection/scroll.
        trigger = page.locator('[data-eq-open="market-table"]')
        trigger.scroll_into_view_if_needed()
        scroll_before = page.evaluate("scrollY")
        trigger.click()
        drawer = page.locator("dialog[data-eq-drawer]")
        expect(drawer).to_be_visible()
        expect(drawer.locator("h2")).to_contain_text("亿美元")
        expect(drawer.locator("th")).to_have_count(12)
        expect(drawer.locator("tbody tr")).to_have_count(8)
        expect(drawer.locator("tbody tr").filter(has_text="MU")).to_contain_text("原股")
        assert page.locator("html").evaluate("el => getComputedStyle(el).overflow") == "hidden"
        page.keyboard.press("Escape")
        expect(drawer).to_be_hidden()
        expect(trigger).to_be_focused()
        assert page.locator("html").evaluate("el => getComputedStyle(el).overflow") != "hidden"
        assert abs(page.evaluate("scrollY") - scroll_before) <= 1
        expect(flow).to_have_attribute("data-index", selected)
        page.locator("[data-eq-open=windows]").click()
        expect(drawer.locator("h2")).to_contain_text("亿美元")
        page.keyboard.press("Escape")
        expect(drawer).to_be_hidden()
        # Range, size and benchmark switches stay local.
        page.locator("[data-eq-size=large]").click()
        page.locator("[data-eq-range='5']").click()
        page.locator("[data-eq-benchmark=QQQ]").click()
        expect(page.locator("[data-eq-benchmark=QQQ]")).to_have_attribute("aria-pressed", "true")
        expect(page.locator("[data-eq-comparison-chart]")).to_have_attribute(
            "data-day", "2026-12-11"
        )
        assert len(requests) == before_requests
        # History drawer: selecting a day closes it and focuses the plot.
        page.locator('[data-eq-open="history"]').click()
        expect(drawer.locator("tbody tr")).to_have_count(20)
        drawer.locator("[data-eq-day]").last.click()
        expect(drawer).to_be_hidden()
        expect(flow).to_be_focused()
        expect(page.locator("[data-eq-chart=flow] rect")).to_have_count(20)
        assert not errors
        browser.close()


def test_zero_outflows_reverse_large_orders_and_unknown_calendar(publications):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = capture_errors(page)
        cash, board = publications["xamd-usdt"]
        # Total buy/sell stays 52/48. Only the large and medium split changes.
        for item, large_buy in zip(cash["flows"][-2:], (28, 24), strict=True):
            item["large"].update(buy=str(large_buy), net=str(large_buy - 28))
            item["medium"].update(buy=str(42 - large_buy), net=str(32 - large_buy))
        next(row for row in board["rows"] if row["symbol"] == "QQQ")["missing_sessions"] = None
        install_responses(page, publications)
        page.goto(BASE_URL + "/stocks/structure?instrument=xamd-usdt&timeframe=1d")
        page.locator("[data-equity-jump]").click()
        bars = page.locator("[data-eq-window] .eq-window-track i")
        expect(bars).to_have_count(3)
        assert bars.evaluate_all("xs=>xs.map(x=>x.getBoundingClientRect().width)") == [0, 0, 0]
        direction = page.locator(".eq-day-direction")
        expect(direction).to_contain_text("与大单反向")
        page.locator("[data-eq-chart=flow]").press("ArrowLeft")
        expect(direction).to_contain_text("大单净额为零")
        expect(direction).not_to_contain_text("反向")
        page.locator("[data-market-toggle]").click()
        expect(page.locator("[data-eq-market-summary]")).to_contain_text("QQQ 日历待核对")
        expect(page.locator("[data-market-symbol=QQQ]")).to_contain_text("日历待核对")
        assert not errors
        browser.close()


def test_retry_retracts_revoked_history_without_removing_independent_market(publications):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = capture_errors(page)
        page.clock.install()
        install_responses(page, publications)
        page.goto(BASE_URL + "/stocks/structure?instrument=xmu-usdt&timeframe=1d")
        page.locator("[data-equity-jump]").click()
        page.locator("[data-market-toggle]").click()
        expect(page.locator("[data-eq-market-card]")).to_be_visible()
        page.locator("[data-eq-open=history]").click()
        drawer = page.locator("dialog[data-eq-drawer]")
        expect(drawer.locator("[data-eq-day]")).to_have_count(20)
        # The next independently verified publication contains only FINRA.
        _, board = publications["xmu-usdt"]
        publications["xmu-usdt"] = frame("short_volume", complete=True)["snapshot"], board
        with page.expect_response("**/api/v1/analysis/equity-flows?*"):
            page.clock.fast_forward(93000)
        expect(page.locator("[data-eq-chart=volume]")).to_be_visible()
        expect(page.locator("[data-eq-chart=flow]")).to_have_count(0)
        expect(drawer).to_be_hidden()
        expect(drawer.locator("[data-eq-day]")).to_have_count(0)
        expect(page.locator("[data-eq-market-card]")).to_be_visible()
        page.locator("[data-eq-open=market-table]").click()
        expect(drawer.locator("tbody tr")).to_have_count(8)
        assert not errors
        browser.close()


def test_drawer_closes_and_drops_focus_when_panel_disposes(publications):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = capture_errors(page)
        install_responses(page, publications)
        assert (
            page.goto(BASE_URL + "/stocks/structure?instrument=xmu-usdt&timeframe=1d").status == 200
        )
        page.locator("[data-equity-jump]").click()
        expect(page.locator("[data-eq-chart=flow]")).to_be_visible()
        page.locator('[data-eq-open="sources"]').click()
        drawer = page.locator("dialog[data-eq-drawer]")
        expect(drawer).to_be_visible()
        page.evaluate("document.querySelector('[data-eq-close]').click()")
        expect(page.locator("#equity-flows")).to_be_hidden()
        expect(page.locator("dialog[data-eq-drawer]")).to_have_count(0)
        assert page.locator("html").evaluate("el => getComputedStyle(el).overflow") != "hidden"
        assert not errors
        browser.close()
