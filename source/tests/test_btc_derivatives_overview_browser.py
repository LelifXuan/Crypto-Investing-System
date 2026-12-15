"""Browser plugin not available: repository Playwright, owned test backend.

Flow: derivatives cold load -> directional overview -> refresh / filter / SPA
-> overview and finite chart data remain consistent. Fixtures are not live feeds.
"""

import os
import time
from copy import deepcopy
from pathlib import Path

from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_btc_derivatives_overview import analysis
from test_command_palette_browser_contract import fixture_api
from test_workbench_browser_contract import BASE_URL, _btc_payload


def payload_for(**overrides):
    payload = _btc_payload()
    payload["joint_analysis"] = analysis(**overrides)
    return payload


def install(page, state):
    def route_api(route):
        url = route.request.url
        if "/btc-derivatives/dashboard/refresh" in url:
            state["refreshes"] = state.get("refreshes", 0) + 1
            if state.get("next"):
                state["payload"] = state.pop("next")
            route.fulfill(json={"status": "success"})
        elif "/btc-derivatives/dashboard" in url:
            if state.get("next"):
                state["payload"] = state.pop("next")
            state["queries"] = state.get("queries", []) + [url]
            route.fulfill(json=state["payload"])
        else:
            fixture_api(route)

    page.route("**/api/v1/**", route_api)


def finite_chart(page):
    page.wait_for_function("""() => {
      const canvas = document.querySelector('#btc-chart-leverage_pressure_timeline');
      const chart = canvas && window.Chart?.getChart(canvas);
      return chart?.data.datasets.some(ds => ds.data.some(v => Number.isFinite(v)));
    }""")
    return page.evaluate("""() => Chart.getChart(
      document.querySelector('#btc-chart-leverage_pressure_timeline')).data.datasets.map(d=>d.data)
    """)


def capture(page, name):
    # resolve() 固定为绝对路径：Playwright 在执行器线程里按进程 cwd 解析相对路径，
    # 长跑中 cwd 失效曾导致 open() EINVAL（2026-11-25 全量基线）。
    folder = Path(os.environ.get("WORKBENCH_SCREENSHOT_DIR", "tests/screenshots")).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    page.locator("details").evaluate_all("els => els.forEach(el => el.open = true)")
    guide = page.locator(".page-guide-fab")
    if guide.count() and guide.get_attribute("aria-expanded") == "false":
        guide.click()
    # Disclosure clicks can leave a compositor smooth-scroll delta queued even
    # after an instant jump. Cancel at the current position and drain two frames
    # before aligning the screenshot; keep the exact scrollY==0 assertion.
    page.evaluate("""async () => {
      scrollTo({top:scrollY,behavior:'instant'});
      await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
    }""")
    page.evaluate("scrollTo({top:0,behavior:'instant'})")
    page.wait_for_function("scrollY === 0")
    page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
    # 不走 playwright 的 async_writefile；返回字节后由测试进程写盘。本机对
    # 同名 PNG 的快速连续重写偶发 OSError EINVAL（AV/过滤驱动类瞬时错误，
    # 与 engineering-guidelines「WinError 5/32/33 重试」同族），有界重试消解。
    png = page.screenshot(full_page=True)
    destination = folder / f"btc-overview-{name}.png"
    for attempt in range(5):
        try:
            destination.write_bytes(png)
            break
        except OSError:
            if attempt == 4:
                raise
            time.sleep(0.005 * (2**attempt))


def test_capture_drains_a_queued_scroll_delta_before_aligning_full_page():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.set_content('<main style="height:3000px">Scroll alignment regression</main>')
        page.evaluate("""() => {
          const native = window.scrollTo.bind(window);
          let calls = 0;
          window.scrollTo = options => {
            native(options);
            if (++calls === 1) requestAnimationFrame(() => native({top:21,behavior:'instant'}));
          };
        }""")
        capture(page, "queued-scroll-delta")
        assert page.evaluate("scrollY") == 0
        browser.close()


