"""Browser plugin not available: repository Playwright with an owned backend."""

import asyncio
from copy import deepcopy

import pytest
from playwright.sync_api import expect, sync_playwright
from retained_monitoring_component import install_retained_monitoring
from test_command_palette_browser_contract import fixture_api, navigate_with_sidebar
from test_monitoring_structure_publication import IID, Repository, key, publication
from test_structure_workbench import structure_payload
from test_workbench_browser_contract import _monitoring_payload, capture_workbench

from app.services.monitoring_dashboard import MonitoringDashboardService
from app.services.terminal_summary_engine import StructureSummaryAdapter


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_overview_and_structure_show_same_primary_and_lifecycle(base_url, width, height):
    bundle = structure_payload()
    snapshot = publication()["snapshot"]
    # Preserve the fixture's valid geometry; use the same screened lifecycle in
    # both renderers and the real backend summary projection.
    primary = bundle["snapshot"]["classic_patterns"]["primary"]
    primary.update(snapshot["classic_patterns"]["primary"])
    bundle["snapshot"].update(
        instrument_id=IID, timeframe="1d", snapshot_version="wedge-new", overall=snapshot["overall"]
    )
    bundle["snapshot"]["classic_patterns"]["version"] = "classic-pattern-region-v2"
    repo = Repository({key(): bundle})
    projected = asyncio.run(
        MonitoringDashboardService(repo)._load_cached_structure_payload(IID, "1d")
    )
    module = StructureSummaryAdapter().summarize(projected).to_dict()
    monitoring = _monitoring_payload()
    monitoring["terminal_summary"]["module_scores"]["structure"] = module

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        install_retained_monitoring(page)
        page.add_init_script("localStorage.setItem('terminal.timeframe', '1d');")
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def route_api(route):
            if "/structure/tab/bundle" in route.request.url:
                route.fulfill(json=bundle)
            elif "/monitoring/dashboard" in route.request.url:
                route.fulfill(json=monitoring)
            else:
                fixture_api(route)

        page.route("**/api/v1/**", route_api)
        response = page.goto(f"{base_url}/monitoring-page", wait_until="domcontentloaded")
        assert response.status == 200
        vote = page.locator(".terminal-summary-vote").filter(
            has=page.locator(".terminal-summary-vote-head", has_text="结构")
        )
        expect(vote.locator("strong").first).to_have_text("上升楔形 · 形态形成中")
        expect(vote).to_contain_text("尚未跌破下轨")
        assert module["impact"] == "neutral"
        capture_workbench(page, f"structure-overview-{width}x{height}")
        navigate_with_sidebar(page, "形态结构")
        expect(page.locator(".structure-chart-svg")).to_be_visible()
        expect(page.locator("#structure-summary-panel")).to_contain_text("上升楔形")
        expect(page.locator("#structure-summary-panel")).to_contain_text("形态形成中")
        capture_workbench(page, f"structure-primary-{width}x{height}")
        navigate_with_sidebar(page, "监控总览")
        expect(vote.locator("strong").first).to_have_text("上升楔形 · 形态形成中")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not errors
        browser.close()


def test_legacy_unknown_is_readable_without_showing_backend_reason(base_url):
    payload = deepcopy(_monitoring_payload())
    payload["terminal_summary"]["module_scores"]["structure"].update(
        state="unknown", reason="internal_pipeline_unavailable"
    )
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_retained_monitoring(page)

        def route_api(route):
            if "/monitoring/dashboard" in route.request.url:
                route.fulfill(json=payload)
            else:
                fixture_api(route)

        page.route("**/api/v1/**", route_api)
        page.goto(f"{base_url}/monitoring-page", wait_until="domcontentloaded")
        vote = page.locator(".terminal-summary-vote").filter(
            has=page.locator(".terminal-summary-vote-head", has_text="结构")
        )
        expect(vote.locator("strong").first).to_have_text("结构方向待确认")
        expect(page.locator("body")).not_to_contain_text("internal_pipeline_unavailable")
        browser.close()
