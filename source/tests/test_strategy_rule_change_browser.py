"""Old-rule plans remain readable as history until the new publication arrives."""

from copy import deepcopy
from dataclasses import asdict
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api
from test_strategy_fifteen_drawers_browser import EXECUTION, INSTRUMENTS, _payload
from test_workbench_browser_contract import capture_workbench

from app.services.strategy_unified.opportunity_scanner import _extract_scan_item
from app.services.strategy_unified.rule_projection import project_previous_rule


def test_old_rule_prices_are_historical_until_new_snapshot_is_published(base_url):
    payloads = {f"{code}-usdt-perp": _payload(code) for code in INSTRUMENTS}
    original = payloads["btc-usdt-perp"]
    historical = project_previous_rule(original)
    historical["refresh_job"] = {"job_id": "rule-change", "status": "running", "poll_after_ms": 250}
    current = deepcopy(original)
    current["snapshot_key"] = "browser:new-rule-publication"
    matrix = [
        asdict(_extract_scan_item(payload, iid, iid.split("-")[0].upper(), tf))
        for iid, payload in payloads.items()
        for tf in EXECUTION
    ]
    scan = {
        "matrix": matrix,
        "ranked": [],
        "timeframes": list(EXECUTION),
        "cache_meta": {"source": "cache"},
    }
    done = False
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on(
            "console",
            lambda message: errors.append(message.text) if message.type == "error" else None,
        )

        def route_api(route):
            url = route.request.url
            if "/strategy/scan" in url:
                route.fulfill(json=scan)
            elif "/refresh-jobs/rule-change" in url:
                route.fulfill(
                    json={
                        "job_id": "rule-change",
                        "status": "success" if done else "running",
                        "poll_after_ms": 250,
                    }
                )
            elif "/strategy/unified" in url:
                iid = parse_qs(urlparse(url).query)["instrument_id"][0]
                route.fulfill(
                    json=(current if done else historical)
                    if iid == "btc-usdt-perp"
                    else payloads[iid]
                )
            else:
                fixture_api(route)

        page.route("**/api/v1/**", route_api)
        response = page.goto(f"{base_url}/strategy-page", wait_until="domcontentloaded")
        assert response.status == 200 and "机会扫描" in page.title()
        cell = page.locator('.scan-cell-btn[data-instrument="btc-usdt-perp"][data-timeframe="4h"]')
        expect(cell).to_be_enabled()
        cell.click()
        opportunity = page.locator(".strategy-period-opportunity")
        expect(opportunity.locator(".strategy-period-gate")).to_have_attribute(
            "data-trade-eligible", "false"
        )
        expect(opportunity).to_contain_text("上次交易计划")
        expect(opportunity).to_contain_text("旧规则快照，仅供回看")
        old_stop = original["opportunity_decisions"]["4h"]["invalidation_price"]
        expect(opportunity.locator('[data-plan-metric="stop"] dd')).to_have_text(
            f"{float(old_stop):.2f}"
        )
        opportunity.locator("summary").click()
        expect(opportunity.locator('[data-plan-metric="leverage"] dd')).to_have_text("暂不使用")
        capture_workbench(page, "strategy-old-rule-history")

        done = True
        expect(opportunity.locator(".strategy-period-gate")).to_have_attribute(
            "data-trade-eligible", "true", timeout=10000
        )
        expect(opportunity).not_to_contain_text("旧快照")
        capture_workbench(page, "strategy-current-rule-publication")
        assert not errors
        browser.close()
