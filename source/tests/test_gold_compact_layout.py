"""Gold overview stays compact without hiding decision evidence or controls."""

from copy import deepcopy

import pytest
from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import navigate_with_sidebar
from test_gold_direction_card import LONG_PAYLOAD, NO_DATA_PAYLOAD, _route_gold
from test_workbench_browser_contract import capture_workbench


@pytest.mark.parametrize("width", [2560, 1500, 1280, 1180, 1100, 768, 390])
def test_gold_compact_layout_retains_evidence_and_refresh(base_url, width):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        height = {2560: 1440, 1500: 900, 1280: 720, 1180: 800, 1100: 800, 768: 1024, 390: 844}[
            width
        ]
        page = browser.new_page(
            viewport={"width": width, "height": height}, reduced_motion="reduce"
        )
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        payload = deepcopy(LONG_PAYLOAD)
        _route_gold(page, payload)
        page.route("**/api/v1/gold/derivatives**", lambda r: r.fulfill(json=payload["derivatives"]))
        page.goto(f"{base_url}/gold-allocation-page", wait_until="domcontentloaded")
        expect(page.locator(".gold-dip-check")).to_have_count(5)
        expect(page.locator(".gold-direction-driver")).to_have_count(3)
        expect(page.locator(".gold-mini-card")).to_have_count(8)
        expect(page.locator(".gold-recommend-amount")).to_contain_text("500 USD")
        expect(page.locator(".gold-direction-driver-detail").first).to_contain_text("MA50")
        expect(page.locator(".gold-dip-check-value").first).to_have_text("62.0 / ≤ 40")
        page.wait_for_function("document.fonts.status === 'loaded'")
        boxes = {
            key: page.locator(selector).bounding_box()
            for key, selector in {
                "header": ".gold-cockpit-header",
                "direction": ".gold-direction-card",
                "action": ".gold-spot-dca",
                "reference": ".gold-contract-ref",
            }.items()
        }
        if width > 1180:
            assert abs(boxes["direction"]["y"] - boxes["action"]["y"]) < 2
            assert boxes["direction"]["x"] < boxes["action"]["x"]
            assert abs(boxes["reference"]["x"] - boxes["direction"]["x"]) < 2
            assert (
                boxes["reference"]["y"]
                >= boxes["direction"]["y"] + boxes["direction"]["height"] - 2
            )
            assert boxes["header"]["height"] < 600
        else:
            assert boxes["direction"]["y"] < boxes["action"]["y"] < boxes["reference"]["y"]
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        for selector in [
            ".gold-direction-driver-detail",
            ".gold-mini-card .eyebrow",
            ".gold-mini-card strong",
            ".gold-dip-check-label",
            ".gold-dip-check-value",
        ]:
            assert page.locator(selector).evaluate_all(
                "els => els.every(el => el.scrollWidth <= el.clientWidth + 1)"
            )
        assert page.locator(".gold-chart-grid-empty").bounding_box()["height"] < 150
        expect(page.locator(".gold-data-details")).not_to_have_attribute("open", "")
        page.locator(".gold-data-details > summary").click()
        expect(page.locator(".governance-ledger__grid")).to_be_visible()
        if width == 390:
            assert (
                page.locator(".governance-ledger__grid").evaluate(
                    "el => getComputedStyle(el).gridTemplateColumns.split(' ').length"
                )
                == 2
            )
        capture_workbench(page, f"gold-compact-{width}")
        page.evaluate("window.dispatchEvent(new Event('online'))")
        expect(page.locator(".gold-dip-check")).to_have_count(5)
        expect(page.locator(".gold-recommend-amount")).to_contain_text("500 USD")
        expect(page.locator("#gold-policy-form")).to_be_attached()
        navigate_with_sidebar(page, "监控总览")
        expect(page.locator(".gold-cockpit-header")).to_have_count(0)
        assert errors == []
        browser.close()


def test_gold_compact_layout_keeps_long_missing_inputs_readable(base_url):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844}, reduced_motion="reduce")
        _route_gold(page, NO_DATA_PAYLOAD)
        page.goto(f"{base_url}/gold-allocation-page", wait_until="domcontentloaded")
        expect(page.locator(".gold-direction-card")).to_contain_text("数据积累中")
        expect(page.locator(".gold-direction-card")).to_contain_text("MA50/最新价")
        expect(page.locator(".gold-spot-dca")).to_contain_text("表单保存后")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        capture_workbench(page, "gold-compact-mobile-missing")
        browser.close()
