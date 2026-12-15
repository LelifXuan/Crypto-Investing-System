"""An unchanged opportunity id must not leak a comparison into a newer publication."""

from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright
from test_workspace_chart_zoom_browser import install_payloads, published_payloads, screenshot
from test_workspace_plan_restore_browser import START, plan


def test_active_and_saved_reviews_only_show_matching_versions():
    main, *_ = published_payloads()
    saved = plan("original")
    main["opportunities"] = [
        dict(
            opportunity_id=saved["opportunity_id"],
            market="crypto",
            primary_horizon="weekly",
            state="triggered",
            direction="long",
            trigger={"entry_zone_low": "100", "entry_zone_high": "110"},
            invalidation={"protective_stop": "90"},
        )
    ]
    scope = {k: saved[k] for k in ("instrument_id", "horizon", "opportunity_id")}
    judgment = dict(
        **scope,
        judgment_id="selected",
        snapshot_id="zoom-snapshot",
        prior_judgment_id="older",
        revision_kind="substantive",
        trigger_json='{"entry_zone_low":"100"}',
        state="triggered",
    )
    comparison = dict(
        judgment_id="selected",
        prior_judgment_id="older",
        status="ready",
        prior_published_at="2026-10-01T00:00:00Z",
        fields=[
            dict(
                field="trigger.entry_zone_low",
                before="99.9999999999999999999999",
                after="100",
                status="changed",
                price_delta="1E-22",
            ),
            dict(field="targets", before=None, after=[], status="unknown"),
            dict(field="state", before="triggered", after="triggered", status="same"),
        ],
    )
    observation = dict(
        judgment_id="selected",
        timing="after_publication",
        metrics_status="no_execution_model",
        minutes_until_trigger_close=15,
        minutes_between_closes=1440,
    )
    origin = dict(
        judgment_id="selected",
        snapshot_id="zoom-snapshot",
        triggered_at="2025-12-01T00:00:00Z",
        review=dict(
            elapsed_bars=0, reference_close="100", reference_close_at="2025-12-01T00:00:00Z"
        ),
        position="inside",
    )
    calls, errors = [], []

    def review(route):
        url = urlsplit(route.request.url)
        calls.append(parse_qs(url.query))
        return route.fulfill(
            json=dict(
                **scope,
                judgments=[judgment],
                origins={"selected": origin},
                comparison=comparison,
                observation=observation,
            )
        )

    def plans(route):
        if urlsplit(route.request.url).path.endswith("/plans"):
            return route.fulfill(
                json=dict(
                    plans=[saved],
                    total=1,
                    scope={k: saved[k] for k in ("market", "instrument_id", "horizon")},
                )
            )
        return route.fulfill(json=saved)

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.on("pageerror", lambda error: errors.append(str(error)))
        install_payloads(page)
        page.route("**/trading-workspace/opportunities?**", lambda route: route.fulfill(json=main))
        page.route("**/trading-workspace/opportunities/*/judgments?**", review)
        page.route("**/trading-workspace/plans**", plans)
        assert page.goto(START).status == 200
        current = page.locator("[data-ws-judgment-section]")
        expect(page.locator("[data-ws-plan-id]").first).to_have_text("original")
        assert not calls
        load = current.locator("[data-ws-judgment-action=load]")
        load.click()
        table = current.locator("[data-ws-comparison]")
        expect(table).to_have_count(1)
        expect(table.locator("[data-condition-status=changed]")).to_contain_text("+1E-22")
        expect(table.locator("[data-condition-status=unknown]")).to_contain_text("未知未设置目标")
        expect(table).to_contain_text("99.9999999999999999999999")
        expect(current.locator("[data-ws-observation]")).to_contain_text("1440 分钟")
        expect(current.locator("[data-ws-origin]")).to_contain_text("0 根完整 K 线")
        expect(current.locator("[data-ws-origin]")).to_contain_text("位于区间内")
        assert "snapshot_id" not in calls[0]
        origin.update(position="above", boundary="100", distance_pct="0.00")
        history = page.locator("[data-ws-history]")
        history.locator("summary").first.click()
        history.locator("[data-history-row]").click()
        history.locator("[data-history-action=review]").click()
        expect(history.locator("[data-ws-comparison]")).to_have_count(1)
        assert calls[-1]["snapshot_id"] == ["zoom-snapshot"]
        screenshot(page, "judgment-comparison-plan.png")
        expect(history.locator("[data-ws-observation]")).to_contain_text("15 分钟")
        expect(history.locator("[data-ws-origin]")).to_contain_text("2025-12-01")
        expect(history.locator("[data-ws-origin]")).to_contain_text("高于上沿 不足万分之一")
        origin["snapshot_id"] = "wrong"
        observation["judgment_id"] = "wrong"
        comparison["prior_judgment_id"] = "wrong"
        load.click()
        expect(current.locator("[data-ws-comparison-note]")).to_contain_text("前版关联未能核实")
        expect(table).to_have_count(0)
        expect(current.locator("[data-ws-origin=unknown]")).to_be_visible()
        expect(history.locator("[data-ws-origin]")).to_contain_text("2025-12-01")
        expect(current.locator("[data-ws-observation]")).to_have_count(0)
        expect(history.locator("[data-ws-observation]")).to_have_count(1)
        judgment["snapshot_id"] = "unexpected"
        load.click()
        expect(current).to_contain_text("判断与当前发布版本不同")
        expect(current.locator("[data-ws-judgment-record]")).to_have_count(0)
        expect(history.locator("[data-ws-comparison]")).to_have_count(1)
        main["snapshot_id"] = main["published_views"][0]["snapshot_id"] = "next-publication"
        with page.expect_response(
            lambda response: "/trading-workspace/opportunities?" in response.url
        ):
            page.evaluate("window.dispatchEvent(new Event('online'))")
        expect(current).to_have_attribute("data-ws-judgment-stage", "idle")
        expect(history.locator("[data-ws-comparison]")).to_have_count(1)
        assert not errors
        browser.close()
