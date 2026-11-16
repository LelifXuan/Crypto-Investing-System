"""Retired plan UI never returns during market switches or visibility resume."""

import re
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research
from test_workbench_browser_contract import BASE_URL


@pytest.mark.parametrize("legacy_hash", [False, True])
def test_context_changes_do_not_restart_removed_plan_reads(legacy_hash):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        requests, errors = [], []
        page.on("request", lambda r: requests.append(urlsplit(r.url).path))
        page.on("pageerror", lambda e: errors.append(str(e)))
        install_research(page, {})
        page.goto(f"{BASE_URL}/research-page", wait_until="domcontentloaded")
        for asset in ("ETH", "HYPE", "BTC"):
            page.locator(f'[data-research-asset="{asset}"]').click()
            expect(page.locator(".research-chart-head h2")).to_contain_text(asset)
        page.locator('[data-timeframe="1d"]').click()
        page.locator('[data-product="SWAP"]').click()
        expect(page.locator("#research-candle-chart")).to_have_attribute(
            "data-snapshot-id", re.compile("research-price:.*")
        )
        page.evaluate(
            "Object.defineProperty(document,'hidden',{configurable:true,value:true});"
            "document.dispatchEvent(new Event('visibilitychange'));"
            "Object.defineProperty(document,'hidden',{configurable:true,value:false});"
            "document.dispatchEvent(new Event('visibilitychange'))"
        )
        if legacy_hash:
            page.evaluate("location.hash='plans'")
            expect(page).not_to_have_url(re.compile(r"#plans$"))
        expect(page.locator("#research-plans")).to_have_count(0)
        expect(page.get_by_role("button", name="判断留档", exact=True)).to_have_count(0)
        assert "/static/pages/research/readings.js" not in requests
        assert not any(path.startswith("/api/v1/research/plans") for path in requests)
        assert not errors
        browser.close()
