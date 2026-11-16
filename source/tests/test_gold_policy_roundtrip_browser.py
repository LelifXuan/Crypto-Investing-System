"""Gold policy form must preserve exact monetary input and all saved settings."""

import copy
import os
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from test_gold_direction_card import LONG_PAYLOAD, _route_gold


def test_gold_policy_form_saves_original_exact_values(base_url, tmp_path):
    policy = {
        "policy_id": "p1",
        "version": 7,
        "base_currency": "USD",
        "portfolio_total": "9007199254740993.12345678",
        "gold_current_value": "1000.123456789012345678",
        "available_cash": "2000.123456789012345678",
        "target_min": "0.05",
        "target_max": "0.15",
        "base_dca_amount": "500.123456789012345678",
        "fixed_dip_add_amount": "1000.123456789012345678",
        "cooldown_days": 37,
        "quote_max_age_seconds": 1234,
        "confirmations_required": 4,
        "drawdown_threshold": "0.12",
        "pause_base_when_overweight": True,
    }
    payload = copy.deepcopy(LONG_PAYLOAD)
    payload["policy"] = policy
    payload["base_dca"].update(status="BLOCKED_STALE_QUOTE", amount="0")
    payload["dip_add"].update(status="BLOCKED_STALE_QUOTE", amount="0")
    posted = []

    def save_policy(route):
        posted.append(route.request.post_data_json)
        route.fulfill(status=200, json={"version": 8})

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/api/v1/**", lambda route: route.fulfill(status=200, json={}))
            _route_gold(page, payload)
            page.route("**/api/v1/gold/policy", save_policy)
            response = page.goto(f"{base_url}/gold-allocation-page", wait_until="domcontentloaded")
            assert response and response.status == 200
            page.locator('[data-gold-disclosure="policy"] > summary').click()
            form = page.locator("#gold-policy-form")
            expect(page.locator(".gold-recommend-amount")).to_have_text("—")
            for field in (
                "portfolio_total",
                "gold_current_value",
                "available_cash",
                "target_min",
                "target_max",
                "base_dca_amount",
                "fixed_dip_add_amount",
                "cooldown_days",
                "quote_max_age_seconds",
                "confirmations_required",
                "drawdown_threshold",
            ):
                expect(form.locator(f'[name="{field}"]')).to_have_value(str(policy[field]))
            expect(form.locator('[name="pause_base_when_overweight"]')).to_be_checked()
            screenshots = Path(os.environ.get("WORKBENCH_SCREENSHOT_DIR", tmp_path))
            screenshots.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(screenshots / "gold-policy-values.png"), full_page=True)
            with page.expect_response("**/api/v1/gold/policy") as saved_response:
                form.locator('button[type="submit"]').click()
            assert saved_response.value.status == 200
            assert len(posted) == 1
            for field in (
                "portfolio_total",
                "gold_current_value",
                "available_cash",
                "target_min",
                "target_max",
                "base_dca_amount",
                "fixed_dip_add_amount",
                "drawdown_threshold",
            ):
                assert posted[0][field] == policy[field]
                assert isinstance(posted[0][field], str)
            for field in (
                "cooldown_days",
                "quote_max_age_seconds",
                "confirmations_required",
                "pause_base_when_overweight",
            ):
                assert posted[0][field] == policy[field]
            assert not errors
        finally:
            browser.close()


def test_workbench_shows_total_exact_amount_and_unconfirmed_cash(base_url):
    payload = copy.deepcopy(LONG_PAYLOAD)
    payload["total_recommended_amount"] = "9007199254740993.12345678"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            _route_gold(page, payload)
            response = page.goto(f"{base_url}/gold-allocation-page", wait_until="domcontentloaded")
            assert response and response.status == 200
            expect(page.locator(".gold-recommend-amount")).to_have_text(
                "9,007,199,254,740,993.12345678 USD"
            )
            payload["total_recommended_amount"] = None
            payload["base_dca"].update(status="CASH_CHECK_REQUIRED", amount="0")
            payload["dip_add"].update(status="CASH_CHECK_REQUIRED", amount="0")
            page.reload(wait_until="domcontentloaded")
            expect(page.locator(".gold-recommend-amount")).to_have_text("—")
            expect(page.locator(".gold-spot-dca")).to_contain_text("待核实余额")
            assert "现金不足" not in page.locator(".gold-spot-dca").inner_text()
        finally:
            browser.close()


def test_macro_unknown_and_shock_are_not_mislabeled_as_neutral(base_url):
    payload = copy.deepcopy(LONG_PAYLOAD)
    payload["market_scenarios"] = {"active_scenarios": [], "liquidity_state": "unknown"}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            _route_gold(page, payload)
            response = page.goto(f"{base_url}/gold-allocation-page", wait_until="domcontentloaded")
            assert response and response.status == 200
            hero = page.locator(".gold-hero")
            expect(hero).to_contain_text("宏观数据待核实")
            assert "宏观中性" not in hero.inner_text()
            payload["market_scenarios"] = {
                "active_scenarios": ["LIQUIDITY_SHOCK"],
                "liquidity_state": "shock",
            }
            page.reload(wait_until="domcontentloaded")
            expect(hero).to_contain_text("流动性冲击")
            assert "策略未配置" not in hero.inner_text()
        finally:
            browser.close()


def test_cooldown_is_explained_separately_from_base_purchase(base_url):
    payload = copy.deepcopy(LONG_PAYLOAD)
    payload["total_recommended_amount"] = "500"
    payload["dip_add"].update(status="COOLDOWN", amount="0", cooldown_until="2027-04-17")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            _route_gold(page, payload)
            page.goto(f"{base_url}/gold-allocation-page", wait_until="domcontentloaded")
            card = page.locator(".gold-spot-dca")
            expect(card.locator(".gold-recommend-amount")).to_have_text("500 USD")
            expect(card.locator(".gold-gate-row").first).to_contain_text("加仓状态")
            expect(card.locator(".gold-gate-row").first).to_contain_text("冷却中")
            expect(card).to_contain_text("2027-04-17 00:00 UTC")
            expect(card.locator(".gold-formula-item").last).to_contain_text("0 USD")
        finally:
            browser.close()
