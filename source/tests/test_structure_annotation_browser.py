"""Crowded labels remain outside price geometry across rail and viewport changes.

Browser plugin not available: repository Playwright, owned isolated backend.
"""

import pytest
from playwright.sync_api import expect, sync_playwright
from test_structure_geometry_browser import geometry_bundle, install_geometry
from test_workbench_browser_contract import BASE_URL, capture_workbench


def annotation_boxes(page):
    return page.locator(".structure-chart-svg").evaluate("""svg => {
      const box=e=>{const r=e.getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height}};
      return {labels:[...svg.querySelectorAll('[data-structure-annotation]')].map(box),
        marks:[...svg.querySelectorAll(
          '.structure-candle, path[data-pattern-boundary], circle')].map(box),
        svg:box(svg)};
    }""")


def assert_plot_fills_width(page):
    page.wait_for_function("""() => {
      const panel = document.querySelector('#structure-chart-panel');
      const svg = panel?.querySelector('svg');
      if (!svg) return false;
      const css = getComputedStyle(panel);
      const inner = panel.clientWidth - parseFloat(css.paddingLeft) - parseFloat(css.paddingRight);
      return Math.abs(inner - svg.viewBox.baseVal.width) <= 1;
    }""")
    svg = page.locator(".structure-chart-svg")
    bounds = svg.evaluate("""svg => {
      const plot = svg.querySelector('.structure-svg-bg');
      const edge = plot.x.baseVal.value + plot.width.baseVal.value;
      const last = svg.querySelector('.structure-candle:last-of-type line');
      const candles = svg.querySelectorAll('.structure-candle line');
      return {right: svg.viewBox.baseVal.width - edge,
        last: Number((last || candles[candles.length-1]).getAttribute('x1')),
        edge, bottom: plot.y.baseVal.value + plot.height.baseVal.value,
        labels: [...svg.querySelectorAll('[data-structure-annotation]')].map(e => e.getBBox().y)};
    }""")
    assert 0 < bounds["right"] <= 48
    assert abs(bounds["last"] - bounds["edge"]) < 0.1
    assert all(y > bounds["bottom"] + 32 for y in bounds["labels"])


