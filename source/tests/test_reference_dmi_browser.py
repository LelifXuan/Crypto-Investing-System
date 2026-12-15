"""Rendered reference cards distinguish old formulas, undefined and real zero."""

import json
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright
from test_analysis_workbench import analysis_payload, capture_errors
from test_command_palette_browser_contract import fixture_api
from test_workbench_browser_contract import BASE_URL

from app.quant.directional import DMI_FORMULA_VERSION


@pytest.mark.parametrize("state", ["old_math", "undefined", "zero"])
@pytest.mark.parametrize("viewport", [(2560, 1440), (2560, 1600), (390, 844)])
def test_display_dmi_formula_and_availability(state, viewport):
    payload = analysis_payload(62)
    secondary = payload["secondary_indicator_series"]
    if state == "old_math":
        secondary.update(adx_14=[67] * 240, plus_di=[0] * 240, minus_di=[100] * 240)
    else:
        secondary.update(
            _dmi_formula=DMI_FORMULA_VERSION,
            adx_14=[None] * 240,
            plus_di=[None] * 240,
            minus_di=[None] * 240,
        )
        for candle in payload["candles"]:
            candle.update(high="102", low="100", close="101", open="101")
        if state == "zero":
            for key in ("adx_14", "plus_di", "minus_di"):
                secondary[key][-1] = 0
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": viewport[0], "height": viewport[1]})

        def route_api(route):
            if "/analysis/bundle" in route.request.url:
                route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))
            else:
                fixture_api(route)

        page.route("**/api/v1/**", route_api)
        errors = capture_errors(page)
        response = page.goto(f"{BASE_URL}/indicators-page", wait_until="domcontentloaded")
        assert response.status == 200
        card = page.locator('[data-workbench-id="analysis:adx"]')
        expect(card).to_be_visible()
        value = card.locator(".signal-number")
        viz = card.locator(".signal-viz--adx")
        if state == "old_math":
            expect(value).to_have_text("100 / 25 / 0")
            expect(card).to_contain_text("正向DI高于负向DI")
            expect(viz.locator(".viz-bar-row")).to_have_count(3)
            expect(viz.locator('[data-viz-key="ADX"] i')).to_have_attribute("data-viz-value", "100")
            expect(viz.locator('[data-viz-key="+DI"] i')).to_have_attribute("data-viz-value", "25")
            expect(viz.locator('[data-viz-key="-DI"] i')).to_have_attribute("data-zero", "true")
        elif state == "undefined":
            expect(value).to_have_text("待确认 / 待确认 / 待确认")
            expect(card).to_contain_text("尚未形成可用")
            expect(card).not_to_contain_text("单向运动强度较弱")
            expect(viz.locator(".viz-bar-row")).to_have_count(3)
            expect(viz.locator("i")).to_have_count(0)
            expect(viz.locator("b")).to_have_text(["—", "—", "—"])
        else:
            expect(value).to_have_text("0 / 0 / 0")
            expect(card).to_contain_text("单向运动强度较弱")
            expect(viz.locator("i")).to_have_count(3)
            expect(viz.locator('i[data-zero="true"]')).to_have_count(3)
            expect(viz.locator('i[data-viz-value="0"]')).to_have_count(3)
        expect(page.locator("#page-root")).to_have_attribute("data-analysis-fetch-state", "idle")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if viewport[0] == 390:
            geometry = page.locator("#analysis-signal-cards > .signal-card").evaluate_all(
                "cards=>cards.map(card=>{const r=card.getBoundingClientRect();"
                "return {x:r.x,y:r.y,w:r.width};})"
            )
            assert len(geometry) == 9 and min(item["w"] for item in geometry) >= 280
            assert max(item["x"] for item in geometry) - min(item["x"] for item in geometry) < 1
            assert all(a["y"] < b["y"] for a, b in zip(geometry, geometry[1:], strict=False))
        directory = os.environ.get("REFERENCE_SCREENSHOT_DIR")
        if directory:
            Path(directory).mkdir(parents=True, exist_ok=True)
            page.screenshot(
                path=str(Path(directory) / f"dmi-{state}-{viewport[0]}-{viewport[1]}.png"),
                full_page=True,
            )
        assert errors == []
        browser.close()
