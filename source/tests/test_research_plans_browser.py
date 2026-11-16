"""Personal planning is removed from the workbench; historical APIs remain separate."""

import os
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research
from test_workbench_browser_contract import BASE_URL


@pytest.mark.parametrize("width,height", [(2560, 1440), (1280, 800)])
def test_workbench_has_no_personal_plan_panel_import_requests_or_shortcuts(width, height):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        requests, errors = [], []
        page.on("request", lambda r: requests.append(urlsplit(r.url).path))
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        install_research(page, {"with_fib": True})
        response = page.goto(f"{BASE_URL}/research-page#plans", wait_until="domcontentloaded")
        assert response.status == 200
        expect(page.locator("#research-candle-chart")).to_have_attribute("data-fib-levels", "12")
        assert urlsplit(page.url).fragment == ""
        expect(
            page.locator("#research-plans, [data-plan-new], [data-research-jump='plans']")
        ).to_have_count(0)
        expect(page.get_by_role("button", name="个人计划与回看", exact=True)).to_have_count(0)
        expect(page.get_by_role("button", name="条件策略", exact=True)).to_have_count(0)
        page.get_by_role("button", name="查看 / 调整锚点", exact=True).click()
        expect(page.locator("#research-fib-0")).to_be_visible()
        expect(page.locator("[data-fib-plan], #research-fib-level")).to_have_count(0)
        page.keyboard.press("Control+k")
        command = page.get_by_role("dialog", name="工作台命令")
        expect(command).to_be_visible()
        expect(command).not_to_contain_text("个人计划")
        expect(command.get_by_role("option")).to_have_count(1)
        expect(command.get_by_role("option")).to_contain_text("查看研究证据覆盖")
        expect(command).not_to_contain_text("刷新")
        page.keyboard.press("Escape")
        assert not any(path.startswith("/api/v1/research/plans") for path in requests)
        assert "/static/pages/research/plans.js" not in requests
        assert not errors
        assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
        output = Path(os.getenv("RESEARCH_SCREENSHOT_DIR", "tests/screenshots"))
        output.mkdir(parents=True, exist_ok=True)
        page.evaluate("window.scrollTo({top:0,left:0,behavior:'instant'})")
        page.evaluate("() => new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
        page.screenshot(
            path=str(output / f"personal-plan-removed-{width}x{height}.png"), full_page=True
        )
        browser.close()
