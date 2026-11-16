from datetime import datetime, timezone

import pytest
from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research
from test_workbench_browser_contract import BASE_URL


def test_reported_plan_survives_unavailable_live_supply_and_is_asset_scoped():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_research(page, {})
        schedule = {
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "nodes": [
                {"scheduled_date": "2099-11-06", "quantity": "9920000"},
                {"scheduled_date": "2100-11-06", "quantity": "7380000"},
            ],
        }
        failure = [False]
        page.route(
            "**/api/v1/research/evidence/HYPE*",
            lambda route: (
                route.abort("failed")
                if failure[0]
                else route.fulfill(
                    json={
                        "asset": "HYPE",
                        "status": "source_unavailable",
                        "records": [],
                        "supply_schedule": schedule,
                    }
                )
            ),
        )
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{BASE_URL}/research-page")
        page.locator('[data-research-asset="HYPE"]').click()
        expect(page.locator(".research-evidence-section")).to_contain_text("下一计划解锁")
        expect(page.locator(".research-evidence-section")).to_contain_text("2099-11-06")
        page.get_by_role("button", name="展开覆盖明细", exact=True).click()
        expect(page.locator('[data-coverage="vesting"]')).to_contain_text("已有发布 / 事实")
        expect(page.get_by_role("region", name="HYPE 计划解锁节点")).to_contain_text(
            "7,380,000 HYPE"
        )
        expect(page.get_by_role("region", name="HYPE 计划解锁节点")).to_contain_text(
            "Tokenomist 计划表"
        )
        failure[0] = True
        page.locator('[data-timeframe="1d"]').click()
        expect(page.locator(".research-evidence-section")).to_contain_text("计划解锁")
        expect(page.locator('[data-coverage="vesting"]')).to_contain_text("已有发布 / 事实")
        expect(page.locator(".research-evidence-section")).to_contain_text("2099-11-06")
        page.locator('[data-research-asset="ETH"]').click()
        expect(page.locator(".research-evidence-section")).not_to_contain_text("下一计划解锁")
        assert not errors
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        browser.close()


@pytest.mark.parametrize("height", [1440, 1600])
def test_real_builtin_calendar_renders_all_nodes_without_live_sources(height):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": height})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        response = page.goto(f"{BASE_URL}/research-page", wait_until="domcontentloaded")
        assert response.status == 200
        page.locator('[data-research-asset="HYPE"]').click()
        # A fast switch can cancel an obsolete request after its headers arrive.
        # Read the real REST payload independently, then compare the selected
        # view with every node; do not depend on that cancelled response's body.
        evidence = page.request.get(f"{BASE_URL}/api/v1/research/evidence/HYPE")
        assert evidence.status == 200
        payload = evidence.json()
        nodes = payload["supply_schedule"]["nodes"]
        assert len(nodes) == 13
        assert [node["quantity"] for node in nodes] == ["9920000"] * 12 + ["7380000"]
        expect(page.locator(".research-evidence-section")).to_contain_text("2026-11-06")
        expect(page.locator(".research-evidence-section")).to_contain_text("13 个节点")
        page.get_by_role("button", name="展开覆盖明细", exact=True).click()
        region = page.get_by_role("region", name="HYPE 计划解锁节点")
        expect(region.locator("dt")).to_have_count(13)
        assert region.locator("dt").all_text_contents() == [
            node["scheduled_date"] for node in nodes
        ]
        assert region.locator("dd").all_text_contents() == [
            f"{int(node['quantity']):,} HYPE" for node in nodes
        ]
        expect(region).to_contain_text("2027-11-06")
        expect(region).to_contain_text("7,380,000 HYPE")
        expect(region.get_by_role("link", name="Tokenomist 计划表")).to_have_attribute(
            "href", "https://tokenomist.ai/hyperliquid/supply-analytics"
        )
        assert page.locator("#research-coverage").bounding_box()["height"] < 850
        assert region.bounding_box()["height"] < 320
        assert page.locator("#research-candle-chart").bounding_box()["height"] >= 640
        expect(page.locator('[data-coverage="vesting"]')).not_to_contain_text("套餐")
        page.locator('[data-research-asset="ETH"]').click()
        expect(page.get_by_role("region", name="HYPE 计划解锁节点")).to_have_count(0)
        assert not errors
        assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
        browser.close()
