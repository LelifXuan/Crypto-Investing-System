"""Browser plugin not available: Playwright against an owned verification instance."""

from copy import deepcopy

import pytest
from playwright.sync_api import expect, sync_playwright
from retained_monitoring_component import install_retained_monitoring
from test_command_palette_browser_contract import fixture_api, navigate_with_sidebar
from test_workbench_browser_contract import _monitoring_payload, capture_workbench

from app.services.terminal_summary_engine import StructureSummaryAdapter


@pytest.mark.parametrize("viewport", [(2560, 1440), (1280, 800)])
def test_structure_dependency_completes_without_opening_structure_page(base_url, viewport):
    missing = _monitoring_payload()
    missing.update(refresh_enqueued=True, refresh_task_key="structure-recovery-job")
    missing["terminal_summary"]["module_scores"]["structure"] = (
        StructureSummaryAdapter().summarize(None).to_dict()
    )
    published = deepcopy(missing)
    published.update(refresh_enqueued=False, refresh_task_key=None)
    published["terminal_summary"]["module_scores"]["structure"].update(
        score=42.5,
        state="下降通道",
        impact="mild_bearish",
        reason="高低点依次下移",
        confidence=0.74,
    )
    state = {"reads": 0, "polls": 0}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": viewport[0], "height": viewport[1]})
        install_retained_monitoring(page)
        errors, held = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def route_api(route):
            url = route.request.url
            if "/monitoring/dashboard" in url:
                state["reads"] += 1
                route.fulfill(json=missing if state["reads"] == 1 else published)
            elif "/precompute/tasks/structure-recovery-job" in url:
                state["polls"] += 1
                held.append(route)
            else:
                fixture_api(route)

        page.route("**/api/v1/**", route_api)
        response = page.goto(f"{base_url}/monitoring-page", wait_until="domcontentloaded")
        assert response.status == 200
        vote = page.locator(".terminal-summary-vote").filter(
            has=page.locator(".terminal-summary-vote-head", has_text="结构")
        )
        expect(vote).to_contain_text("结构快照更新中")
        expect(vote.locator(".chip")).to_have_count(0)
        expect(vote.locator(".terminal-summary-vote-head")).not_to_contain_text("50")
        page.wait_for_function("true")
        assert held
        held.pop().fulfill(json={"status": "completed"})
        expect(vote).to_contain_text("下降通道")
        expect(vote).not_to_contain_text("结构快照更新中")
        assert state["reads"] == 2
        assert page.url.endswith("/monitoring-page")
        capture_workbench(page, f"monitoring-structure-recovery-{viewport[0]}")
        navigate_with_sidebar(page, "知识百科")
        assert not errors
        browser.close()
