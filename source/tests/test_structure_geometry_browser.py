"""Screened analytic shapes reach SVG; reject raw-geometry fallbacks.

Browser plugin not available: project Playwright with an owned backend.
The API fixture is synthetic; detector, payload and SVG transformations are real.
"""

import re
from datetime import datetime
from unittest.mock import patch

import pytest
from playwright.sync_api import expect, sync_playwright
from test_classic_geometry_contract import candle_reads
from test_command_palette_browser_contract import fixture_api
from test_workbench_browser_contract import BASE_URL, capture_workbench

from app.services.structure.snapshot_service import StructureSnapshotService


def structure_at_close(candles):
    """Run the real detector at the fixture close, independent of the host date."""
    from app.services.structure.swing_math import candle_close_at

    last = candles[-1]
    closed = candle_close_at(last.ts_open, last.timeframe)

    class FixtureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return closed.astimezone(tz)

    with patch("app.services.structure.snapshot_service.datetime", FixtureClock):
        bundle = StructureSnapshotService(None)._build_bundle_from_candles(
            last.instrument_id, last.timeframe, candles, cache_state="fresh", include_geometry=True
        )
    assert bundle.freshness_state == "fresh"
    return bundle.model_dump(mode="json")


def geometry_bundle(kind, scale="1", *, timeframe="4h", length=100):
    rows = candle_reads(kind, scale, timeframe=timeframe, length=length)
    return structure_at_close(rows)


def install_geometry(page, payload):
    timeframe = payload["snapshot"]["timeframe"]
    page.add_init_script(
        "localStorage.setItem('terminal.instrument_id','hype-usdt-perp');"
        f"localStorage.setItem('terminal.timeframe','{timeframe}');"
    )

    def route_api(route):
        if "/structure/tab/bundle" in route.request.url:
            route.fulfill(json=payload)
        elif "/structure/tab/refresh" in route.request.url:
            raise AssertionError("A render must not synchronously refresh the detector")
        else:
            fixture_api(route)

    page.route("**/api/v1/**", route_api)


