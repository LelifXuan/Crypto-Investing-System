"""Browser contract fixtures, not evidence of source execution or real fills."""

import re

import pytest
from playwright.sync_api import expect, sync_playwright
from test_workbench_browser_contract import BASE_URL
from test_workspace_chart_zoom_browser import install_payloads, published_payloads, screenshot


@pytest.mark.parametrize("validity", ["legacy", "verified", "terminal", "due", "inconsistent"])
def test_historical_trigger_display_and_plan_permission(validity):
    main, _, _, _ = published_payloads("crypto")
    opportunity = {
        "opportunity_id": "trigger-review-fixture",
        "market": "crypto",
        "primary_horizon": "weekly",
        "direction": "long",
        "state": "triggered",
        "trigger": {"entry_zone_low": "3814.56", "entry_zone_high": "3890", "target": "4000"},
        "invalidation": {"protective_stop": "3717"},
    }
    # Same complete geometry in all three cases isolates the validity gate.
    # Legacy publications deliberately omit both additive contract fields.
    if validity != "legacy":
        opportunity.update(
            triggered_at="2026-11-02T00:00:00Z",
            current_validity={
                "status": validity,
                "reason": "trigger_path_checked"
                if validity == "verified"
                else "historical_price_condition_reached",
                "checked_through": "2026-11-09T00:00:00Z",
                "review_published_at": "2026-11-09T00:05:00Z",
                "terminal_kind": "stop_hit" if validity == "terminal" else None,
                "terminal_at": "2026-11-09T00:00:00Z" if validity == "terminal" else None,
            },
        )
    if validity in {"due", "inconsistent"}:
        opportunity["current_validity"] = {
            "status": "unverified",
            "tracking_phase": "triggered",
            "reason": "trigger_reassessment_due"
            if validity == "due"
            else "trigger_review_inconsistent",
        }
    main["opportunities"] = [opportunity]
    saved = {
        "plan_id": "trigger-review-plan-fixture",
        "opportunity_id": opportunity["opportunity_id"],
        "instrument_id": main["instrument_id"],
        "market": "crypto",
        "horizon": "weekly",
        "snapshot_id": main["snapshot_id"],
        "status": "draft",
    }
    writes = []

    def save_plan(route):
        assert route.request.method == "POST"
        writes.append(route.request.post_data_json)
        route.fulfill(json={"plan_id": saved["plan_id"]})

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        install_payloads(page, "crypto")
        page.route("**/trading-workspace/opportunities?**", lambda route: route.fulfill(json=main))
        page.route(re.compile(r"/trading-workspace/plans/?$"), save_plan)
        page.route(
            "**/trading-workspace/plans/trigger-review-plan-fixture",
            lambda route: route.fulfill(json=saved),
        )
        response = page.goto(f"{BASE_URL}/crypto?horizon=weekly", wait_until="domcontentloaded")
        assert response.status == 200
        panel = page.locator('details[data-region="conditions"]')
        expect(panel.locator(".tws-opportunity")).to_be_attached()
        panel.locator(":scope > summary").click()
        expect(panel.get_by_text("曾触发", exact=True)).to_be_visible()
        review = panel.locator("[data-ws-trigger-validity]")
        expect(review).to_have_attribute(
            "data-ws-trigger-validity",
            "unverified" if validity in {"legacy", "due", "inconsistent"} else validity,
        )
        expect(review).to_contain_text("历史触发事实，不代表当前成交或持仓")
        preview = panel.locator('[data-ws-plan-action="preview"]')
        save = panel.locator('[data-ws-plan-action="save"]')
        if validity == "verified":
            expect(review).to_contain_text("已核验至最近完整 K 线")
            expect(review).to_contain_text("2026-11-02 00:00:00 UTC")
            expect(review).to_contain_text("2026-11-09 00:00:00 UTC")
            expect(preview).to_be_enabled()
            expect(save).to_be_disabled()
            panel.locator('input[data-ws-plan-field="amount"]').fill("250")
            preview.click()
            expect(save).to_be_enabled()
            save.click()
            expect(panel.locator("[data-ws-plan-id]")).to_have_text(saved["plan_id"])
            assert len(writes) == 1
            assert writes[0]["opportunity_id"] == opportunity["opportunity_id"]
            assert writes[0]["snapshot_id"] == main["snapshot_id"]
        else:
            expect(review).to_contain_text(
                {
                    "legacy": "当前有效性待核验",
                    "due": "原形态已到复核期",
                    "inconsistent": "原形态复核记录不一致",
                    "terminal": "后续已触及保护位",
                }[validity]
            )
            if validity == "legacy":
                expect(review).to_contain_text("旧快照未留存触发时刻")
            expect(
                panel.locator('[data-ws-plan-blocker="plan_current_validity_unverified"]')
            ).to_be_visible()
            expect(preview).to_have_count(0)
            expect(save).to_have_count(0)
            assert not writes
        screenshot(page, f"trigger-review-{validity}.png")
        assert not errors
        browser.close()


