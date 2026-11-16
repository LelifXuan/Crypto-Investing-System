"""Browser plugin absent: real SVG layout and frozen-reference presentation.

These fixtures exercise screen geometry, semantic data and keyboard disclosure,
including wide labels that cannot be verified by HTTP or syntax checks alone.
"""

import os
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright
from test_research_publication import publisher as publisher
from test_research_reference import reference_case as reference_case
from test_research_reference_divergence_browser import (
    reference_payloads as reference_payloads,
)
from test_research_reference_divergence_browser import (
    route_reference_api,
)
from test_research_workbench_api import api as api
from test_structure_annotation_browser import assert_no_overlap
from test_structure_geometry_browser import geometry_bundle, install_geometry
from test_workbench_browser_contract import BASE_URL, capture_workbench


@pytest.mark.parametrize("labels", [False, True])
def test_expanded_chart_allocates_only_the_annotation_width(labels):
    payload = geometry_bundle("rectangle_range")
    snapshot = payload["snapshot"]
    primary = snapshot["classic_patterns"]["primary"]
    snapshot["classic_patterns"].update(primary=None, candidates=[])
    snapshot["active_items"] = []
    snapshot["geometry"] = []
    snapshot["overall"]["text_decision"] = {
        "headline": "暂无明确形态边界",
        "message": (
            "当前没有同时通过质量门禁且可在图上验证的上下边界，"
            "系统不会把普通坐标范围描述为价格区间。"
        ),
        "permission": "仅观察",
    }
    if labels:
        primary["display_name"] = "超长名称用于验证标签折行后仍不覆盖价格与其他标签"
        snapshot["classic_patterns"]["primary"] = primary
        close = float(payload["candles"][-1]["close"])
        snapshot["geometry"] = [
            {
                "system": "profile",
                "points_json": [{"price": close + i * 0.001, "label": label}],
                "meta_json": {"confidence": 1},
            }
            for i, label in enumerate(
                ["VAH", "POC", "VAL", "超长名称用于验证标签折行后仍不覆盖价格与其他标签", "参考位"]
            )
        ]
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        install_geometry(page, payload)
        page.goto(BASE_URL + "/structure-page", wait_until="domcontentloaded")
        expect(page.locator(".structure-candle").first).to_be_visible()
        expect(page.locator("#structure-summary-panel")).to_be_visible()
        svg = page.locator(".structure-chart-svg")
        gutter = float(svg.get_attribute("data-annotation-gutter"))
        assert gutter == (176 if labels else 40)
        bounds = svg.evaluate("""svg => {
          const plot=svg.querySelector('.structure-svg-bg');
          const candles=svg.querySelectorAll('.structure-candle line');
          return {width:svg.viewBox.baseVal.width,plot:plot.width.baseVal.value,
            edge:plot.x.baseVal.value+plot.width.baseVal.value,
            last:Number(candles[candles.length-1].getAttribute('x1'))};
        }""")
        assert bounds["plot"] / bounds["width"] > 0.82
        assert abs(bounds["last"] - bounds["edge"]) < 0.1
        if labels:
            assert_no_overlap(page)
            assert page.locator("[data-structure-annotation] tspan").count() > 1
        guide = page.locator(".structure-price-guide")
        expect(guide).not_to_contain_text("执行权限")
        expect(guide).not_to_contain_text("质量门禁")
        if not labels:
            assert guide.bounding_box()["height"] < 45
        folder = Path(os.environ["WORKBENCH_SCREENSHOT_DIR"])
        folder.mkdir(parents=True, exist_ok=True)
        capture_workbench(page, f"chart-gutter-{labels}")
        assert errors == []
        browser.close()


