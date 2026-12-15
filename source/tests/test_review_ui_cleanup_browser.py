"""Owner screenshot regressions: one status, spaced navigation, concise empty states."""

import pytest
from playwright.sync_api import expect, sync_playwright
from test_analysis_evidence_browser import install_evidence
from test_command_palette_browser_contract import fixture_api
from test_workbench_browser_contract import BASE_URL, _btc_payload


@pytest.mark.parametrize("height", [1440, 1600])
def test_analysis_pending_has_one_status_and_reference_toggle_is_spaced(height):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": height})
        state = {}
        install_evidence(page, state)
        page.goto(f"{BASE_URL}/indicators-page")
        cards = page.locator("#analysis-signal-cards > .signal-card")
        expect(page.locator("#analysis-statusbar")).to_contain_text("正在更新分析")
        expect(cards).to_have_count(9)
        expect(cards.locator(".signal-number, .signal-viz, .loading-pulse")).to_have_count(0)
        pending_titles = cards.locator("strong").all_text_contents()
        assert len(set(pending_titles)) == 9
        expect(page.locator(".analysis-chart-grid canvas")).to_have_count(0)
        expect(page.locator("#analysis-statusbar .status-banner")).to_have_count(1)
        expect(page.locator("#analysis-statusbar .status-mode-badge")).to_have_count(0)
        page.get_by_role("button", name="展开配置与参考", exact=True).click()
        toggle = page.get_by_role("button", name="收起配置与参考", exact=True)
        first_reference = page.locator("#reference-tools-body [data-page-link]").first
        assert toggle.evaluate("e => getComputedStyle(e).boxShadow") == "none"
        assert toggle.evaluate("e => getComputedStyle(e).borderColor") == "rgba(0, 0, 0, 0)"
        assert (
            first_reference.bounding_box()["y"]
            - (toggle.bounding_box()["y"] + toggle.bounding_box()["height"])
            >= 16
        )
        toggle.click()
        expect(page.locator("#reference-tools-body")).to_be_hidden()
        page.get_by_role("button", name="展开配置与参考", exact=True).click()
        expect(first_reference).to_be_visible()
        state.update(task="completed", rsi=74)
        expect(cards).to_have_count(9)
        expect(page.locator(".analysis-skeleton-card")).to_have_count(0)
        assert cards.locator("strong").all_text_contents() == pending_titles
        expect(page.locator('[data-workbench-id="analysis:rsi"] .signal-value')).to_contain_text(
            "74"
        )
        browser.close()


@pytest.mark.parametrize("insufficient", [True, False])
def test_derivatives_keeps_available_analysis_but_hides_internal_missing_reason(insufficient):
    diagnostic = "价格与持仓变化尚无法可靠计算，不能将缺失数据解释为方向中性。"
    payload = _btc_payload()
    if insufficient:
        payload["joint_analysis"]["inference_blocks"][0].update(
            tone="data_insufficient", conclusion="期货杠杆数据不足", implication=diagnostic
        )
        payload["cards"][0].update(
            state="data_insufficient", conclusion="期货杠杆数据不足", implication=diagnostic
        )
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})

        def route_api(route):
            if "/btc-derivatives/dashboard" in route.request.url:
                route.fulfill(json=payload)
            else:
                fixture_api(route)

        page.route("**/api/v1/**", route_api)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{BASE_URL}/btc-derivatives-page")
        expect(page.locator('[data-chart-section="summary"]')).to_be_visible()
        page.locator(".btc-audit-toggle").click()
        expect(page.locator("#btc-audit-body")).to_be_visible()
        if insufficient:
            expect(
                page.locator('.btc-evidence-tile[data-tone="data_insufficient"] h3')
            ).to_have_text("期货杠杆数据不足")
            assert diagnostic not in page.locator("#page-root").inner_text()
            assert diagnostic not in page.locator("#page-root").inner_html()
        else:
            expect(page.locator('[data-chart-section="summary"]')).to_contain_text("维持区间观察。")
        assert not errors
        browser.close()