@pytest.mark.parametrize(
    ("state", "setup", "cutoff", "ended"),
    [
        ("watching", "breakout_retest", "突破前一根 K 线收盘时", True),
        ("armed", "trend_pullback", "确认回调参考位时", True),
        ("watching", "trend_pullback", "确认回调参考位时", False),
    ],
)
def test_untriggered_review_explains_frozen_target_once(state, setup, cutoff, ended):
    main, *_ = published_payloads("crypto")
    opportunity = {
        "opportunity_id": "pending-target",
        "market": "crypto",
        "primary_horizon": "weekly",
        "direction": "long",
        "state": state,
        "setup": setup,
        "trigger": {"entry_zone_low": "3814.56", "entry_zone_high": "3890", "target": None},
        "invalidation": {"protective_stop": "3717"},
        "blocked_reasons": [
            "PLAN_INCOMPLETE:no_verifiable_target",
            "INPUT_GAP:no_verifiable_target",
            "CONDITION_NOT_MET:target_available",
        ],
    }
    if ended:
        opportunity["current_validity"] = {
            "status": "terminal",
            "terminal_kind": "expired_no_trigger",
            "terminal_at": "2026-11-09T00:00:00Z",
        }
    main["opportunities"] = [opportunity]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        install_payloads(page, "crypto")
        page.route("**/trading-workspace/opportunities?**", lambda route: route.fulfill(json=main))
        assert page.goto(f"{BASE_URL}/crypto?horizon=weekly").status == 200
        panel = page.locator('details[data-region="conditions"]')
        expect(panel.locator(".tws-opportunity")).to_be_attached()
        if not panel.evaluate("el => el.open"):
            panel.locator(":scope > summary").click()
        expect(panel.locator('[data-ws-plan-blocker="plan_target_missing"]')).to_contain_text(
            cutoff
        )
        expect(panel.locator("[data-ws-plan-blocker]")).to_have_count(2 if ended else 1)
        expect(panel.locator("[data-ws-plan-action]")).to_have_count(0)
        expect(panel).to_contain_text("原判断无可核验目标")
        expect(panel).not_to_contain_text("条件补齐后")
        if ended:
            review = panel.locator('[data-ws-trigger-validity="terminal"]')
            expect(review).to_contain_text("条件已过期")
            expect(review).to_contain_text("2026-11-09 00:00:00 UTC")
            expect(panel.get_by_text("已结束", exact=True)).to_be_visible()
        screenshot(page, f"target-gap-{setup}-{state}.png")
        assert not errors
        browser.close()


def test_target_gap_belongs_to_the_selected_opportunity():
    main, *_ = published_payloads("traditional")
    main["gaps"] = ["no_verifiable_target", "structure_insufficient_confirmed_extremes"]
    current = {
        "opportunity_id": "current",
        "market": "traditional",
        "primary_horizon": "weekly",
        "state": "watching",
        "setup": "trend_pullback",
        "direction": "long",
        "trigger": {"entry_zone_low": "605", "entry_zone_high": "613", "target": "658.15"},
        "invalidation": {"protective_stop": "600"},
    }
    previous = {
        **current,
        "opportunity_id": "previous",
        "setup": "breakout_retest",
        "trigger": {**current["trigger"], "target": None},
        "blocked_reasons": ["INPUT_GAP:no_verifiable_target"],
    }
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        install_payloads(page, "traditional")
        page.route("**/trading-workspace/opportunities?**", lambda route: route.fulfill(json=main))
        url = f"{BASE_URL}/traditional?instrument={main['instrument_id']}&horizon=weekly"
        target_notice = page.locator('[data-ws-gap="no_verifiable_target"]')
        for rows in ([current, previous], [previous, current], []):
            main["opportunities"] = rows
            assert page.goto(url).status == 200
            expect(
                page.locator('[data-ws-gap="structure_insufficient_confirmed_extremes"]')
            ).to_be_visible()
            if not rows:
                expect(target_notice).to_be_visible()
                continue
            panel = page.locator('details[data-region="conditions"]')
            expect(panel.locator(".tws-opportunity")).to_be_attached()
            if not panel.evaluate("el => el.open"):
                panel.locator(":scope > summary").click()
            expect(target_notice).to_have_count(0)
            if rows[0] is current:
                expect(panel).to_contain_text("658.15")
                expect(panel.locator('[data-ws-plan-blocker="plan_target_missing"]')).to_have_count(
                    0
                )
            else:
                expect(panel).to_contain_text("原判断无可核验目标")
                expect(
                    panel.locator('[data-ws-plan-blocker="plan_target_missing"]')
                ).to_be_visible()
        assert not errors
        browser.close()
