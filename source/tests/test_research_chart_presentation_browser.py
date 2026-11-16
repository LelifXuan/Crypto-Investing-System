"""Browser plugin not available; Playwright checks the existing Canvas flow.

Flow: research -> read candle / Fib -> change scale / product -> same raw
evidence, quantity bars, separated labels and one visible analysis location.
"""

import json
import os
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research
from test_workbench_browser_contract import BASE_URL

PAINT = """(() => {
  window.chartText=[]; window.quantityBars=[];
  const fill=CanvasRenderingContext2D.prototype.fillText;
  const rect=CanvasRenderingContext2D.prototype.fillRect;
  CanvasRenderingContext2D.prototype.fillText=function(text,x,y,...args) {
    if(this.canvas.id==='research-candle-chart') window.chartText.push({
      text:String(text),x,y,width:this.measureText(text).width,color:this.fillStyle});
    return fill.call(this,text,x,y,...args);
  };
  CanvasRenderingContext2D.prototype.fillRect=function(x,y,w,h) {
    if(this.canvas.id==='research-candle-chart' && Math.abs(this.globalAlpha-.35)<.001)
      window.quantityBars.push({x,y,w,h});
    return rect.call(this,x,y,w,h);
  };
})();"""


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_chart_quantity_precision_fib_colors_and_single_reading_path(width, height, tmp_path):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.on(
            "console",
            lambda msg: errors.append(msg.text) if msg.type in {"error", "warning"} else None,
        )
        page.add_init_script(PAINT)
        state = {"with_fib": True}
        install_research(page, state)
        # Deliberate contrast fixture: quote turnover grows while raw quantity
        # halves. The bars must encode the latter, not a relabelled quote series.
        for chart in state["price_charts"].values():
            for point in chart["points"]:
                point["candle"].update(volume="2.246912", quote_volume="1000")
            chart["points"][-1]["candle"].update(volume="1.123456", quote_volume="100000")
        page.route(
            "**/api/v1/research/snapshots/**/chart**",
            lambda route: route.fulfill(
                json=state["price_charts"][unquote(urlsplit(route.request.url).path.split("/")[-2])]
            ),
        )
        page.goto(f"{BASE_URL}/research-page")
        canvas = page.locator("#research-candle-chart")
        expect(canvas).to_have_attribute("data-fib-levels", "12")
        expect(canvas).to_have_attribute("data-volume-basis", "base_asset")
        expect(canvas).to_have_attribute("data-volume-unit", "BTC")
        readout = page.locator("#research-chart-readout")
        expect(readout).to_contain_text(" · 量 1.12 BTC")
        assert not re.search(r"\d+\.\d{3,}", readout.inner_text())
        expect(readout).not_to_contain_text("EMA")
        assert (
            readout.bounding_box()["y"] + readout.bounding_box()["height"]
            <= canvas.bounding_box()["y"]
        )
        for selector in (
            ".research-system-status",
            ".research-market-facts",
            ".research-vegas-observation",
            ".research-fib-prices",
        ):
            expect(page.locator(selector)).to_be_hidden()
        bars = page.evaluate("window.quantityBars.slice(-120)")
        assert len(bars) == 120 and bars[-1]["h"] / bars[-2]["h"] == pytest.approx(0.5)
        labels = json.loads(canvas.get_attribute("data-label-layout"))
        fib = [x for x in labels if x["label"].startswith(("回撤", "拓展"))]
        assert len({x["color"] for x in fib}) >= 4
        assert all(x["color"] != x["priceColor"] for x in fib)
        assert all(not re.search(r"\d+\.\d{3,}", x["priceText"]) for x in fib)
        texts = page.evaluate("window.chartText")
        for item in fib:
            label = (
                item["label"].replace("回撤 ", "R ").replace("拓展 ", "E ")
                if width < 700
                else item["label"]
            )
            painted = [x for x in texts if x["text"] == label][-1]
            price = [
                x
                for x in texts
                if x["text"] == item["priceText"] and abs(x["y"] - painted["y"]) < 0.1
            ][-1]
            assert painted["x"] + painted["width"] + 5 <= price["x"]
            assert price["x"] + price["width"] <= canvas.bounding_box()["width"]
        before = canvas.get_attribute("data-input-hash")
        page.get_by_role("button", name="对数", exact=True).click()
        expect(canvas).to_have_attribute("data-price-scale", "log")
        assert canvas.get_attribute("data-input-hash") == before
        canvas.focus()
        page.keyboard.press("Home")
        expect(canvas).to_have_attribute("data-cursor-index", "0")
        page.keyboard.press("End")
        expect(readout).to_contain_text(" · 量 1.12 BTC")
        out = Path(os.getenv("RESEARCH_SCREENSHOT_DIR", str(tmp_path)))
        out.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(out / f"chart-clean-{width}x{height}.png"), full_page=True)
        page.get_by_role("button", name="查看 / 调整锚点", exact=True).click()
        expect(page.locator(".research-fib-prices")).to_be_visible()
        expect(page.locator(".research-fib-prices")).to_contain_text("回撤 0.618")
        assert not re.search(
            r"\d+\.\d{3,}", " ".join(page.locator(".research-fib-prices b").all_text_contents())
        )
        expect(page.locator("#research-vegas-body")).to_have_count(0)
        page.screenshot(path=str(out / f"chart-details-{width}x{height}.png"), full_page=True)
        page.get_by_role("button", name="SWAP", exact=True).click()
        expect(canvas).to_have_attribute("data-volume-basis", "contracts")
        expect(readout).to_contain_text(" · 量 1.12 张")
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        assert not errors
        browser.close()


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_missing_quantity_uses_whole_window_turnover_and_preserves_real_zero(
    width, height, tmp_path
):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.on(
            "console",
            lambda msg: errors.append(msg.text) if msg.type in {"error", "warning"} else None,
        )
        page.add_init_script(PAINT)
        state = {}
        install_research(page, state)
        for chart in state["price_charts"].values():
            for point in chart["points"]:
                point["candle"].update(volume=None, quote_volume="100")
            chart["points"][-1]["candle"]["quote_volume"] = "200"
        page.route(
            "**/api/v1/research/snapshots/**/chart**",
            lambda route: route.fulfill(
                json=state["price_charts"][unquote(urlsplit(route.request.url).path.split("/")[-2])]
            ),
        )
        page.goto(f"{BASE_URL}/research-page")
        canvas = page.locator("#research-candle-chart")
        readout = page.locator("#research-chart-readout")
        expect(canvas).to_have_attribute("data-volume-basis", "quote_currency")
        expect(canvas).to_have_attribute("data-volume-unit", "USDT")
        spot_id = canvas.get_attribute("data-snapshot-id")
        expect(readout).to_contain_text(" · 额 200 USDT")
        assert "成交额" in page.evaluate("window.chartText.map(x=>x.text)")
        bars = page.evaluate("window.quantityBars.slice(-120)")
        assert len(bars) == 120 and bars[-1]["h"] / bars[-2]["h"] == pytest.approx(2)
        identity = canvas.get_attribute("data-input-hash")
        page.get_by_role("button", name="对数", exact=True).click()
        canvas.focus()
        page.keyboard.press("Home")
        expect(readout).to_contain_text(" · 额 100 USDT")
        page.keyboard.press("End")
        expect(readout).to_contain_text(" · 额 200 USDT")
        assert canvas.get_attribute("data-input-hash") == identity
        out = Path(os.getenv("RESEARCH_SCREENSHOT_DIR", str(tmp_path)))
        out.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(out / f"chart-turnover-{width}x{height}.png"), full_page=True)
        page.get_by_role("button", name="SWAP", exact=True).click()
        expect(canvas).not_to_have_attribute("data-snapshot-id", spot_id)
        expect(canvas).to_have_attribute("data-volume-unit", "USDT")
        expect(canvas).to_have_attribute("data-volume-basis", "quote_currency")
        expect(readout).to_contain_text(" · 额 200 USDT")
        page.get_by_role("button", name="SPOT", exact=True).click()
        expect(canvas).to_have_attribute("data-snapshot-id", spot_id)
        expect(canvas).to_have_attribute("data-volume-basis", "quote_currency")
        chart = state["price_charts"][canvas.get_attribute("data-snapshot-id")]

        def draw():
            before = json.dumps(chart)
            # Read the renderer's output in the same browser task. Progressive
            # evidence can legitimately schedule a controller redraw afterwards.
            painted = page.evaluate(
                """async chart=>{
                  const {drawResearchChart}=await import('/static/pages/research/chart.js');
                  window.quantityBars=[]; window.chartText=[];
                  drawResearchChart(document.querySelector('#research-candle-chart'),chart);
                  return {bars:window.quantityBars,
                    readout:document.querySelector('#research-chart-readout').textContent,
                    basis:document.querySelector('#research-candle-chart').dataset.volumeBasis};
                }""",
                chart,
            )
            assert json.dumps(chart) == before
            return painted

        for quantity in ("0", None, "", " ", "NaN", "Infinity", "-1", False):
            for point in chart["points"]:
                point["candle"].update(volume=quantity, quote_volume="100000000")
            painted = draw()
            bars = painted["bars"]
            if quantity == "0":
                assert " · 量 0 BTC" in painted["readout"]
                assert len(bars) == 120 and all(bar["h"] == 0 for bar in bars)
            else:
                assert " · 额 100,000,000 USDT" in painted["readout"]
                assert len(bars) == 120 and all(bar["h"] > 0 for bar in bars)
        # A single missing quantity switches every bar and cursor to quote units.
        for point in chart["points"]:
            point["candle"].update(volume="2", quote_volume="100")
        chart["points"][0]["candle"]["volume"] = None
        chart["points"][-1]["candle"].update(volume="1", quote_volume="200")
        painted = draw()
        bars = painted["bars"]
        assert " · 额 200 USDT" in painted["readout"]
        assert bars[-1]["h"] / bars[-2]["h"] == pytest.approx(2)
        # A missing fallback value stays missing; it never becomes zero.
        chart["points"][-1]["candle"]["quote_volume"] = None
        painted = draw()
        assert len(painted["bars"]) == 119
        assert " · 额 待核验 USDT" in painted["readout"]
        for point in chart["points"]:
            point["candle"].update(volume=None, quote_volume=None)
        painted = draw()
        assert painted["bars"] == []
        assert " · 量 待核验 BTC" in painted["readout"]
        # Restoring quantities returns to the original quantity basis.
        for point in chart["points"]:
            point["candle"].update(volume="2", quote_volume="100")
        chart["points"][-1]["candle"].update(volume="1", quote_volume="200")
        painted = draw()
        bars = painted["bars"]
        assert painted["basis"] == "base_asset"
        assert " · 量 1 BTC" in painted["readout"]
        assert bars[-1]["h"] / bars[-2]["h"] == pytest.approx(0.5)
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        assert not errors
        browser.close()
