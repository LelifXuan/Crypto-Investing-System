"""One UTC snapshot clock across BTC, gold and ETF, independent of viewer zone.

Browser plugin unavailable; repository Playwright on the caller-owned backend.
Payloads are synthetic, not source availability or current price evidence.
"""

from urllib.parse import urlsplit

import pytest
from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api, navigate_with_sidebar
from test_workbench_browser_contract import _btc_payload, capture_workbench

CLOCK = "2026-10-29T19:28:04.123456Z"
EXPECTED = "2026-10-29 19:28 UTC"


def install(page, state):
    def respond(route):
        path = urlsplit(route.request.url).path
        if path == "/api/v1/btc-derivatives/dashboard":
            payload = _btc_payload()
            payload["data_timestamp"] = state["clock"]
            if state.get("single_point"):
                chart = payload["futures"]["charts"]["leverage_pressure_timeline"]
                chart["labels"] = ["2026-10-29"]
                for series in chart["datasets"]:
                    series["data"] = series["data"][-1:]
                chart["metadata"].update(
                    data_points=1,
                    history_contract={
                        "version": "btc-history-view.v1",
                        "bucket_precision": "date",
                        "window_as_of": "2026-10-29",
                    },
                )
        else:
            # P10 退役：gold / ETF 独立页已 307，其密度夹具不再需要。
            # 本模块只验证 btc-derivatives 的快照时钟（保留页）。
            fixture_api(route)
            return
        route.fulfill(json=payload)

    page.route("**/api/v1/**", respond)


def reveal(page):
    page.locator(".governance-ledger__snapshot").wait_for(state="attached")
    page.locator("details").evaluate_all("els=>els.forEach(e=>e.open=true)")
    return page.locator(".governance-ledger__snapshot")


@pytest.mark.parametrize("zone", ["UTC", "Asia/Shanghai", "America/New_York"])
def test_snapshot_clock_matches_utc_after_spa_and_automatic_reads(base_url, zone):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(
            viewport={"width": 2560, "height": 1440}, timezone_id=zone, reduced_motion="reduce"
        )
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        state = {"clock": CLOCK}
        install(page, state)
        assert (
            page.goto(base_url + "/btc-derivatives-page", wait_until="domcontentloaded").status
            == 200
        )
        snapshot = reveal(page)
        expect(snapshot.locator("strong")).to_have_text(EXPECTED)
        expect(snapshot.locator("small")).not_to_contain_text("UTC")
        # Equivalent offset changes neither the instant nor its display date.
        state["clock"] = "2026-10-30T03:28:04+08:00"
        wake_reader(page)
        expect(reveal(page).locator("strong")).to_have_text(EXPECTED)
        # An unqualified wall-clock string must not be silently called UTC.
        state["clock"] = "2026-10-29T19:28:04"
        wake_reader(page)
        expect(reveal(page).locator("strong")).to_have_text("—")
        expect(reveal(page).locator("small")).to_have_text("尚未更新")
        state["clock"] = CLOCK
        wake_reader(page)
        expect(reveal(page).locator("strong")).to_have_text(EXPECTED)
        # 2026-11-22：gold-allocation / ashare-etf 已随 P10 退役（307），侧栏无入口。
        # 只有 BTC 衍生品页渲染治理快照（.governance-ledger__snapshot），因此这里用
        # 两次往返（去知识百科再回来）覆盖「跨 SPA 切换后仍是同一 UTC 快照时钟」，
        # 而不是塞一个不渲染该组件的页面来凑参数。
        for round_index in (1, 2):
            page.goto(base_url + "/knowledge-page", wait_until="domcontentloaded")
            page.locator(".knowledge-sections").wait_for(timeout=30000)
            navigate_with_sidebar(page, "BTC 衍生品")
            page.wait_for_url("**/btc-derivatives-page")
            expect(reveal(page).locator("strong")).to_have_text(EXPECTED)
            expect(reveal(page).locator("small")).not_to_contain_text("UTC")
            assert not page.evaluate("document.documentElement.scrollWidth>innerWidth+1")
            capture_workbench(page, f"snapshot-clock-return{round_index}-{zone.replace('/', '-')}")
        assert not errors
        context.close()
        browser.close()


def test_snapshot_clock_fits_narrow_btc_panel_without_document_overflow(base_url):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844}, timezone_id="Asia/Shanghai")
        install(page, {"clock": CLOCK})
        page.goto(base_url + "/btc-derivatives-page", wait_until="domcontentloaded")
        expect(reveal(page).locator("strong")).to_have_text(EXPECTED)
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth+1")
        capture_workbench(page, "snapshot-clock-btc-narrow")
        browser.close()


def test_single_point_chart_keeps_marker_centered_and_history_tick_options(base_url):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install(page, {"clock": CLOCK, "single_point": True})
        page.goto(base_url + "/btc-derivatives-page", wait_until="domcontentloaded")
        page.wait_for_function("""()=>{
          const el=document.querySelector('#btc-chart-leverage_pressure_timeline');
          const c=window.Chart?.getChart(el);
          return c?.data.labels.length===1 && c.chartArea.width>1000;
        }""")
        result = page.locator("#btc-chart-leverage_pressure_timeline").evaluate("""el=>{
          const c=Chart.getChart(el), point=c.getDatasetMeta(0).data[0];
          return {offset:c.options.scales.x.offset, radius:point.options.radius,
            x:point.x, center:(c.chartArea.left+c.chartArea.right)/2,
            tick:c.options.scales.x.ticks.callback(0)};
        }""")
        assert result["offset"] and result["radius"] >= 4
        assert abs(result["x"] - result["center"]) <= 1
        assert result["tick"] == "10-29"
        browser.close()
