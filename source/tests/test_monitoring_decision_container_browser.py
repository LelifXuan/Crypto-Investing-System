"""The retained composite component keeps one reading surface and its children."""

import pytest
from playwright.sync_api import expect, sync_playwright
from retained_monitoring_component import install_retained_monitoring
from test_command_palette_browser_contract import fixture_api
from test_workbench_browser_contract import _monitoring_payload, capture_workbench


@pytest.mark.parametrize("width,height", [(2560, 1440), (1280, 800), (768, 1024)])
@pytest.mark.parametrize("state", ["ready", "pending", "unavailable"])
def test_monitoring_decision_group_owns_one_surface(base_url, width, height, state):
    payload = _monitoring_payload(score=59)
    if state == "pending":
        payload.update(
            status="missing",
            terminal_summary=None,
            refresh_enqueued=True,
            refresh_task_key="container-summary-job",
        )
    elif state == "unavailable":
        payload.update(terminal_summary=None)
        payload["macro_overview"].update(
            status="unavailable", total_score=None, layers=[], indicators=[]
        )

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(
            viewport={"width": width, "height": height}, reduced_motion="reduce"
        )
        install_retained_monitoring(page)
        errors = []
        reads = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

        def respond(route):
            url = route.request.url
            if "/monitoring/dashboard" in url:
                reads.append(url)
                route.fulfill(json=payload)
            elif "/monitoring/macro-overview" in url:
                route.fulfill(json=payload["macro_overview"])
            elif "/precompute/tasks/" in url:
                route.fulfill(json={"status": "running"})
            else:
                fixture_api(route)

        page.route("**/api/v1/**", respond)
        response = page.goto(f"{base_url}/monitoring-page", wait_until="domcontentloaded")
        assert response.status == 200
        expect(page.locator(".monitoring-refresh")).to_be_visible()
        surface = page.locator(".monitoring-summary-surface")
        expect(surface).to_have_count(1)
        page.evaluate(
            "document.querySelector('.monitoring-summary-surface').dataset.identity='kept'"
        )

        def check_surface():
            result = surface.evaluate("""outer => {
              const macro=outer.querySelector('.monitoring-panel');
              const summary=outer.querySelector('.terminal-summary-card');
              const host=outer.querySelector('#monitoring-terminal-summary');
              const a=getComputedStyle(outer), b=getComputedStyle(macro);
              const c=getComputedStyle(summary);
              const divider=getComputedStyle(host);
              const box=outer.getBoundingClientRect(), m=macro.getBoundingClientRect();
              const s=summary.getBoundingClientRect();
              const parent=outer.parentElement.getBoundingClientRect();
              const footer=outer.parentElement.querySelector('#monitoring-topbar')
                  .getBoundingClientRect();
              const details=outer.parentElement.querySelector('#monitoring-macro-grid')
                  .getBoundingClientRect();
              const note=outer.querySelector('.research-reference-observation');
              const contains=r=>r.left>=box.left&&r.right<=box.right
                  &&r.top>=box.top&&r.bottom<=box.bottom;
              return {background:a.backgroundColor,image:a.backgroundImage,border:a.borderTopWidth,
                borderColor:a.borderTopColor,
                radius:a.borderTopLeftRadius,blur:a.backdropFilter,
                padding:[b.padding,c.padding],innerBorders:[b.borderTopWidth,c.borderTopWidth],
                innerShadows:[b.boxShadow,c.boxShadow],contained:contains(m)&&contains(s),
                sectionGap:box.top-parent.top,footerAfterDetails:footer.top>=details.bottom-1,
                observation:!note||contains(note.getBoundingClientRect()),
                divider:[divider.borderInlineStartWidth,divider.borderBlockStartWidth],
                stacked:s.top>=m.bottom-1,overflow:document.documentElement.scrollWidth>innerWidth};
            }""")
            assert result["background"] != "rgba(0, 0, 0, 0)"
            # Current reading surfaces use a quiet tone with a transparent
            # border retaining the box geometry, rather than a gradient.
            assert result["image"] == "none"
            assert result["borderColor"] == "rgba(0, 0, 0, 0)"
            assert result["border"] == "1px" and result["radius"] == "14px"
            assert result["blur"] == "none"
            assert result["padding"][0] == result["padding"][1]
            assert result["innerBorders"] == ["0px", "0px"]
            assert result["innerShadows"] == ["none", "none"]
            assert result["contained"] and not result["overflow"]
            assert result["sectionGap"] == 0
            assert result["footerAfterDetails"]
            assert result["observation"]
            assert result["divider"] == (["0px", "1px"] if width <= 1180 else ["1px", "0px"])
            assert result["stacked"] == (width <= 1180)

        check_surface()
        with page.expect_response(
            lambda response: (
                "/monitoring/dashboard?" in response.url and response.request.method == "GET"
            )
        ):
            page.get_by_role("button", name="刷新监控", exact=True).click()
        expect(page.locator(".monitoring-refresh")).to_be_enabled()
        expect(surface).to_have_attribute("data-identity", "kept")
        check_surface()
        assert not errors
        capture_workbench(page, f"monitoring-container-{state}-{width}x{height}")
        browser.close()
