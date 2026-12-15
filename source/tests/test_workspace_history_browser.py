"""Historical plans stay reachable without an active published opportunity."""

from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from test_workspace_chart_zoom_browser import install_payloads, published_payloads, screenshot
from test_workspace_plan_restore_browser import START, plan


def test_history_is_lazy_scoped_paginated_and_rejects_mixed_snapshots():
    rows = [plan(f"plan-{n}", status="reserved" if n == 10 else "draft") for n in range(11)]
    reads, writes, errors = [], [], []
    mismatch = False

    def serve(route):
        req = route.request
        url = urlsplit(req.url)
        params = parse_qs(url.query)
        reads.append(req.url)
        if req.method != "GET":
            writes.append(req.url)
            return route.fulfill(json={})
        if url.path.endswith("/plans"):
            assert "opportunity_id" not in params
            scope = {key: params[key][0] for key in ("instrument_id", "horizon", "market")}
            start = int(params["offset"][0])
            scope["offset"] = start
            scope["status"] = params.get("status", [None])[0]
            if scope["horizon"] != "weekly":
                return route.fulfill(json={"plans": [rows[0]], "scope": scope, "total": 1})
            data = rows if "status" not in params else rows[-1:]
            return route.fulfill(
                json={"plans": data[start : start + 10], "scope": scope, "total": len(data)}
            )
        if url.path.endswith("/judgments"):
            assert params["snapshot_id"] == ["zoom-snapshot"]
            identity = {k: rows[-1][k] for k in ("instrument_id", "horizon", "opportunity_id")}
            row = dict(identity, judgment_id="unrelated", snapshot_id="later")
            return route.fulfill(json=dict(identity, judgments=[row]))
        row = next(p for p in rows if url.path.endswith("/" + p["plan_id"]))
        assert params["include_budget_entries"] == ["true"]
        entry = dict(kind="reserve", entry_id="held", risk_amount="25.5", margin_amount="450")
        route.fulfill(
            json=dict(
                row, snapshot_id="wrong" if mismatch else row["snapshot_id"], budget_entries=[entry]
            )
        )

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.on("pageerror", lambda error: errors.append(str(error)))
        install_payloads(page)
        main, *_ = published_payloads()

        def workspace(route):
            query = parse_qs(urlsplit(route.request.url).query)
            route.fulfill(json=dict(main, horizon=query["horizon"][0]))

        page.route("**/trading-workspace/opportunities?**", workspace)
        page.route("**/trading-workspace/plans**", serve)
        page.route("**/trading-workspace/opportunities/*/judgments?**", serve)
        assert page.goto(START).status == 200
        history = page.locator("[data-ws-history]")
        expect(history).to_be_visible()
        assert not reads
        history.locator("summary").first.click()
        items = history.locator("[data-history-row]")
        expect(items).to_have_count(10)
        history.locator("[data-history-action=next]").click()
        expect(items).to_have_count(1)
        items.first.click()
        expect(history.locator("[data-ws-plan-id]")).to_have_text("plan-10")
        expect(history).to_contain_text("风险额 25.5 · 保证金 450")
        history.locator("[data-history-action=review]").click()
        expect(history).to_contain_text("判断与计划快照不符")
        expect(history.locator("[data-history-review]")).to_have_count(0)
        history.locator("[data-history-action=release]").click()
        mismatch = True
        history.locator("[data-history-action=confirm]").click()
        expect(history).to_contain_text("身份或状态未能核实")
        assert not writes
        history.locator("[data-history-action=filter]").click()
        expect(history.locator("[data-history-action=filter]")).to_have_text("查看全部计划")
        expect(items).to_have_count(1)
        screenshot(page, "history-stale-plan.png")
        page.locator('button[data-ws-horizon="daily"]').click()
        expect(history).to_have_js_property("open", False)
        expect(page.locator('[data-ws-horizon="daily"].is-active')).to_be_visible()
        history.locator("summary").first.click()
        expect(history).to_contain_text("历史计划未能读取")
        expect(items).to_have_count(0)
        assert not errors
        browser.close()


@pytest.mark.parametrize("matched", [True, False])
def test_confirm_release_checks_the_original_ledger_amounts(matched):
    row = plan("old-held", status="reserved")
    held = dict(entry_id="reserve", kind="reserve", risk_amount="11.10", margin_amount="97.15")
    entries = [held]
    calls = []

    def serve(route):
        req = route.request
        path = urlsplit(req.url).path
        calls.append((req.method, path.rsplit("/", 1)[-1]))
        if path.endswith("/plans"):
            return route.fulfill(
                json=dict(
                    plans=[row],
                    total=1,
                    scope={k: row[k] for k in ("market", "horizon", "instrument_id")},
                )
            )
        if req.method == "POST":
            row["status"] = "released"
            entries.append(
                dict(
                    held,
                    entry_id="return",
                    kind="release",
                    margin_amount="97.15" if matched else "96",
                )
            )
            return route.fulfill(json=row)
        return route.fulfill(json=dict(row, budget_entries=entries))

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_payloads(page)
        page.route("**/trading-workspace/plans**", serve)
        assert page.goto(START).status == 200
        panel = page.locator("[data-ws-history]")
        panel.locator("summary").first.click()
        panel.locator("[data-history-row]").click()
        release = panel.locator("[data-history-action=release]")
        release.click()
        panel.locator("[data-history-action=cancel]").click()
        assert all(method == "GET" for method, _ in calls)
        release.click()
        panel.locator("[data-history-action=confirm]").click()
        expect(panel).to_contain_text("已核实预留释放" if matched else "未能核对计划状态和退还金额")
        expect(release).to_have_count(0)
        assert calls == [
            ("GET", "plans"),
            ("GET", "old-held"),
            ("GET", "old-held"),
            ("POST", "release"),
            ("GET", "old-held"),
        ]
        browser.close()
