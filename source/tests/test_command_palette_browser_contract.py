import pytest
from playwright.sync_api import expect, sync_playwright
from test_workbench_browser_contract import BASE_URL, _btc_payload, _json, _monitoring_payload


def fixture_api(route) -> None:
    url = route.request.url
    if "/dashboard/refresh" in url or "/macro/sync" in url or "/precompute/hint" in url:
        _json(route, {"status": "success"})
    elif "/monitoring/dashboard" in url:
        _json(route, _monitoring_payload())
    elif "/monitoring/macro-overview" in url:
        _json(route, _monitoring_payload()["macro_overview"])
    elif "/btc-derivatives/dashboard" in url:
        _json(route, _btc_payload())
    else:
        route.continue_()


def navigate_with_sidebar(page, label: str) -> None:
    opener = page.get_by_role("button", name="打开导航", exact=True)
    if opener.is_visible():
        opener.click()
    link = page.get_by_role("link", name=label, exact=True)
    if label in {"知识百科", "黄金配置", "A股 ETF"} and not link.is_visible():
        page.locator('[data-shell-action="toggle-tools"]').click()
    link.click()


@pytest.mark.parametrize("width", [2560, 1100, 390])
def test_palette_overlay_keyboard_and_route_scope(width: int) -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": 900}, reduced_motion="reduce")
        page.route("**/api/v1/**", fixture_api)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        from test_analysis_workbench import install_fixture

        install_fixture(page, {})
        page.goto(f"{BASE_URL}/indicators-page")
        target = page.locator('[data-instrument-id="btc-usdt-perp"]')
        target.wait_for()
        target.focus()
        page.keyboard.press("Control+k")
        dialog = page.get_by_role("dialog", name="工作台命令")
        expect(dialog).to_be_visible()
        search = dialog.get_by_role("combobox")
        expect(search).to_be_focused()
        expect(page.get_by_role("option")).to_have_count(3)
        search.fill("does-not-exist")
        expect(dialog.get_by_text("没有匹配的命令")).to_be_visible()
        search.press("Escape")
        expect(dialog).to_be_hidden()
        expect(page.locator("#monitoring-inspector")).to_have_count(0)
        assert page.evaluate("document.body.style.overflow") != "hidden"
        expect(target).to_be_focused()
        for _ in range(20):
            page.keyboard.press("Control+k")
            expect(dialog).to_be_visible()
            page.keyboard.press("Escape")
        page.keyboard.press("Control+k")
        search.press("Escape")
        navigate_with_sidebar(page, "BTC 衍生品")
        page.wait_for_url("**/btc-derivatives-page")
        page.locator(".btc-direction-overview").wait_for()
        page.keyboard.press("Control+k")
        expect(dialog).to_be_visible()
        expect(page.get_by_role("option")).to_have_count(2)
        search.fill("刷新")
        expect(page.get_by_role("option")).to_have_count(0)
        search.press("Escape")
        navigate_with_sidebar(page, "技术指标")
        page.wait_for_url("**/indicators-page")
        target.wait_for()
        page.keyboard.press("Control+k")
        expect(page.get_by_role("option")).to_have_count(3)
        search.fill("刷新")
        expect(page.get_by_role("option")).to_have_count(0)
        search.press("Escape")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert errors == []
        browser.close()


def test_pages_have_no_visible_palette_entry_point() -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.goto(f"{BASE_URL}/knowledge-page")
        page.locator(".knowledge-hero").wait_for()
        expect(page.locator(".workbench-command-trigger")).to_have_count(0)
        page.keyboard.press("Control+k")
        expect(page.get_by_role("dialog", name="工作台命令")).to_be_hidden()
        browser.close()


def test_palette_preserves_underlying_strategy_detail() -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1500, "height": 900})
        page.route("**/api/v1/**", fixture_api)
        from test_analysis_workbench import install_fixture

        install_fixture(page, {})
        page.goto(f"{BASE_URL}/indicators-page")
        page.locator(".signal-card").first.wait_for()
        page.evaluate("""async () => {
          const {openDetailPanel} = await import('/static/pages/strategy/renderDetailPanel.js');
          openDetailPanel('btc-usdt-perp', '4h', () => new Promise(() => {}), () => {});
        }""")
        page.locator("#strategy-detail-close").focus()
        assert (
            page.locator("#strategy-detail-panel").evaluate("el => getComputedStyle(el).position")
            == "fixed"
        )
        page.keyboard.press("Control+k")
        page.get_by_role("combobox").click()
        expect(page.locator("#strategy-detail-panel")).to_be_visible()
        page.keyboard.press("Escape")
        expect(page.locator("#strategy-detail-panel")).to_be_visible()
        expect(page.locator("#strategy-detail-close")).to_be_focused()
        page.keyboard.press("Escape")
        expect(page.locator("#strategy-detail-panel")).to_have_count(0)
        assert page.evaluate("document.body.style.overflow") != "hidden"
        browser.close()


def test_palette_over_navigation_drawer_and_ime() -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.route("**/api/v1/**", fixture_api)
        from test_analysis_workbench import install_fixture

        install_fixture(page, {})
        page.goto(f"{BASE_URL}/indicators-page")
        page.locator(".signal-card").first.wait_for()
        page.locator('[data-shell-action="open-nav"]').click()
        page.keyboard.press("Control+k")
        palette = page.get_by_role("dialog", name="工作台命令")
        search = palette.get_by_role("combobox")
        search.fill("刷新")
        search.dispatch_event("keydown", {"key": "Enter", "isComposing": True})
        expect(palette).to_be_visible()
        assert "/indicators-page" in page.url
        search.press("Shift+Tab")
        assert palette.evaluate("el => el.contains(document.activeElement)")
        search.press("Escape")
        assert page.locator("body").evaluate("el => el.classList.contains('is-nav-open')")
        assert page.evaluate("document.body.style.overflow") == "hidden"
        page.keyboard.press("Escape")
        assert not page.locator("body").evaluate("el => el.classList.contains('is-nav-open')")
        assert page.evaluate("document.body.style.overflow") != "hidden"
        browser.close()
