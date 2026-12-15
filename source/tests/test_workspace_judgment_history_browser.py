"""Read an old judgment with neither a surviving setup nor a saved plan."""

from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright
from test_workspace_chart_zoom_browser import install_payloads, published_payloads, screenshot
from test_workspace_plan_restore_browser import BTC, START


def test_read_archived_publication_without_plan():
    errors, reads = [], []
    scope = dict(instrument_id=BTC, horizon="weekly")
    common = dict(
        **scope, opportunity_id="same", episode_id="e", phase="terminal", label="已到目标"
    )
    old = dict(
        **common, judgment_id="before", snapshot_id="s1", published_at="2026-11-01T00:00:00Z"
    )
    new = dict(**common, judgment_id="after", snapshot_id="s2", published_at="2026-11-02T00:00:00Z")
    wrong = fail = False

    def serve(route):
        url = urlsplit(route.request.url)
        reads.append(url)
        assert route.request.method == "GET"
        params = {k: v[0] for k, v in parse_qs(url.query).items()}
        if "snapshot_id" in params:
            assert params["snapshot_id"] == "s1" and params["limit"] == "1"
            entry = dict(old, judgment_id="after") if wrong else old
            return route.fulfill(json=dict(**common, judgments=[entry]))
        if fail:
            return route.fulfill(status=503, json={})
        if "grouped" in params or "structure_id" in params:
            structure = dict(
                structure_id="a" * 64,
                kind="support",
                price="99.10000000000000001",
                bar_close="2026-10-12T00:00:00Z",
                confirmed_close="2026-10-19T00:00:00Z",
                versions=2,
                first_judgment_id="before",
                first_observation="triggered",
            )
            grouped = "grouped" in params
            if not grouped:
                assert params["structure_id"] == structure["structure_id"]
            return route.fulfill(
                json=dict(
                    **scope,
                    availability="ready",
                    grouped=grouped,
                    structure_id=params.get("structure_id"),
                    counts=dict(
                        versions=3,
                        without_anchor=1,
                        initial=1,
                        republished=1,
                        substantive=0,
                        unclassified=1,
                        verified_structures=1,
                        first_observations={"triggered": 1},
                        prior_tracking={},
                        resolved=1,
                    ),
                    rows=[
                        dict(x, structure=structure, as_of="2026-10-31T12:00:00Z")
                        for x in ([new] if grouped else [new, old])
                    ],
                )
            )
        end = params.get("cursor") or params.get("through")
        return route.fulfill(
            json=dict(
                **scope,
                availability="ready",
                phase=params.get("phase"),
                through=params.get("through"),
                cursor=params.get("cursor"),
                next_cursor=None if end else "after",
                rows=[old if end else new],
            )
        )

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.on("pageerror", lambda e: errors.append(str(e)))
        install_payloads(page)
        main, *_ = published_payloads()

        def workspace(route):
            query = parse_qs(urlsplit(route.request.url).query)
            route.fulfill(json=dict(main, horizon=query["horizon"][0], opportunities=[]))

        page.route("**/trading-workspace/opportunities?**", workspace)
        page.route("**/trading-workspace/judgments?**", serve)
        page.route("**/trading-workspace/opportunities/*/judgments?**", serve)
        assert page.goto(START).status == 200
        panel = page.locator("[data-ws-judgment-history]")
        expect(panel).to_be_visible()
        assert not reads
        toggle = panel.locator("summary").first
        toggle.click()
        row = panel.locator("[data-archive-row]")
        expect(row).to_contain_text("2026-11-02")
        panel.locator("[data-archive-mode]").click()
        expect(panel.locator("[data-archive-counts]")).to_contain_text("核实 1 个结构")
        expect(row).to_contain_text("99.10000000000000001")
        expect(row).to_contain_text("分析时点 2026-10-31 12:00:00 UTC")
        expect(panel.locator("[data-archive-observations]")).to_contain_text("触发比例 1/1")
        panel.locator("[data-archive-group]").click()
        expect(row).to_have_count(2)
        expect(row.last).to_contain_text("本版计入结构统计")
        expect(row.first).not_to_contain_text("本版计入结构统计")
        row.last.click()
        expect(panel.locator("[data-ws-judgment-record=before]")).to_be_visible()
        panel.locator("[data-archive-mode]").click()
        expect(panel.locator("[data-archive-group]")).to_be_visible()
        panel.locator("[data-archive-mode]").click()
        expect(panel.locator("[data-archive-counts]")).to_have_count(0)
        panel.locator("[data-archive-next]").click()
        expect(row).to_contain_text("2026-11-01")
        panel.locator("[data-archive-prev]").click()
        expect(row).to_contain_text("2026-11-02")
        panel.locator("[data-archive-phase=terminal]").click()
        expect(panel.locator("[data-archive-phase=terminal]")).to_have_attribute(
            "aria-pressed", "true"
        )
        panel.locator("[data-archive-date]").fill("2026-11-01")
        expect(row).to_contain_text("2026-11-01")
        assert "phase=terminal" in reads[-1].query
        expect(panel.locator("[data-archive-phase=terminal].tws-btn--primary")).to_be_visible()
        wrong = True
        row.click()
        expect(panel).to_contain_text("版本不符")
        expect(panel.locator("[data-ws-judgment-record]")).to_have_count(0)
        wrong = False
        row.click()
        expect(panel.locator("[data-ws-judgment-record=before]")).to_be_visible()
        assert not panel.locator("[data-ws-plan-action],[data-ws-judgment-action]").count()
        screenshot(page, "historical-judgment.png")
        fail = True
        panel.locator("[data-archive-refresh]").click()
        expect(panel).to_contain_text("暂留上次列表")
        expect(row).to_contain_text("2026-11-01")
        toggle.click()
        expect(row).to_have_count(0)
        fail = False
        page.locator('button[data-ws-horizon="daily"]').click()
        expect(page.locator('[data-ws-horizon="daily"].is-active')).to_be_visible()
        toggle.click()
        expect(panel).to_contain_text("历史判断暂不可读")
        expect(row).to_have_count(0)
        assert not errors
        browser.close()
