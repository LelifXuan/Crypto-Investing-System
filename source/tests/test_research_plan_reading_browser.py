"""Reading replay remains independent after removing personal planning."""

from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research
from test_research_readings_browser import install_capture, open_saved_reading
from test_workbench_browser_contract import BASE_URL


def test_same_immutable_reading_reread_does_not_discard_inflight_replay():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.add_init_script("""
          const d=Object.getOwnPropertyDescriptor(Worker.prototype,'onmessage');
          Object.defineProperty(Worker.prototype,'onmessage',{get:d.get,
            set(handler){d.set.call(this,(event)=>setTimeout(()=>handler(event),800));}});""")
        state = {"history_count": 1000}
        install_research(page, state)
        install_capture(page, state)
        page.goto(f"{BASE_URL}/research-page", wait_until="domcontentloaded")
        page.wait_for_function(
            "document.querySelector('#research-candle-chart')?.dataset.snapshotId"
        )
        page.get_by_role("button", name="判断留档", exact=True).click()
        page.get_by_role("button", name="保存当前判断", exact=True).click()
        open_saved_reading(page)
        expect(page.locator(".research-reading-capture")).to_be_visible()
        expect(page.locator("[data-reading-plan]")).to_have_count(0)
        expect(page.locator("#research-plans")).to_have_count(0)
        page.get_by_role("button", name="按留档规则离线重算", exact=True).click()
        page.locator('[data-reading-open][aria-pressed="true"]').click()
        expect(page.locator("[data-reading-verification]")).to_contain_text("重算一致")
        browser.close()