@pytest.mark.parametrize(
    "kind,width,height,scale,timeframe,length",
    [
        ("rectangle_range", 2560, 1440, "1", "4h", 100),
        ("rectangle_range", 2560, 1600, "1", "4h", 100),
        ("rectangle_range", 390, 844, "1", "4h", 100),
        ("channel", 2560, 1440, "1", "4h", 100),
        ("rectangle_range", 2560, 1440, "0.000001", "4h", 100),
        ("channel", 2560, 1440, "1", "1d", 180),
    ],
)
def test_screened_primary_geometry_and_explicit_filter_controls(
    kind, width, height, scale, timeframe, length
):
    payload = geometry_bundle(kind, scale, timeframe=timeframe, length=length)
    primary = payload["snapshot"]["classic_patterns"]["primary"]
    assert primary is not None
    if kind == "rectangle_range":
        assert primary["confidence"] == 0.48
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        install_geometry(page, payload)
        response = page.goto(BASE_URL + "/structure-page", wait_until="domcontentloaded")
        assert response.status == 200 and "形态结构" in page.title()
        stamp = str(payload["candles"][-1]["ts_open"]).replace("T", " ")[:16]
        expect(page.locator(".structure-chart-meta")).to_contain_text(stamp + " UTC")
        expect(page.locator("body")).not_to_contain_text(payload["snapshot"]["snapshot_version"])
        expect(page.locator("#structure-summary-panel")).not_to_contain_text("综合置信度")
        expect(page.locator("#structure-summary-panel")).not_to_contain_text("权重")
        expect(page.locator(".structure-systems-details")).to_have_count(0)
        expect(page.locator(".structure-systems-evidence")).to_be_visible()
        classic_card = page.locator(".structure-system-merge").nth(1)
        expect(classic_card).to_contain_text(primary["display_name"])
        expect(classic_card).to_contain_text(primary["explanation"]["status_text"])
        tone = {"bullish": "bullish", "bearish": "bearish"}.get(
            primary["direction_bias"], "neutral"
        )
        expect(classic_card.locator(".status-chip")).to_have_class(re.compile(f".*chip-{tone}.*"))
        expect(page.locator(".structure-summary-overall")).to_have_count(0)
        polygon = page.locator('polygon[data-pattern-role="primary"]')
        expect(polygon).to_have_count(1)
        svg = page.locator(".structure-chart-svg")
        expect(svg).to_have_attribute("data-price-mode", "candles")
        active = page.locator('[data-structure-price-mode="candles"]')
        inactive = page.locator('[data-structure-price-mode="line"]')
        assert active.evaluate("e=>getComputedStyle(e).backgroundColor") != inactive.evaluate(
            "e=>getComputedStyle(e).backgroundColor"
        )
        count = page.locator(".structure-candle").count()
        assert 0 < count <= len(payload["candles"])
        if timeframe == "1d":
            assert count < len(payload["candles"]), "This case must exercise the cropped viewport"
        y_values = page.locator(".structure-candle rect").evaluate_all(
            "els=>els.map(e=>Number(e.getAttribute('y')))"
        )
        assert max(y_values) - min(y_values) > 100
        expect(page.locator(".structure-pattern-label")).to_contain_text(primary["display_name"])
        # Read one rendered frame atomically. Mobile mount can resize 320->286
        # between separate CDP turns; old polygon/new path is not one geometry.
        geometry = svg.evaluate("""svg => ({
          points: svg.querySelector('polygon[data-pattern-role="primary"]').getAttribute('points'),
          boundaries: Object.fromEntries(['upper_boundary','lower_boundary'].map(role =>
            [role, [...svg.querySelectorAll(
              `path[data-pattern-role="primary"][data-pattern-boundary="${role}"]`
            )].map(path => path.getAttribute('d'))]))
        })""")
        points = geometry["points"].split()
        for index, role, last in [
            (0, "upper_boundary", False),
            (1, "upper_boundary", True),
            (2, "lower_boundary", True),
            (3, "lower_boundary", False),
        ]:
            paths = geometry["boundaries"][role]
            assert len(paths) == 1
            coordinates = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", paths[0])]
            endpoint = coordinates[-2:] if last else coordinates[:2]
            corner = [float(v) for v in points[index].split(",")]
            assert max(abs(a - b) for a, b in zip(endpoint, corner, strict=True)) < 0.11
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        capture_workbench(page, f"geometry-{kind}-{timeframe}-{width}x{height}-{scale}")
        expect(page.locator(".structure-systems-evidence")).to_be_visible()
        expect(page.locator(".structure-system-merge").first).to_be_visible()
        capture_workbench(page, f"geometry-expanded-{kind}-{timeframe}-{width}x{height}-{scale}")
        page.locator("#structure-sidebar-toggle").click()
        before = polygon.get_attribute("points")
        page.get_by_role("button", name="收盘线", exact=True).click()
        expect(svg).to_have_attribute("data-price-mode", "line")
        expect(page.locator(".structure-candle")).to_have_count(0)
        assert polygon.get_attribute("points") == before
        assert page.evaluate("localStorage.getItem('structurePriceMode')") == "line"
        page.get_by_role("button", name="K线", exact=True).click()
        expect(svg).to_have_attribute("data-price-mode", "candles")
        assert polygon.get_attribute("points") == before
        control = page.locator('[data-dropdown-id="structure-confidence"]')
        control.click()
        page.get_by_role("option", name="0.70+", exact=True).click()
        expect(polygon).to_have_count(0)
        expect(page.locator(".structure-chart-svg")).to_be_visible()
        control.click()
        page.get_by_role("option", name="已筛选主形态", exact=True).click()
        expect(polygon).to_have_count(1)
        page.locator("#toggle-fill input").uncheck()
        expect(polygon).to_have_count(0)
        page.locator("#toggle-fill input").check()
        expect(polygon).to_have_count(1)
        page.locator("#toggle-boundary input").uncheck()
        expect(page.locator('path[data-pattern-boundary="upper_boundary"]')).to_have_count(0)
        expect(polygon).to_have_count(1)
        assert not errors
        browser.close()


@pytest.mark.parametrize(
    "version", ["classic-pattern-region-v1", "classic-pattern-region-v2", "unknown-version"]
)
def test_rejected_or_unknown_contract_never_resurrects_raw_classic_geometry(version):
    payload = geometry_bundle("rectangle_range")
    contract = payload["snapshot"]["classic_patterns"]
    rejected = contract["primary"]
    rejected.update(renderable=False, confidence=1, display_role="candidate")
    contract.update(version=version, primary=None, candidates=[rejected])
    assert any(g["system"] == "classic" for g in payload["snapshot"]["geometry"])
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        install_geometry(page, payload)
        page.goto(BASE_URL + "/structure-page", wait_until="domcontentloaded")
        expect(page.locator(".structure-chart-svg")).to_be_visible()
        expect(page.locator("polygon[data-pattern-type]")).to_have_count(0)
        expect(page.locator("path[data-pattern-boundary]")).to_have_count(0)
        assert not errors
        browser.close()
