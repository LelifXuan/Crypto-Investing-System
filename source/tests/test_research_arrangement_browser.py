"""Derived 1000-bar fixtures distinguish arrangement, pullback and seed diagnostics."""

import os
import re
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research
from test_workbench_browser_contract import BASE_URL


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_full_period_pullback_is_explained_without_seed_or_price_gate(reverse, width, height):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        fixture = {
            "history_count": 1000,
            "arrangement_pullback": True,
            "arrangement_reverse": reverse,
            "with_changes": True,
        }
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        install_research(page, fixture)
        response = page.goto(f"{BASE_URL}/research-page", wait_until="domcontentloaded")
        assert response.status == 200 and "Market Research Terminal" in page.title()
        reading = page.locator("[data-reading-version]")
        expect(reading).to_have_attribute("data-reading-version", "research-reading-v27")
        expect(reading).to_have_attribute("data-reading-regime", "aligned_pullback")
        expect(reading).to_contain_text("反弹 EMA30 上方" if reverse else "回落 EMA30 下方")
        expect(reading).not_to_contain_text("仍在预热")
        matrix = page.locator('[data-research-asset="BTC"]')
        expect(matrix).to_contain_text("空头排列" if reverse else "多头排列")
        expect(matrix).to_contain_text("排列成立")
        assert "预热" not in matrix.inner_text() and "纠缠" not in matrix.inner_text()
        blocked_side = "long" if reverse else "short"
        expect(page.locator('[data-research-horizon="4h"]')).to_have_attribute(
            "data-horizon-filter", "no_long" if blocked_side == "long" else "no_short"
        )
        expect(page.locator("#research-candle-chart")).to_have_attribute(
            "data-snapshot-id", re.compile(r"^research-price:")
        )
        sid = page.locator("#research-candle-chart").get_attribute("data-snapshot-id")
        frozen = fixture["price_snapshots"][sid]
        assert frozen["analysis"]["trend"] == "mixed"  # numeric v2 snapshot not rewritten
        assert frozen["analysis"]["ema"]["676"]["status"] == "warming"
        out = Path(os.getenv("RESEARCH_SCREENSHOT_DIR", "../reports/research-arrangement-browser"))
        out.mkdir(parents=True, exist_ok=True)
        page.evaluate("window.scrollTo({top:0,left:0,behavior:'instant'})")
        page.screenshot(path=str(out / f"default-{reverse}-{width}x{height}.png"), full_page=True)
        page.get_by_role("button", name="展开判断依据", exact=True).click()
        expect(page.locator('[data-reason="price_position"]')).to_contain_text("在 EMA30")
        expect(page.locator('[data-reason="seed_sensitivity"]')).to_have_count(0)
        expect(page.locator("#research-reasoning-body")).not_to_contain_text("初值敏感度")
        for name in ("vegas", "structureDetails", "provenance"):
            expect(page.locator(f'[data-research-disclosure="{name}"]')).to_have_count(0)
            expect(page.locator(f"#research-{name}-body")).to_have_count(0)
        assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
        assert not page.locator("vite-error-overlay,nextjs-portal").count()
        page.evaluate("window.scrollTo({top:0,left:0,behavior:'instant'})")
        page.screenshot(path=str(out / f"expanded-{reverse}-{width}x{height}.png"), full_page=True)
        page.locator('[data-timeframe="1d"]').click()
        expect(page.locator(".research-chart-head h2")).to_have_text("BTC · 日线")
        expect(reading).to_have_attribute("data-reading-regime", "aligned_pullback")
        page.locator('[data-research-asset="ETH"]').click()
        expect(page.locator(".research-chart-head h2")).to_have_text("ETH · 日线")
        expect(reading).to_have_attribute("data-reading-regime", "aligned_pullback")
        assert not errors, errors
        browser.close()


def test_real_period_shortfall_is_named_with_required_count():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_research(page, {"history_count": 675})
        page.goto(f"{BASE_URL}/research-page", wait_until="domcontentloaded")
        expect(page.locator("[data-reading-regime]")).to_have_attribute(
            "data-reading-regime", "immature"
        )
        expect(page.locator('[data-research-horizon="4h"]')).to_contain_text("VEGAS —")
        page.get_by_role("button", name="展开判断依据", exact=True).click()
        expect(page.locator('[data-reason="period_coverage"]')).to_contain_text("675")
        expect(page.locator('[data-reason="period_coverage"]')).to_contain_text("676")
        browser.close()
