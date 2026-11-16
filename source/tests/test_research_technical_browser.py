import os
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research
from test_workbench_browser_contract import BASE_URL


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_chart_first_dual_systems_fibonacci_anchor_edit_and_keyboard_readout(width, height):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.add_init_script("""(() => {
          const original = CanvasRenderingContext2D.prototype.stroke;
          window.researchStrokes = [];
          CanvasRenderingContext2D.prototype.stroke = function(...args) {
            window.researchStrokes.push({color:this.strokeStyle,width:this.lineWidth,alpha:this.globalAlpha});
            return original.apply(this,args);
          };
        })();""")
        state = {"with_fib": True}
        install_research(page, state)
        page.goto(f"{BASE_URL}/research-page")
        canvas = page.locator("#research-candle-chart")
        expect(canvas).to_have_attribute("data-chart-periods", "30,60,90,12,144,169,576,676")
        expect(canvas).to_have_attribute("data-fib-levels", "12")
        strokes = page.evaluate("window.researchStrokes")
        for color in ["#d9534f", "#d3aa18", "#3979d6"]:
            assert any(
                s["color"] == color and abs(s["width"] - 1.35) < 0.001 and s["alpha"] == 1
                for s in strokes
            )
        assert any(
            s["color"] == "#e99696" and s["width"] == 3 and abs(s["alpha"] - 0.55) < 0.001
            for s in strokes
        )
        assert any(s["color"] == "#98733e" and s["alpha"] == 1 for s in strokes)
        for period, color in [
            (30, "rgb(217, 83, 79)"),
            (60, "rgb(211, 170, 24)"),
            (90, "rgb(57, 121, 214)"),
        ]:
            assert (
                page.locator(f'.research-chart-legend [data-ema="{period}"]').evaluate(
                    "el => getComputedStyle(el,'::before').backgroundColor"
                )
                == color
            )
        expect(page.locator("#research-chart-readout")).to_contain_text(" · 量 ")
        expect(page.locator('.research-chart-legend [data-ema="12"]')).to_contain_text("EMA12")
        expect(page.locator('.research-chart-legend [data-ema="90"]')).to_have_text("EMA90")

        expect(page.locator(".research-system-status")).to_have_count(0)
        expect(page.locator("#research-context")).not_to_contain_text("同向偏多")
        expect(page.locator(".research-fib-prices")).to_contain_text("回撤 0.618")
        expect(page.locator(".research-fib-prices")).to_contain_text("拓展 1.618")
        expect(page.locator("#research-structureDetails-body")).to_have_count(0)
        if width == 2560:
            chart_box = canvas.bounding_box()
            assert chart_box["width"] > 1700 and chart_box["height"] >= height * 0.65
            assert chart_box["y"] < 500
            assert page.locator(".research-rail").bounding_box()["width"] <= 320
        canvas.focus()
        page.keyboard.press("Home")
        expect(canvas).to_have_attribute("data-cursor-index", "0")
        page.keyboard.press("ArrowRight")
        expect(canvas).to_have_attribute("data-cursor-index", "1")
        expect(page.locator("#research-chart-readout")).to_contain_text("UTC · 开")
        page.get_by_role("button", name="查看 / 调整锚点", exact=True).click()
        expect(page.locator("#research-fib-0 .dropdown-label")).to_contain_text("低点")
        page.locator("#research-fib-2").click()
        page.get_by_role("option", name="不使用第三点", exact=True).click()
        with page.expect_response(lambda r: "/chart?" in r.url and "fib_a=" in r.url):
            page.get_by_role("button", name="应用锚点", exact=True).click()
        expect(page.locator("#research-fibonacci")).to_contain_text("手选已确认锚点")
        expect(page.locator("#research-fibonacci")).to_contain_text("三点未齐，不生成拓展")
        expect(page.locator('[data-fib-kind="extension"]')).to_have_count(0)
        page.get_by_role("button", name="恢复自动锚点", exact=True).click()
        expect(page.locator("#research-fibonacci")).to_contain_text("自动已确认锚点")
        expect(page.locator('[data-fib-kind="extension"]')).to_have_count(5)
        page.locator('[data-chart-limit="60"]').click()
        expect(canvas).to_have_attribute("data-fib-levels", "12")
        page.wait_for_function(
            "document.querySelector('#research-candle-chart').dataset.cursorIndex === '59'"
        )
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        out = Path(
            os.getenv(
                "RESEARCH_SCREENSHOT_DIR", "../reports/crypto-upgrade-20261019/chart-first-browser"
            )
        )
        out.mkdir(parents=True, exist_ok=True)
        page.locator("#research-context h2").click()
        page.evaluate("window.scrollTo({top:0,left:0,behavior:'instant'})")
        page.wait_for_timeout(200)
        page.screenshot(path=str(out / f"technical-{width}x{height}.png"), full_page=True)
        assert not errors
        browser.close()


def test_frozen_legacy_chart_labels_original_profile_instead_of_inventing_ema90():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        install_research(page, {"price_formula": "crypto-price-v1"})
        page.goto(f"{BASE_URL}/research-page")
        expect(page.locator("#research-candle-chart")).to_have_attribute(
            "data-chart-periods", "30,60,120,144,169,576,676"
        )
        expect(page.locator(".research-system-status")).to_have_count(0)
        expect(page.locator('.research-chart-legend [data-ema="120"]')).to_have_text("EMA120")
        expect(page.locator('.research-chart-legend [data-ema="90"]')).to_have_count(0)
        expect(page.locator('.research-chart-legend [data-ema="12"]')).to_have_count(0)
        assert not errors
        browser.close()


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_removed_explanations_stay_absent_when_switching_timeframes(width, height):
    # Explicit response fixture for presentation; mathematical contact detection
    # is independently checked in test_research_vegas, not inferred from pixels.
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        state = {}
        install_research(page, state)
        for chart in state["price_charts"].values():
            chart["technical"]["vegas_observation"].update(
                contacts=[
                    {
                        "channel": "fast",
                        "subject": "price_range",
                        "relation": "range_overlap",
                        "approach": "above",
                        "lower": "105",
                        "upper": "110",
                    }
                ]
            )
        page.route(
            "**/api/v1/research/snapshots/**/chart**",
            lambda route: route.fulfill(
                json=state["price_charts"][unquote(urlsplit(route.request.url).path.split("/")[-2])]
            ),
        )
        page.goto(f"{BASE_URL}/research-page")
        canvas = page.locator("#research-candle-chart")
        expect(canvas).to_have_attribute("data-snapshot-id", re.compile(r"research-price:.*"))
        for timeframe in ("1d", "4h"):
            page.locator(f'[data-timeframe="{timeframe}"]').click()
            expect(page.locator(".research-chart-head h2")).to_contain_text(
                "日线" if timeframe == "1d" else "4H"
            )
            for name in ("vegas", "structureDetails", "provenance"):
                expect(page.locator(f'[data-research-disclosure="{name}"]')).to_have_count(0)
                expect(page.locator(f"#research-{name}-body")).to_have_count(0)
            expect(page.locator(".research-chart-legend")).to_contain_text("VEGAS")
        expect(page.locator("[data-vegas-observation]")).to_have_count(0)
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        assert not errors
        browser.close()
