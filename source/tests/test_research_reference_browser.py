"""Fibonacci structure editing remains available without a personal-plan bridge."""

import pytest
from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research
from test_workbench_browser_contract import BASE_URL


@pytest.mark.parametrize("width,height", [(2560, 1440), (1280, 800)])
def test_fibonacci_editing_preserves_price_levels_without_plan_actions(width, height):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        install_research(page, {"with_fib": True})
        page.goto(f"{BASE_URL}/research-page", wait_until="domcontentloaded")
        canvas = page.locator("#research-candle-chart")
        expect(canvas).to_have_attribute("data-fib-levels", "12")
        page.get_by_role("button", name="查看 / 调整锚点", exact=True).click()
        expect(page.locator(".research-fib-prices")).to_contain_text("回撤 0.618")
        expect(page.locator(".research-fib-plan, [data-fib-plan], #research-plans")).to_have_count(
            0
        )
        page.locator("#research-fib-2").click()
        page.get_by_role("option", name="不使用第三点", exact=True).click()
        with page.expect_response(lambda r: "/chart?" in r.url and "fib_a=" in r.url):
            page.get_by_role("button", name="应用锚点", exact=True).click()
        expect(page.locator("#research-fibonacci")).to_contain_text("手选已确认锚点")
        expect(page.locator('[data-fib-kind="extension"]')).to_have_count(0)
        page.get_by_role("button", name="恢复自动锚点", exact=True).click()
        expect(canvas).to_have_attribute("data-fib-levels", "12")
        expect(page.locator('[data-fib-kind="extension"]')).to_have_count(5)
        assert not errors
        browser.close()
