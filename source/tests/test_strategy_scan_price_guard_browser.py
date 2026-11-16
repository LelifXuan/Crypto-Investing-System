"""A missing execution price must not become a ranked trading opportunity."""

from copy import deepcopy
from datetime import UTC, datetime

from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api
from test_strategy_scan_refresh import partial_scan
from test_workbench_browser_contract import BASE_URL


def test_missing_entry_price_is_withheld_until_a_complete_plan_is_available():
    payload = partial_scan()
    payload.update(
        scanned_at=datetime.now(UTC).isoformat(), timeframes=["1w", "1d", "4h"], ranked=[]
    )
    payload["cache_meta"].update(source="fresh", refresh_job=None)
    row = deepcopy(payload["matrix"][0])
    row.update(
        cache_state="fresh",
        qualified=True,
        direction="SHORT",
        direction_label="做空",
        entry_zone=[None, 80000],
        stop_loss=85000,
        take_profit_1=70000,
        horizon_target=60000,
        confidence=90,
        score=90,
        risk_reward=2,
        leverage_hint="2x",
        qualification_reasons=[],
    )
    payload["matrix"] = [row]

    def route_api(route):
        if "/strategy/scan" in route.request.url:
            route.fulfill(json=payload)
        else:
            fixture_api(route)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/api/v1/**", route_api)
            page.goto(f"{BASE_URL}/strategy-page")
            expect(page.locator("#strategy-scan-matrix")).to_contain_text("计划待核验")
            page.get_by_role("button", name="机会列表").click()
            expect(page.locator(".scan-ranked-card")).to_have_count(0)
            expect(page.locator("#strategy-scan-ranked")).to_contain_text("机会判断需要更多数据")

            row["entry_zone"] = [79000, 80000]
            page.reload()
            page.get_by_role("button", name="机会列表").click()
            expect(page.locator(".scan-ranked-card")).to_have_count(1)
            expect(page.locator(".scan-ranked-card")).to_contain_text("79,000")
            expect(page.locator("#strategy-scan-ranked")).to_contain_text("14 个单元数据准备中")
            assert not errors
        finally:
            browser.close()
