import os
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright
from retained_research_components import install_retained_components
from test_research_browser import install_research, open_research_evidence
from test_workbench_browser_contract import BASE_URL


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_archived_body_verification_remains_after_redundant_footer_removal(width, height):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        install_retained_components(page)
        state = {"with_changes": True, "with_audit": True}
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        install_research(page, state)
        page.goto(f"{BASE_URL}/research-page")
        expect(page.locator('[data-research-disclosure="structureDetails"]')).to_have_count(0)
        page.locator('[data-timeframe="1d"]').click()
        expect(page.locator(".research-chart-head h2")).to_contain_text("日线")
        page.locator('[data-research-asset="ETH"]').click()
        open_research_evidence(page)
        page.get_by_role("button", name="核对采集原文", exact=True).click()
        expect(page.locator("#research-source-audit")).to_contain_text("归档清单已读取")
        page.get_by_role("button", name="查看归档正文", exact=True).click()
        expect(page.locator(".research-audit-preview")).to_contain_text("<script>")
        assert page.evaluate("window.untrustedSourceExecuted === undefined")
        page.get_by_role("button", name="离线重算核对", exact=True).click()
        expect(page.locator("[data-audit-result]")).to_contain_text("离线重算一致")
        count = len([r for r in state["requests"] if r.endswith("/source-attempts/public:ETH")])
        open_research_evidence(page)
        page.get_by_role("button", name="核对采集原文", exact=True).click()
        assert (
            len([r for r in state["requests"] if r.endswith("/source-attempts/public:ETH")])
            == count
        )
        expect(page.locator("#research-changesDetails-body")).to_have_count(0)
        assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
        out = Path(
            os.getenv(
                "RESEARCH_SCREENSHOT_DIR", "../reports/crypto-upgrade-20261019/changes-browser"
            )
        )
        out.mkdir(parents=True, exist_ok=True)
        page.locator("#research-context h2").click()
        page.evaluate("window.scrollTo({top:0,left:0,behavior:'instant'})")
        page.wait_for_timeout(200)
        page.screenshot(path=str(out / f"changes-audit-{width}x{height}.png"), full_page=True)
        assert not errors
        browser.close()


def test_change_read_failure_keeps_other_evidence_and_pending_audit_is_aborted():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_retained_components(page)
        state = {"with_changes": True, "with_audit": True}
        install_research(page, state)
        page.route("**/source-attempts/public*ETH", lambda route: None)
        page.goto(f"{BASE_URL}/research-page")
        page.locator('[data-research-asset="ETH"]').click()
        with page.expect_request("**/source-attempts/public*ETH"):
            open_research_evidence(page)
            page.get_by_role("button", name="核对采集原文", exact=True).click()
        expect(page.locator("#research-source-audit")).to_contain_text("正在读取")
        with page.expect_event("requestfailed", predicate=lambda r: "public%3AETH" in r.url):
            page.locator('[data-research-asset="HYPE"]').click()
        expect(page.locator("#research-source-audit")).to_be_hidden()
        open_research_evidence(page)
        page.get_by_role("button", name="核对采集原文", exact=True).click()
        expect(page.locator("#research-source-audit h2")).to_have_text("HYPE 本次采集核对")
        expect(page.locator("#research-source-audit")).to_contain_text("归档清单已读取")
        page.get_by_role("button", name="离线重算核对", exact=True).click()
        expect(page.locator("[data-audit-result]")).to_contain_text("离线重算一致")
        state["audit_verify_failure"] = True
        page.get_by_role("button", name="离线重算核对", exact=True).click()
        expect(page.locator("#research-source-audit")).to_contain_text("未完成离线核对")
        expect(page.locator("[data-audit-result]")).to_have_count(0)
        state["changes_failure"] = True
        page.locator('[data-product="SWAP"]').click()
        expect(page.locator(".research-change-summary")).to_have_count(0)
        expect(page.locator(".research-source-line")).to_contain_text("最新收盘")
        expect(page.locator(".research-source-line")).to_contain_text("SWAP")
        browser.close()