def test_overview_distinguishes_all_directions_partial_and_stale_without_changing_chart():
    cases = [
        ("bullish", {"price_oi_state": "price_up_oi_up", "skew_state": "call_skew_high"}, "偏多"),
        ("bearish", {"price_oi_state": "price_down_oi_up", "skew_state": "put_skew_high"}, "偏空"),
        ("mixed", {"price_oi_state": "price_up_oi_up", "skew_state": "put_skew_high"}, "多空分歧"),
        ("neutral", {}, "多空均衡"),
        (
            "bearish",
            {"price_oi_state": "data_insufficient", "skew_state": "put_skew_high"},
            "期权偏空",
        ),
        (
            "unknown",
            {"price_oi_state": "data_insufficient", "skew_state": "data_insufficient"},
            "方向待确认",
        ),
    ]
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        state = {}
        install(page, state)
        original = None
        for index, (direction, inputs, label) in enumerate(cases):
            state["payload"] = payload_for(**inputs)
            if index == 4:
                state["payload"]["joint_analysis"]["options_direction"] = {
                    "term_states": {"near_term": "DOWNSIDE_PROTECTION"},
                }
                state["payload"]["data_quality"] = {
                    "greeks_coverage": {"effective_delta_source": "model_estimate"},
                }
            response = page.goto(BASE_URL + "/btc-derivatives-page")
            assert response.status == 200
            overview = page.locator(".btc-direction-overview")
            expect(overview).to_have_attribute("data-direction", direction)
            expect(overview.locator("h2")).to_have_text(label)
            expect(overview.locator(".btc-direction-axis")).to_have_count(4)
            assert overview.locator(".btc-direction-conditions").count() == 0
            assert (
                "转多关注" not in overview.inner_text() and "转空关注" not in overview.inner_text()
            )
            assert overview.bounding_box()["height"] < 190
            assert page.locator("#btc-refresh").count() == 0
            assert (
                overview.bounding_box()["y"]
                < page.locator('[data-chart-section="summary"]').bounding_box()["y"]
            )
            data = finite_chart(page)
            if original is None:
                original = deepcopy(data)
            assert data == original
            if index == 4:
                assert "旧快照" not in overview.inner_text()
                assert "Delta 估算" in overview.inner_text()
                assert "价仓变化数据不足" in overview.inner_text()
                assert "证据不全" not in overview.inner_text()
                assert "空头证据占优" not in overview.inner_text()
                assert "近月" in overview.inner_text() and "near_term" not in overview.inner_text()
            page.locator(".btc-audit-toggle").click()
            expect(page.locator(".btc-evidence-grid")).to_be_visible()
            capture(page, f"state-{index}")
        assert errors == []
        browser.close()


def test_overview_refresh_and_spa_keep_no_refresh_control_and_update_direction():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {
            "payload": payload_for(price_oi_state="price_down_oi_up", skew_state="put_skew_high")
        }
        install(page, state)
        page.goto(BASE_URL + "/btc-derivatives-page")
        expect(page.locator("#btc-direction-title")).to_have_text("偏空")
        state["payload"] = payload_for(price_oi_state="price_up_oi_up", skew_state="call_skew_high")
        wake_reader(page)
        expect(page.locator("#btc-direction-title")).to_have_text("偏多")
        assert state.get("refreshes", 0) == 0 and page.locator("#btc-refresh").count() == 0
        finite_chart(page)
        page.locator('[data-shell-action="toggle-tools"]').click()
        page.locator('[data-page-link="knowledge-base"]').first.click()
        expect(page.locator(".knowledge-hero")).to_be_visible()
        page.locator('[data-page-link="btc-derivatives"]').first.click()
        expect(page.locator("#btc-direction-title")).to_have_text("偏多")
        assert page.locator("#btc-refresh").count() == 0
        finite_chart(page)
        capture(page, "refreshed-spa")
        browser.close()


def test_overview_tablet_keeps_text_and_expanded_evidence_readable():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        state = {
            "payload": payload_for(price_oi_state="price_up_oi_up", skew_state="put_skew_high")
        }
        install(page, state)
        page.goto(BASE_URL + "/btc-derivatives-page")
        expect(page.locator("#btc-direction-title")).to_have_text("多空分歧")
        finite_chart(page)
        page.locator(".btc-audit-toggle").click()
        for selector in (
            ".btc-direction-header",
            ".btc-direction-axis",
        ):
            assert page.locator(selector).evaluate_all(
                "els => els.every(el => el.scrollWidth <= el.clientWidth + 1)"
            )
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        capture(page, "tablet")
        browser.close()
