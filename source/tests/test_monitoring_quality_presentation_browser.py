"""Internal quality labels cannot replace visible market analysis or cold states."""

import pytest
from playwright.sync_api import expect, sync_playwright
from retained_monitoring_component import install_retained_monitoring
from test_command_palette_browser_contract import fixture_api
from test_workbench_browser_contract import _monitoring_payload, capture_workbench


@pytest.mark.parametrize("width,height", [(2560, 1440), (1280, 800)])
@pytest.mark.parametrize("confidence", ["low", "high", "unavailable"])
def test_quality_metadata_stays_internal(base_url, width, height, confidence):
    payload = _monitoring_payload()
    macro = payload["macro_overview"]
    macro["confidence"] = confidence
    macro["data_completeness"] = {"percent": 91.89}
    macro["indicators"] = [
        *macro.get("indicators", []),
        {
            "indicator_key": "fomc_event_window",
            "value_text": "source_unavailable",
            "status": "source_unavailable",
            "score_block_reason": "fixture backend diagnostic",
        },
    ]
    if confidence == "unavailable":
        macro.update(status="unavailable", total_score=None, layers=[], indicators=[])

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        install_retained_monitoring(page)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

        def respond(route):
            url = route.request.url
            if "/monitoring/dashboard" in url:
                route.fulfill(json=payload)
            elif "/monitoring/macro-overview" in url:
                route.fulfill(json=macro)
            else:
                fixture_api(route)

        page.route("**/api/v1/**", respond)
        response = page.goto(f"{base_url}/monitoring-page", wait_until="domcontentloaded")
        assert response.status == 200
        expect(page.locator(".monitoring-metric-rail, .monitoring-topbar-item")).to_have_count(0)
        score = page.locator(".macro-score-block > strong")
        if confidence == "unavailable":
            expect(score).to_have_count(0)
        else:
            expect(score).to_have_text("62")
        for label in ("数据置信度", "宏观数据覆盖", "宏观待补", "缺数据原因", "未获取指标"):
            expect(page.locator("#page-root")).not_to_contain_text(label)
        expect(page.locator("#page-root")).not_to_contain_text("fixture backend diagnostic")
        expect(page.locator("#page-root")).not_to_contain_text("source_unavailable")
        expect(page.locator("#monitoring-governance")).to_have_count(0)
        expect(
            page.locator(".monitoring-confidence-chip, .terminal-summary-confidence")
        ).to_have_count(0)
        page.get_by_role("button", name="刷新监控", exact=True).click()
        if confidence == "unavailable":
            expect(score).to_have_count(0)
        else:
            expect(score).to_have_text("62")
        expect(
            page.locator(".monitoring-confidence-chip, .terminal-summary-confidence")
        ).to_have_count(0)
        assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
        assert not errors
        assert macro["confidence"] == confidence  # No fabricated high-confidence replacement.
        capture_workbench(page, f"monitoring-internal-quality-{confidence}-{width}x{height}")
        browser.close()


@pytest.mark.parametrize("width,height", [(2560, 1440), (1280, 800)])
def test_snapshot_footer_follows_content_and_updates_in_place(base_url, width, height):
    payload = _monitoring_payload()
    payload["snapshot_at"] = "2026-10-24T12:30:00Z"
    payload["source_updated_at"] = "2026-10-20T01:00:00Z"
    reads = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        install_retained_monitoring(page)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def respond(route):
            if "/monitoring/dashboard" in route.request.url:
                reads.append(route.request.url)
                route.fulfill(json=payload)
            elif "/monitoring/macro-overview" in route.request.url:
                route.fulfill(json=payload["macro_overview"])
            else:
                fixture_api(route)

        page.route("**/api/v1/**", respond)
        response = page.goto(f"{base_url}/monitoring-page", wait_until="domcontentloaded")
        assert response.status == 200 and "监控总览" in page.title()
        footer = page.locator("footer.monitoring-bottom-bar")
        expect(footer.locator("time")).to_have_text("2026-10-24 12:30 UTC")
        expect(page.locator(".monitoring-primary > :first-child")).to_have_class(
            "monitoring-surface monitoring-summary-surface"
        )
        expect(page.locator(".monitoring-topbar, .monitoring-topbar-item")).to_have_count(0)
        for duplicate in ("监控快照可用", "数据已就绪", "宏观总分", "技术指标"):
            expect(footer).not_to_contain_text(duplicate)
        assert footer.evaluate("""element => {
          window.monitoringFooterForVerification = element;
          const details = document.querySelector('#monitoring-macro-grid');
          return element.getBoundingClientRect().top >= details.getBoundingClientRect().bottom;
        }""")
        before = len(reads)
        payload["snapshot_at"] = "2026-10-24T13:00:00Z"
        with page.expect_response(lambda response: "/monitoring/dashboard" in response.url):
            page.get_by_role("button", name="刷新监控", exact=True).click()
        expect(footer.locator("time")).to_have_text("2026-10-24 13:00 UTC")
        assert len(reads) > before
        assert footer.evaluate("element => element === window.monitoringFooterForVerification")
        assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
        assert not errors
        page.evaluate("scrollTo(0, 0)")
        capture_workbench(page, f"monitoring-bottom-bar-{width}")
        guide = page.locator(".page-guide-fab")
        if guide.count() and guide.get_attribute("aria-expanded") == "false":
            guide.click()
            expect(page.locator(".page-guide-panel")).to_be_visible()
        page.evaluate("scrollTo(0, 0)")
        capture_workbench(page, f"monitoring-bottom-bar-guide-{width}")
        browser.close()


@pytest.mark.parametrize("stamp", [None, "not-a-timestamp"])
def test_missing_publication_time_does_not_invent_footer_time(base_url, stamp):
    payload = _monitoring_payload()
    payload.pop("updated_at")
    payload["snapshot_at"] = stamp
    payload["source_updated_at"] = "2026-10-20T01:00:00Z"
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_retained_monitoring(page)

        def respond(route):
            if "/monitoring/dashboard" in route.request.url:
                route.fulfill(json=payload)
            elif "/monitoring/macro-overview" in route.request.url:
                route.fulfill(json=payload["macro_overview"])
            else:
                fixture_api(route)

        page.route("**/api/v1/**", respond)
        page.goto(f"{base_url}/monitoring-page", wait_until="domcontentloaded")
        expect(page.locator(".macro-score-block > strong")).to_have_text("62")
        expect(page.locator("footer.monitoring-bottom-bar")).to_be_hidden()
        expect(page.locator("footer time")).to_have_count(0)
        browser.close()