@pytest.mark.parametrize("width,height", [(2560, 1440), (390, 844)])
@pytest.mark.parametrize("route", ["structure-page", "indicators-page"])
@pytest.mark.parametrize("timeframe", ["4h", "1d"])
def test_reference_disclosure_has_readable_groups_and_preserves_prices_and_clocks(
    reference_payloads, tmp_path, monkeypatch, width, height, route, timeframe
):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        page.add_init_script(
            "localStorage.setItem('terminal.instrument_id','btc-usdt-perp');"
            f"localStorage.setItem('terminal.timeframe','{timeframe}');"
        )
        calls, errors = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        route_reference_api(page, reference_payloads, calls)
        response = page.goto(BASE_URL + "/" + route, wait_until="domcontentloaded")
        assert response.status == 200
        host = page.locator("[data-research-reference]")
        folder = Path(os.getenv("VERIFY_SCREENSHOT_DIR", str(tmp_path))) / "structure-reading"
        folder.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("WORKBENCH_SCREENSHOT_DIR", str(folder))
        if route == "indicators-page":
            # The user removed this component from indicators. Preserve both
            # timeframe/viewport cases as negative UI/request assertions; the
            # shared disclosure still has full semantic checks on structure.
            expect(page.locator("#analysis-signal-cards > .signal-card")).to_have_count(9)
            expect(page.locator("#page-root")).to_have_attribute(
                "data-analysis-fetch-state", "idle"
            )
            page.wait_for_function("""() => [...document.querySelectorAll(
                '.analysis-chart-grid canvas')].filter(c => Chart.getChart(c)).length >= 6""")
            expect(host).to_have_count(0)
            assert "同源背离" not in page.locator("#page-root").inner_text()
            assert calls == [] and errors == []
            assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
            capture_workbench(page, f"{route}-{timeframe}-{width}-without-divergence")
            browser.close()
            return
        expect(host).to_contain_text("DIF底背离")
        summary = host.locator("summary")
        assert host.bounding_box()["height"] <= (65 if width > 1000 else 110)
        summary.focus()
        summary.press("Enter")
        expect(host.locator("details")).to_have_attribute("open", "")
        expect(host.get_by_role("heading", name="价位与触位", exact=True)).to_be_visible()
        expect(host.get_by_role("heading", name="指标配对", exact=True)).to_be_visible()
        metrics_table = host.locator(".reference-metrics").first
        expect(metrics_table.locator("tbody tr")).to_have_count(3)
        reading = page.evaluate(
            """async ({value,timeframe}) => {
              const {referenceReading}=await import('/static/ui/researchDivergence.js');
              const {macroNumber}=await import('/static/pages/research/macro_release_context.js');
              const r=referenceReading(value,{asset:'BTC',product:'SWAP',timeframe});
              const frame=value.divergences[timeframe==='1d'?'daily':'four_hour'];
              const event=frame.events.find(e=>e.event_id===r.eventId);
              return {prices:[r.validation,r.invalidation].map(macroNumber),
                metrics:event.metrics.map(m=>[macroNumber(m.first),macroNumber(m.second)]),
                clocks:[event.formed_close_ms,event.confirmation_close_ms,
                  value.data.prices.find(p=>p.series.timeframe===timeframe).snapshot.analysis.event_time_ms,
                  value.data.generated_at]
                  .map(ms=>ms==null?'—':new Date(ms).toISOString().slice(0,19).replace('T',' '))};
            }""",
            {"value": reference_payloads["BTC"], "timeframe": timeframe},
        )
        assert host.locator(".reference-levels dd").all_text_contents() == reading["prices"]
        for i, metrics in enumerate(reading["metrics"]):
            assert (
                metrics_table.locator("tbody tr").nth(i).locator("td").all_text_contents()[:2]
                == metrics
            )
        assert host.locator(".reference-reading-clocks dd").all_text_contents() == reading["clocks"]
        boxes = host.locator(".reference-reading-grid > section").evaluate_all(
            "els=>els.map(e=>{const r=e.getBoundingClientRect();return {x:r.x,y:r.y,w:r.width}})"
        )
        assert (abs(boxes[0]["y"] - boxes[1]["y"]) < 1) == (width > 1000)
        assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
        capture_workbench(page, f"{route}-{timeframe}-{width}")
        summary.press("Enter")
        expect(host.locator("details")).not_to_have_attribute("open", "")
        expect(summary).to_be_focused()
        assert errors == []
        browser.close()
