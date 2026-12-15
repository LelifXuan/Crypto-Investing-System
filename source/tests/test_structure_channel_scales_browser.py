"""Actual public price case -> detector -> published contract -> default SVG.

Browser plugin not available: repository Playwright with an owned backend.
The captured price case is historical; no live market/forecast claim.
"""

import os
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api
from test_structure_annotation_browser import assert_no_overlap
from test_structure_channel_scales import actual_candles
from test_structure_geometry_browser import structure_at_close
from test_workbench_browser_contract import BASE_URL, capture_workbench

from app.schemas.market import CandleRead


def actual_bundle():
    candles = [
        CandleRead(
            candle_id=index,
            instrument_id="btc-usdt-perp",
            timeframe="1d",
            source="gateio:futures.candlesticks",
            **vars(row),
        )
        for index, row in enumerate(actual_candles())
    ]
    return structure_at_close(candles)


@pytest.mark.parametrize("width,height", [(2560, 1440), (1280, 800)])
def test_triangle_break_and_both_channels_visible_without_extra_requests(width, height):
    payload = actual_bundle()
    # Exercise an older published caption, without rebuilding its detector.
    payload["snapshot"]["classic_patterns"]["primary"]["display_name"] = "对称三角形"
    assert payload["snapshot"]["classic_patterns"]["primary"]["status"] == "breakdown_confirmed"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        errors, reads = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on(
            "console",
            lambda message: errors.append(message.text) if message.type == "error" else None,
        )
        page.add_init_script(
            "localStorage.setItem('terminal.instrument_id','btc-usdt-perp');"
            "localStorage.setItem('terminal.timeframe','1d');"
        )

        def api(route):
            if "/structure/tab/bundle" in route.request.url:
                reads.append(route.request.url)
                route.fulfill(json=payload)
            elif "/structure/tab/refresh" in route.request.url:
                raise AssertionError("Rendering must not rebuild a detector")
            else:
                fixture_api(route)

        page.route("**/api/v1/**", api)
        response = page.goto(BASE_URL + "/structure-page", wait_until="domcontentloaded")
        assert response.status == 200 and "形态结构" in page.title()
        svg = page.locator(".structure-chart-svg")
        expect(svg.locator('polygon[data-pattern-type="symmetrical_triangle"]')).to_have_count(1)
        expect(svg).to_contain_text("收敛三角形")
        expect(page.locator("#structure-summary-panel")).to_contain_text("收敛三角形")
        expect(page.locator("#page-root")).not_to_contain_text("对称三角形")
        expect(svg.locator('path[data-pattern-type="channel"]')).to_have_count(6)
        expect(svg.locator('path[data-channel-scale="broad"]')).to_have_count(3)
        expect(svg.locator('path[data-channel-scale="local"]')).to_have_count(3)
        expect(svg.locator('[data-structure-annotation="channel"]')).to_have_count(2)
        expect(svg.locator('[data-structure-annotation="channel-midline"]')).to_have_count(2)
        expect(svg).to_contain_text("较长下降通道")
        expect(svg).to_contain_text("近期下降通道")
        expect(svg).to_contain_text("较长通道中轴")
        expect(svg).to_contain_text("近期通道中轴")
        geometry = svg.evaluate("""svg => ['broad','local'].map(scale => {
          const line = role => svg.querySelector(
            `path[data-channel-scale="${scale}"][data-pattern-boundary="${role}"]`);
          const point = (line, end) => {
            const p = line.getPointAtLength(end ? line.getTotalLength() : 0);
            return {x:p.x,y:p.y};
          };
          const high=line('upper_boundary'),low=line('lower_boundary'),mid=line('channel_midline');
          const label=svg.querySelector(
            `text[data-channel-scale="${scale}"][data-structure-annotation="channel-midline"]`);
          return {ends:[false,true].map(end => [high,low,mid].map(line=>point(line,end))),
            sameTone:getComputedStyle(mid).stroke === getComputedStyle(label).fill,
            thin:Number(mid.getAttribute('stroke-width'))
              < Number(high.getAttribute('stroke-width')),
            light:Number(mid.getAttribute('opacity')) < Number(high.getAttribute('opacity'))};
        })""")
        for channel in geometry:
            assert channel["thin"] and channel["light"] and channel["sameTone"]
            for high, low, mid in channel["ends"]:
                assert max(abs(mid["x"] - point["x"]) for point in (high, low)) < 0.11
                assert abs(mid["y"] - (high["y"] + low["y"]) / 2) < 0.11
        assert_no_overlap(page)
        expect(page.locator(".structure-price-guide")).to_contain_text(
            "三角形下破后，仍在下降通道内"
        )
        assert svg.locator('polygon[data-pattern-type="channel"]').count() == 0
        before = len(reads)
        page.locator("#toggle-candidate input").uncheck()
        expect(svg.locator('path[data-pattern-type="channel"]')).to_have_count(0)
        expect(svg.locator('polygon[data-pattern-type="symmetrical_triangle"]')).to_have_count(1)
        page.locator("#toggle-candidate input").check()
        expect(svg.locator('path[data-pattern-type="channel"]')).to_have_count(6)
        page.locator("#toggle-boundary input").uncheck()
        expect(svg.locator('path[data-pattern-type="channel"]')).to_have_count(0)
        expect(svg.locator('[data-structure-annotation="channel-midline"]')).to_have_count(0)
        page.locator("#toggle-boundary input").check()
        expect(svg.locator('path[data-pattern-type="channel"]')).to_have_count(6)
        assert len(reads) == before and not errors
        capture_workbench(page, f"triangle-descending-channels-{width}")
        if destination := os.getenv("WORKBENCH_SCREENSHOT_DIR"):
            chart_image = Path(destination) / f"triangle-descending-channels-chart-{width}.png"
            svg.screenshot(path=str(chart_image))
        disclosure = page.locator("#structure-sidebar-toggle")
        if disclosure.get_attribute("aria-expanded") == "false":
            disclosure.click()
        expect(page.locator("#structure-summary-panel")).to_be_visible()
        expect(page.locator('path[data-pattern-type="channel"]')).to_have_count(6)
        capture_workbench(page, f"triangle-descending-channels-reading-{width}")
        assert not errors
        browser.close()


