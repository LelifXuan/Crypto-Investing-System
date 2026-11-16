"""Legacy shadow withdrawal must not turn valid period opportunities into outages.

Browser plugin unavailable; repository Playwright and caller-owned backend.
"""

from dataclasses import asdict
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api
from test_strategy_pcr_provenance import legacy_payload
from test_workbench_browser_contract import capture_workbench

from app.services.strategy_unified.cached_pcr_projection import project_cached_pcr_shadow
from app.services.strategy_unified.opportunity_scanner import _extract_scan_item


@pytest.mark.parametrize("width,height", [(2560, 1440), (1280, 800)])
def test_projected_shadow_keeps_matrix_detail_identity_levels_and_focus(base_url, width, height):
    payloads = {
        f"{asset}-usdt-perp": legacy_payload(asset)
        for asset in ("btc", "eth", "hype", "bnb", "okb")
    }
    views = {iid: project_cached_pcr_shadow(payload) for iid, payload in payloads.items()}
    matrix = [
        asdict(_extract_scan_item(payload, iid, iid.split("-")[0].upper(), tf))
        for iid, payload in payloads.items()
        for tf in ("1w", "1d", "4h")
    ]
    scan = {
        "matrix": matrix,
        "ranked": [],
        "timeframes": ["1w", "1d", "4h"],
        "cache_meta": {"source": "cache"},
    }
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(
            viewport={"width": width, "height": height}, reduced_motion="reduce"
        )
        errors, requests = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

        def respond(route):
            url = route.request.url
            requests.append(url)
            assert "/refresh" not in url
            if "/strategy/scan" in url:
                route.fulfill(json=scan)
            elif "/strategy/unified" in url:
                iid = parse_qs(urlparse(url).query)["instrument_id"][0]
                route.fulfill(json=views[iid])
            else:
                fixture_api(route)

        page.route("**/api/v1/**", respond)
        response = page.goto(base_url + "/strategy-page", wait_until="domcontentloaded")
        assert response.status == 200 and "机会扫描" in page.title()
        expect(page.locator(".scan-cell-btn")).to_have_count(15)
        for tf, execution in (("1w", "1d"), ("1d", "4h"), ("4h", "1h")):
            cell = page.locator(
                f'.scan-cell-btn[data-instrument="btc-usdt-perp"][data-timeframe="{tf}"]'
            )
            cell.click()
            opportunity = page.locator(".strategy-period-opportunity")
            expect(opportunity).to_have_attribute("data-trade-timeframe", tf)
            expect(opportunity).to_have_attribute("data-execution-timeframe", execution)
            source = payloads["btc-usdt-perp"]["opportunity_decisions"][tf]
            expect(opportunity.locator(".strategy-period-gate")).to_have_attribute(
                "data-trade-eligible", str(source["status"] == "READY").lower()
            )
            if source["status"] == "READY":
                expect(opportunity.locator('[data-plan-metric="stop"] dd')).to_have_text(
                    f"{float(source['invalidation_price']):.2f}"
                )
            expect(page.locator("#strategy-detail-body")).not_to_contain_text("input_unverified")
            if tf == "4h":
                for detail in opportunity.locator("details").all():
                    if not detail.get_attribute("open"):
                        detail.locator("summary").click()
                capture_workbench(page, f"strategy-pcr-shadow-projection-{width}")
            page.locator("#strategy-detail-close").click()
            expect(page.locator("#strategy-detail-panel")).to_have_count(0)
            expect(cell).to_be_focused()
        assert not errors and requests
        browser.close()
