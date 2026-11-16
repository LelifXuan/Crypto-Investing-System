"""Actual reference producer -> existing SVG/system card, three viewports.

Browser plugin not available; repository Playwright on an owned backend.
These deterministic candles prove rendered states, not market profitability.
"""

from decimal import Decimal

import pytest
from playwright.sync_api import expect, sync_playwright
from test_structure_geometry_browser import install_geometry
from test_swing_relative import sample
from test_workbench_browser_contract import BASE_URL, capture_workbench

from app.schemas.market import CandleRead
from app.services.structure.snapshot_service import StructureSnapshotService


@pytest.mark.parametrize("viewport", [(2560, 1440), (2560, 1600), (390, 844)])
@pytest.mark.parametrize("kind", ["ready", "short", "no_anchors"])
def test_swing_observation_or_missing_state_is_visible_without_false_confirmation(viewport, kind):
    rows, _ = sample(n=7 if kind == "short" else 100)
    if kind == "no_anchors":
        for i, c in enumerate(rows):
            c.open = c.close = Decimal(100 + i)
            c.high = c.close + 1
            c.low = c.close - 1
    candles = [
        CandleRead(
            candle_id=i,
            instrument_id="hype-usdt-perp",
            timeframe="4h",
            source="swing-fixture",
            **vars(c),
        )
        for i, c in enumerate(rows)
    ]
    payload = (
        StructureSnapshotService(None)
        ._build_bundle_from_candles(
            "hype-usdt-perp", "4h", candles, cache_state="fresh", include_geometry=True
        )
        .model_dump(mode="json")
    )
    swing = next(s for s in payload["snapshot"]["systems"] if s["system"] == "swing")
    ready = kind == "ready"
    assert swing["status"] == ("observed" if ready else "unavailable")
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": viewport[0], "height": viewport[1]})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        install_geometry(page, payload)
        response = page.goto(BASE_URL + "/structure-page", wait_until="domcontentloaded")
        assert response.status == 200 and "形态结构" in page.title()
        expect(page.locator(".structure-chart-svg")).to_be_visible()
        expect(page.locator(".structure-systems-evidence")).to_be_visible()
        card = page.locator(".structure-system-merge").first
        expect(card).to_contain_text("摆动观察" if ready else "数据不足")
        expect(card).not_to_contain_text("已识别")
        expect(card).not_to_contain_text("突破强度")
        if ready:
            expect(card).to_contain_text("不代表已确认")
        else:
            assert swing["weight"] == swing["weighted_contribution"] == 0
            assert payload["snapshot"]["overall"]["regime"] == "unknown"
            assert not [
                item for item in payload["snapshot"]["active_items"] if item["system"] == "swing"
            ]
            expect(card).to_contain_text("待确认")
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        capture_workbench(page, f"swing-{kind}-{viewport[0]}x{viewport[1]}")
        assert not errors, errors
        browser.close()
