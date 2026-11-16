"""Keep cold-summary feedback alive after the partial dashboard has arrived."""

import pytest
from playwright.sync_api import expect, sync_playwright
from retained_monitoring_component import install_retained_monitoring
from test_command_palette_browser_contract import fixture_api
from test_workbench_browser_contract import _monitoring_payload, capture_workbench


@pytest.mark.parametrize(
    "outcome", ["success", "failure", "reduced-motion", "exit", "untracked", "mobile"]
)
def test_partial_monitoring_summary_feedback(base_url, outcome):
    state = {"task": "running", "ready": False, "reads": 0, "polls": 0}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(
            viewport={"width": 390, "height": 844}
            if outcome == "mobile"
            else {"width": 2560, "height": 1440},
            reduced_motion="reduce" if outcome == "reduced-motion" else "no-preference",
        )
        install_retained_monitoring(page)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def route_api(route):
            url = route.request.url
            if "/monitoring/dashboard" in url:
                state["reads"] += 1
                data = _monitoring_payload(score=59)
                if not state["ready"]:
                    data.update(
                        status="missing",
                        terminal_summary=None,
                        refresh_enqueued=outcome != "untracked",
                        refresh_task_key="summary-job" if outcome != "untracked" else None,
                    )
                route.fulfill(json=data)
            elif "/precompute/tasks/" in url:
                state["polls"] += 1
                route.fulfill(json={"status": state["task"], "last_error": "fixture task failure"})
            elif "/precompute/hint" in url:
                route.fulfill(json={"accepted": 1, "queued_keys": ["summary-job"]})
            elif "/monitoring/macro-overview" in url:
                route.fulfill(json=_monitoring_payload(score=59)["macro_overview"])
            else:
                fixture_api(route)

        page.route("**/api/v1/**", route_api)
        page.goto(f"{base_url}/monitoring-page", wait_until="domcontentloaded")
        expect(page.locator(".macro-score-block > strong")).to_have_text("59")
        card = page.locator(".terminal-summary-pending")
        if outcome == "untracked":
            expect(card).to_have_count(0)
            expect(page.locator(".terminal-summary-empty")).to_contain_text(
                "宏观、技术与结构数据待更新"
            )
            assert state["polls"] == 0
        else:
            expect(card).to_be_visible()
            expect(card).to_have_attribute("aria-busy", "true")
            assert card.get_by_role("progressbar").get_attribute("aria-valuenow") is None
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            # An acknowledged background job has its own progress state;
            # the HTTP cold-read shell and its placeholders have settled.
            expect(page.locator(".monitoring-cold-spinner")).to_have_count(0)
            expect(page.locator(".monitoring-cold-placeholder")).to_have_count(0)
            spinner = card.locator(".monitoring-summary-spinner")
            sweep = card.locator(".monitoring-summary-progress-track > span")
            reduced = outcome == "reduced-motion"
            assert sweep.evaluate("el => getComputedStyle(el).animationName") == (
                "none" if reduced else "monitoringSummarySweep"
            )
            assert spinner.evaluate("el => getComputedStyle(el).animationName") == (
                "none" if reduced else "monitoringColdSpin"
            )
            if not reduced:
                before = sweep.evaluate("el => getComputedStyle(el).transform")
                page.wait_for_function(
                    "before => getComputedStyle(document.querySelector("
                    "'.monitoring-summary-progress-track > span')).transform !== before",
                    arg=before,
                )
            guide = page.locator(".page-guide-fab")
            if not guide.is_visible():
                page.get_by_role("button", name="打开导航", exact=True).click()
            guide.click()
            capture_workbench(page, f"monitoring-summary-{outcome}-pending")
            page.keyboard.press("Escape")
            if page.locator("#page-guide-panel-monitoring-overview").is_visible():
                page.keyboard.press("Escape")
            if outcome == "exit":
                if page.locator("#reference-tools-body").is_hidden():
                    page.locator('[data-shell-action="toggle-tools"]').click()
                page.locator('.app-sidebar [data-page-link="knowledge-base"]').click()
                expect(page.locator(".knowledge-workspace")).to_be_visible()
                counts = (state["reads"], state["polls"])
                page.wait_for_timeout(1300)
                assert (state["reads"], state["polls"]) == counts
                expect(card).to_have_count(0)
            else:
                state["task"] = "error" if outcome == "failure" else "completed"
                state["ready"] = outcome != "failure"
                expect(card).to_have_count(0, timeout=6000)
                expect(page.locator(".monitoring-cold-spinner")).to_have_count(0)
                expect(page.locator(".macro-score-block > strong")).to_have_text("59")
                if outcome == "failure":
                    expect(page.locator(".monitoring-progress-banner")).to_contain_text(
                        "后台更新未完成"
                    )
                    expect(page.locator(".terminal-summary-empty")).to_contain_text(
                        "宏观、技术与结构数据待更新"
                    )
                else:
                    expect(page.locator(".terminal-summary-headline")).to_contain_text(
                        "宏观与技术输入"
                    )
                capture_workbench(page, f"monitoring-summary-{outcome}-settled")
        assert errors == []
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        browser.close()