def assert_no_overlap(page):
    boxes = annotation_boxes(page)
    assert len(boxes["labels"]) >= 5

    def overlap(a, b):
        return (
            a["x"] < b["x"] + b["w"]
            and b["x"] < a["x"] + a["w"]
            and a["y"] < b["y"] + b["h"]
            and b["y"] < a["y"] + a["h"]
        )

    for index, label in enumerate(boxes["labels"]):
        assert not any(overlap(label, other) for other in boxes["labels"][index + 1 :])
        assert not any(overlap(label, mark) for mark in boxes["marks"])
        assert label["x"] >= boxes["svg"]["x"]
        assert label["x"] + label["w"] <= boxes["svg"]["x"] + boxes["svg"]["w"] + 1
        assert label["y"] + label["h"] <= boxes["svg"]["y"] + boxes["svg"]["h"] + 1


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_dense_levels_and_whole_sidebar_toggle(width, height):
    payload = geometry_bundle("rectangle_range")
    snapshot = payload["snapshot"]
    close = float(payload["candles"][-1]["close"])
    primary = snapshot["classic_patterns"]["primary"]
    primary["levels"]["breakout_confirm"] = close - 0.01
    primary["levels"]["invalidation"] = None
    primary["display_name"] = "箱体区间"
    snapshot["overall"]["text_decision"]["resolved_state"] = "breakout"
    snapshot["geometry"] = [g for g in snapshot["geometry"] if g["system"] != "profile"] + [
        {
            "system": "profile",
            "points_json": [{"price": close + offset, "label": label}],
            "meta_json": {"confidence": 1},
        }
        for label, offset in [("VAH", 0.001), ("POC", 0.002), ("VAL", 0.003)]
    ]
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        install_geometry(page, payload)
        response = page.goto(BASE_URL + "/structure-page", wait_until="domcontentloaded")
        assert response.status == 200 and "形态结构" in page.title()
        expect(page.locator(".structure-annotation-layer")).to_be_visible()
        expect(page.locator(".structure-systems-evidence")).to_be_visible()
        expect(page.locator(".structure-systems-details")).to_have_count(0)
        assert_no_overlap(page)
        capture_workbench(page, f"annotation-{width}x{height}")
        count = page.locator(".structure-candle").count()
        before = page.locator(".structure-chart-svg").bounding_box()["width"]
        page.locator("#structure-sidebar-toggle").click()
        expect(page.locator("#structure-summary-panel")).to_be_hidden()
        expect(page.locator("#structure-sidebar-toggle")).to_have_attribute(
            "aria-expanded", "false"
        )
        assert page.locator(".structure-candle").count() == count
        if width > 1180:
            assert page.locator(".structure-chart-svg").bounding_box()["width"] > before + 200
        assert_no_overlap(page)
        assert_plot_fills_width(page)
        capture_workbench(page, f"annotation-collapsed-{width}x{height}")
        page.reload(wait_until="domcontentloaded")
        expect(page.locator("#structure-summary-panel")).to_be_hidden()
        page.locator("#structure-sidebar-toggle").press("Enter")
        expect(page.locator(".structure-systems-evidence")).to_be_visible()
        assert_no_overlap(page)
        if width == 2560 and height == 1440:
            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_function(
                "document.querySelector('.structure-chart-svg').viewBox.baseVal.width < 400"
            )
            assert_no_overlap(page)
            page.set_viewport_size({"width": width, "height": height})
            page.wait_for_function(
                "document.querySelector('.structure-chart-svg').viewBox.baseVal.width > 1000"
            )
            assert_no_overlap(page)
        assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
        assert errors == []
        browser.close()


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600)])
def test_price_only_collapsed_chart_uses_available_width(width, height):
    payload = geometry_bundle("rectangle_range")
    snapshot = payload["snapshot"]
    snapshot["classic_patterns"]["primary"] = None
    snapshot["classic_patterns"]["candidates"] = []
    snapshot["geometry"] = []
    snapshot["active_items"] = []
    snapshot["overall"]["text_decision"] = {
        "resolved_state": "no_actionable_pattern",
        "headline": "仅展示价格走势",
        "message": "当前没有可用的经典形态边界，先观察价格与摆动结构。",
    }
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on(
            "console", lambda m: errors.append(m.text) if m.type in {"warning", "error"} else None
        )
        install_geometry(page, payload)
        page.goto(BASE_URL + "/structure-page", wait_until="domcontentloaded")
        expect(page.locator(".structure-candle").first).to_be_visible()
        page.locator("#structure-sidebar-toggle").click()
        expect(page.locator("#structure-summary-panel")).to_be_hidden()
        expect(page.locator("[data-structure-annotation]")).to_have_count(0)
        assert_plot_fills_width(page)
        count = page.locator(".structure-candle").count()
        for nav in ("collapsed", "expanded"):
            page.locator('[data-shell-action="toggle-sidebar"]').click()
            page.wait_for_function(
                """collapsed =>
                  document.body.classList.contains('is-sidebar-collapsed') === collapsed""",
                arg=nav == "collapsed",
            )
            assert_plot_fills_width(page)
            assert page.locator(".structure-candle").count() == count
            capture_workbench(page, f"price-only-{nav}-{width}x{height}")
        page.reload(wait_until="domcontentloaded")
        expect(page.locator("#structure-summary-panel")).to_be_hidden()
        assert_plot_fills_width(page)
        page.locator("#structure-sidebar-toggle").click()
        expect(page.locator("#structure-summary-panel")).to_be_visible()
        page.locator("#structure-sidebar-toggle").click()
        assert_plot_fills_width(page)
        assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
        assert errors == []
        browser.close()
