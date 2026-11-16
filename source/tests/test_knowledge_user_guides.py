"""Actual per-page guide FAB contracts, replacing the obsolete knowledge cards."""

import pytest
from playwright.sync_api import expect, sync_playwright
from test_analysis_workbench import capture_errors
from test_strategy_operator_commands import install_strategy_fixture
from test_workbench_browser_contract import BASE_URL, capture_workbench

PAGES = [
    ("monitoring-overview", "/monitoring-page"),
    ("btc-derivatives", "/btc-derivatives-page"),
    ("ai-strategy", "/strategy-page"),
]


def reveal_navigation(page):
    opener = page.get_by_role("button", name="打开导航", exact=True)
    if opener.is_visible():
        opener.click()


def navigate_with_sidebar(page, label):
    reveal_navigation(page)
    link = page.get_by_role("link", name=label, exact=True)
    if label in {"知识百科", "黄金配置", "A股 ETF"} and not link.is_visible():
        page.locator('[data-shell-action="toggle-tools"]').click()
    link.click()


@pytest.mark.parametrize("page_id,route", PAGES)
@pytest.mark.parametrize("width,height", [(2560, 1440), (1100, 800), (390, 844)])
def test_guide_fab_content_preference_focus_and_unmount(page_id, route, width, height):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(
            viewport={"width": width, "height": height}, reduced_motion="reduce"
        )
        install_strategy_fixture(page)
        errors = capture_errors(page)
        page.goto(f"{BASE_URL}{route}")
        fab = page.locator(".page-guide-fab")
        expect(fab).to_have_count(1)
        reveal_navigation(page)
        panel_id = fab.get_attribute("aria-controls")
        panel = page.locator(f"#{panel_id}")
        expect(panel).to_be_hidden()
        assert page.get_by_role("region", name="页面使用指南", exact=True).count() == 0
        fab.click()
        expect(fab).to_have_attribute("aria-expanded", "true")
        expect(panel).to_be_visible()
        for name in ("purpose", "walkthrough", "lineage", "caveats"):
            expect(panel.locator(f".knowledge-guide-{name}").first).to_be_visible()
        capture_workbench(page, f"guide-{page_id}-{width}-open")
        fab.click()
        expect(panel).to_be_hidden()
        fab.press("Enter")
        expect(panel).to_be_visible()
        # Mobile Escape first closes the higher-priority navigation drawer.
        page.keyboard.press("Escape")
        if panel.is_visible():
            page.keyboard.press("Escape")
        expect(panel).to_be_hidden()
        if fab.is_visible():
            expect(fab).to_be_focused()
        reveal_navigation(page)
        fab.press("Space")
        expect(panel).to_be_visible()
        page.reload()
        expect(panel).to_be_visible()
        expect(fab).to_have_attribute("aria-expanded", "true")
        # The restored guide is readable without a navigation scrim over its content.
        capture_workbench(page, f"guide-{page_id}-{width}-ready-open")

        # Monitoring has no manual maintenance commands. Other pages retain
        # actual operations; their palette must not dismiss the guide beneath.
        page.keyboard.press("Control+k")
        palette = page.get_by_role("dialog", name="工作台命令")
        if page_id == "monitoring-overview":
            expect(palette).to_be_hidden()
        else:
            expect(palette).to_be_visible()
            palette.get_by_role("combobox").click()
            page.keyboard.press("Tab")
            assert palette.evaluate("el => el.contains(document.activeElement)")
            capture_workbench(page, f"guide-{page_id}-{width}-palette")
            page.keyboard.press("Escape")
            expect(palette).to_be_hidden()
        expect(panel).to_be_visible()
        assert page.evaluate("document.body.style.overflow") != "hidden"
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

        navigate_with_sidebar(page, "知识百科")
        expect(page.locator(".knowledge-hero")).to_be_visible()
        expect(panel).to_have_count(0)
        expect(fab).to_have_count(0)
        page.keyboard.press("Escape")
        assert page.evaluate("document.body.style.overflow") != "hidden"
        navigate_with_sidebar(
            page,
            {
                "monitoring-overview": "监控总览",
                "btc-derivatives": "BTC 衍生品",
                "ai-strategy": "机会扫描",
            }[page_id],
        )
        expect(fab).to_have_count(1)
        expect(panel).to_have_count(1)
        # Sidebar navigation is an explicit outside interaction and closes the
        # guide before leaving the page, so returning starts from its closed state.
        expect(panel).to_be_hidden()
        reveal_navigation(page)
        # Opening navigation is an outside pointer and may already dismiss the guide.
        if fab.get_attribute("aria-expanded") == "true":
            fab.click()
        expect(panel).to_be_hidden()
        page.reload()
        expect(fab).to_have_attribute("aria-expanded", "false")
        expect(panel).to_be_hidden()
        assert errors == []
        browser.close()


def test_mobile_drawer_initial_focus_does_not_overwrite_guide_focus():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844}, reduced_motion="reduce")
        install_strategy_fixture(page)
        page.goto(f"{BASE_URL}/btc-derivatives-page")
        fab = page.locator(".page-guide-fab")
        expect(fab).to_have_count(1)
        # Hold the opening frame so focus can move before initial drawer focus.
        # Flushing it must preserve that newer intent, not focus sidebar-close.
        page.evaluate("""() => {
          const original = window.requestAnimationFrame;
          window.__heldDrawerFrames = [];
          try {
            window.requestAnimationFrame = callback => {
              window.__heldDrawerFrames.push(callback); return 0;
            };
            document.querySelector('[data-shell-action="open-nav"]').click();
          } finally {
            window.requestAnimationFrame = original;
          }
        }""")
        # Let drawer visibility settle before moving focus, while its initial
        # autofocus callback remains held. No arbitrary timing delay is needed.
        expect(fab).to_be_visible()
        fab.focus()
        expect(fab).to_be_focused()
        page.evaluate("""() => {
          window.__heldDrawerFrames.forEach(callback => callback(performance.now()));
          delete window.__heldDrawerFrames;
        }""")
        expect(fab).to_be_focused()
        page.keyboard.press("Space")
        expect(page.locator("#page-guide-panel-btc-derivatives")).to_be_visible()
        expect(fab).to_have_attribute("aria-expanded", "true")
        browser.close()