@pytest.mark.parametrize("invalid", ["missing_lower", "different_time", "crossed", "bad_price"])
def test_midline_requires_two_valid_matching_published_boundaries(invalid):
    payload = actual_bundle()
    channel = next(
        item
        for item in payload["snapshot"]["classic_patterns"]["candidates"]
        if item["pattern_type"] == "channel"
    )
    upper = next(line for line in channel["lines"] if line["role"] == "upper_boundary")
    lower = next(line for line in channel["lines"] if line["role"] == "lower_boundary")
    if invalid == "missing_lower":
        channel["lines"] = [upper]
    elif invalid == "different_time":
        lower["points"][0]["time"] = "2026-09-01T00:00:00Z"
    elif invalid == "crossed":
        lower["points"][0]["price"] = str(float(upper["points"][0]["price"]) + 100)
    else:
        upper["points"][0]["price"] = "NaN"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.add_init_script(
            "localStorage.setItem('terminal.instrument_id','btc-usdt-perp');"
            "localStorage.setItem('terminal.timeframe','1d');"
        )

        def api(route):
            if "/structure/tab/bundle" in route.request.url:
                route.fulfill(json=payload)
            else:
                fixture_api(route)

        page.route("**/api/v1/**", api)
        page.goto(BASE_URL + "/structure-page", wait_until="domcontentloaded")
        # The other valid channel retains its midline; a broken pair cannot
        # synthesize a new reference from one bound or a different time.
        expect(page.locator('path[data-pattern-boundary="channel_midline"]')).to_have_count(1)
        assert not errors
        browser.close()


def test_contraction_guide_preserves_triangle_with_channel_context():
    payload = actual_bundle()
    primary = payload["snapshot"]["classic_patterns"]["primary"]
    primary.update(
        status="forming",
        direction_bias="neutral",
        display_name="三角收敛（VCP 候选）",
        contraction=dict(
            leg_ranges_pct=["12.01", "8.46", "5.17"],
            volume_state="unavailable",
            width_ratio="0.56",
        ),
    )
    primary["explanation"]["status_text"] = "形态形成中"
    payload["target_progress"] = None
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.add_init_script(
            "localStorage.setItem('terminal.instrument_id','btc-usdt-perp');"
            "localStorage.setItem('terminal.timeframe','1d');"
        )

        def api(route):
            if "/structure/tab/bundle" in route.request.url:
                route.fulfill(json=payload)
            else:
                fixture_api(route)

        page.route("**/api/v1/**", api)
        assert page.goto(BASE_URL + "/structure-page", wait_until="domcontentloaded").status == 200
        guide = page.locator("[data-contraction-guide]")
        expect(guide).to_contain_text("三角收敛（VCP 候选） · 等待收盘突破")
        expect(guide).to_contain_text("12.01%、8.46%、5.17%")
        expect(guide).to_contain_text("同期成交量证据不足")
        expect(guide).to_contain_text("末端宽度为初始的 56")
        svg = page.locator(".structure-chart-svg").first
        expect(svg.locator('polygon[data-pattern-type="symmetrical_triangle"]')).to_have_count(1)
        expect(svg.locator('polygon[data-pattern-type="channel"]')).to_have_count(0)
        # SVG y increases downwards. Both rays end at a narrower published cross-section.
        for role, descending in (("upper_boundary", True), ("lower_boundary", False)):
            boundary = svg.locator(
                f'path[data-pattern-type="symmetrical_triangle"][data-pattern-boundary="{role}"]'
            )
            change = boundary.evaluate(
                "e=>e.getPointAtLength(e.getTotalLength()).y-e.getPointAtLength(0).y"
            )
            assert change > 0 if descending else change < 0
        capture_workbench(page, "contraction-price-and-volume")
        primary["contraction"]["volume_state"] = "not_contracting"
        primary["status"] = "breakdown_confirmed"
        page.reload(wait_until="domcontentloaded")
        expect(guide).to_contain_text("已收盘下破")
        expect(guide).to_contain_text("波段均量未充分收缩")
        assert not errors
        browser.close()
