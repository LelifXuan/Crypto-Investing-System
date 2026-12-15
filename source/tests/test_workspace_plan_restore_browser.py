"""Plan restoration and actions against controlled workspace HTTP fixtures."""

from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from test_workbench_browser_contract import BASE_URL
from test_workspace_chart_zoom_browser import install_payloads, published_payloads, screenshot

BTC = "btc-usdt-perp"
ETH = "eth-usdt-perp"
START = f"{BASE_URL}/crypto?horizon=weekly&instrument={BTC}"
ID = "[data-ws-plan-id]"
PANEL = 'details[data-region="conditions"]'


def plan(key, instrument=BTC, horizon="weekly", status="draft"):
    return {
        "plan_id": key,
        "market": "crypto",
        "instrument_id": instrument,
        "horizon": horizon,
        "opportunity_id": "shared-opportunity",
        "snapshot_id": "zoom-snapshot",
        "status": status,
        "amount": "200",
        "direction": "long",
        "entry_zone_low": "100",
        "entry_zone_high": "110",
        "protective_stop": "90",
        "targets": ["120"],
    }


@pytest.fixture
def extra_opportunities():
    return []


@pytest.fixture
def workspace(extra_opportunities):
    records = [plan(f"week-{i}") for i in range(8, 0, -1)]
    records.extend((plan("day", horizon="daily"), plan("eth", instrument=ETH)))
    requests = []
    terminal = set()
    main, *_ = published_payloads()
    main["instruments"].append(dict(main["instruments"][0], asset="ETH", instrument_id=ETH))

    def respond(route):
        req = route.request
        url = urlsplit(req.url)
        query = parse_qs(url.query)
        instrument = query.get("instrument_id", [BTC])[0]
        horizon = query.get("horizon", ["weekly"])[0]
        if url.path.endswith("/opportunities"):
            valid = "terminal" if (instrument, horizon) in terminal else "verified"
            opportunity = {
                "opportunity_id": "shared-opportunity",
                "market": "crypto",
                "primary_horizon": horizon,
                "state": "triggered",
                "direction": "long",
                "current_validity": {"status": valid, "terminal_kind": "stop_hit"},
                "trigger": {"entry_zone_low": "100", "entry_zone_high": "110", "target": "120"},
                "invalidation": {"protective_stop": "90"},
            }
            return route.fulfill(
                json=dict(
                    main,
                    instrument_id=instrument,
                    horizon=horizon,
                    opportunities=[opportunity, *extra_opportunities],
                )
            )
        path = url.path.split("/plans", 1)[1].strip("/")
        requests.append((req.method, path, instrument, horizon))
        if not path and req.method == "GET":
            matching = [
                item
                for item in records
                if item["instrument_id"] == instrument
                and item["horizon"] == horizon
                and all(
                    item.get(k) == query[k][0]
                    for k in ("market", "opportunity_id", "status")
                    if k in query
                )
            ]
            limit = int(query.get("limit", ["20"])[0])
            return route.fulfill(json={"plans": matching[:limit], "total": len(matching)})
        if not path:
            saved = dict(req.post_data_json, plan_id="saved-now", status="draft")
            records.insert(0, saved)
            return route.fulfill(json=saved)
        key, _, action = path.partition("/")
        item = next(row for row in records if row["plan_id"] == key)
        if action:
            item["status"] = {"release": "released", "reserve": "reserved"}[action]
        return route.fulfill(json=item)

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("response", lambda r: errors.append(r.status) if r.status >= 400 else None)
        install_payloads(page)
        page.route("**/trading-workspace/opportunities?**", respond)
        page.route("**/trading-workspace/plans**", respond)
        yield page, records, requests, terminal
        browser.close()
        assert not errors


def open_panel(page):
    panel = page.locator(PANEL)
    expect(panel.locator(".tws-opportunity")).to_be_attached()
    if not panel.evaluate("el => el.open"):
        panel.locator(":scope > summary").click()
    return panel


def restored_panel(page):
    # A newly matched plan opens the panel. Clicking its summary while the
    # list request settles can close it between the check and click.
    panel = page.locator(PANEL)
    expect(panel.locator(ID)).to_have_text("week-8")
    expect(panel).to_have_js_property("open", True)
    return panel


def capture(page, name):
    # Keep fixed navigation at the top of the full-page capture after button clicks.
    page.evaluate("window.scrollTo({top: 0, behavior: 'instant'})")
    screenshot(page, name)


def test_retired_crypto_bookmark_uses_default_before_requesting_any_data(workspace):
    page, _, _, _ = workspace
    urls = []
    page.on("request", lambda request: urls.append(request.url) if "/api/" in request.url else None)
    assert page.goto(f"{BASE_URL}/crypto?horizon=daily&instrument=bnb-usdt-perp").status == 200
    expect(page.locator(ID)).to_have_text("day")
    expect(page.locator('[data-ws-instrument="bnb-usdt-perp"]')).to_have_count(0)
    query = parse_qs(urlsplit(page.url).query)
    assert query["instrument"] == [BTC] and query["horizon"] == ["daily"]
    assert urls and all("bnb-usdt-perp" not in url for url in urls)
    capture(page, "crypto-retired-bookmark.png")


def test_restore_newest_then_switch_horizon_and_instrument(workspace):
    page, _, requests, _ = workspace
    assert page.goto(START).status == 200
    expect(page.locator(ID)).to_have_text("week-8")
    assert page.reload().status == 200
    restored_panel(page)
    capture(page, "plan-restore-newest.png")
    page.locator('button.tws-horizon-btn[data-ws-horizon="daily"]').click()
    expect(page.locator(ID)).to_have_text("day")
    page.locator('button.tws-horizon-btn[data-ws-horizon="weekly"]').click()
    expect(page.locator(ID)).to_have_text("week-8")
    page.locator(f'button[data-ws-instrument="{ETH}"]').click()
    expect(page.locator(ID)).to_have_text("eth")
    open_panel(page)
    capture(page, "plan-restore-switched.png")
    assert [r[2:] for r in requests if not r[1]] == [
        (BTC, "weekly"),
        (BTC, "weekly"),
        (BTC, "daily"),
        (BTC, "weekly"),
        (ETH, "weekly"),
    ]
    assert all(r[0] == "GET" for r in requests)


@pytest.mark.parametrize("switch", [False, True], ids=["new-save", "changed-horizon"])
def test_late_read_cannot_replace_current_plan(workspace, switch):
    page, _, requests, _ = workspace
    # Hold an already received response, even when its signal is later aborted.
    page.add_init_script("""const originalFetch = window.fetch.bind(window);
      window.fetch = async (...args) => {
        const response = await originalFetch(...args);
        if (String(args[0]).endsWith('/plans/week-8')) {
          const body = await response.json();
          await new Promise(resolve => {window.finishOldRead = resolve});
          return Response.json(body);
        }
        return response;
      };""")
    assert page.goto(START).status == 200
    page.wait_for_function("!!window.finishOldRead")
    panel = open_panel(page)
    if switch:
        page.locator('button.tws-horizon-btn[data-ws-horizon="daily"]').click()
    else:
        panel.locator('[data-ws-plan-field="amount"]').fill("250")
        panel.locator('[data-ws-plan-action="preview"]').click()
        panel.locator('[data-ws-plan-action="save"]').click()
    expected = "day" if switch else "saved-now"
    expect(panel.locator(ID)).to_have_text(expected)
    page.evaluate("async () => {finishOldRead(); await new Promise(requestAnimationFrame)}")
    expect(panel.locator(ID)).to_have_text(expected)
    assert [r[1] for r in requests if r[0] == "POST"] == ([] if switch else [""])


def test_wrong_instrument_detail_never_enables_budget_action(workspace):
    page, _, requests, _ = workspace
    page.route(
        "**/plans/week-8",
        lambda route: route.fulfill(json=plan("week-8", instrument=ETH, status="reserved")),
    )
    with page.expect_response("**/plans/week-8"):
        assert page.goto(START).status == 200
    panel = open_panel(page)
    page.wait_for_load_state("networkidle")
    expect(panel.locator(ID)).to_have_count(0)
    expect(panel.locator('[data-ws-plan-action="release"]:enabled')).to_have_count(0)
    assert all(r[0] == "GET" for r in requests)


def test_reserved_plan_can_be_released_after_terminal_review(workspace):
    page, records, requests, terminal = workspace
    records[0]["status"] = "reserved"
    records[0]["snapshot_id"] = "previous-publication"
    terminal.add((BTC, "weekly"))
    assert page.goto(START).status == 200
    panel = restored_panel(page)
    expect(panel.locator('[data-ws-plan-action="save"]')).to_have_count(0)
    expect(panel.locator('[data-ws-plan-action="reserve"]')).to_have_count(0)
    release = panel.locator('[data-ws-plan-action="release"]')
    expect(release).to_be_enabled()
    capture(page, "plan-terminal-reserved.png")
    release.click()
    expect(panel.locator("[data-ws-saved-plan]")).to_contain_text("已释放")
    expect(panel.locator('[data-ws-plan-action="release"]:enabled')).to_have_count(0)
    assert [r[1] for r in requests if r[0] == "POST"] == ["week-8/release"]
    capture(page, "plan-terminal-released.png")


def test_uncertain_release_readback_clears_old_action_and_preserves_notice(workspace):
    page, records, requests, terminal = workspace
    records[0]["status"] = "reserved"
    terminal.add((BTC, "weekly"))
    assert page.goto(START).status == 200
    panel = restored_panel(page)
    release = panel.locator('[data-ws-plan-action="release"]')
    expect(release).to_be_enabled()
    # POST succeeds but the following read still reports the old status.
    page.route("**/plans/week-8", lambda r: r.fulfill(json=plan("week-8", status="reserved")))
    release.click()
    expect(panel.locator("[data-ws-plan-notice]")).to_contain_text("计划状态未能核实")
    expect(release).to_have_count(0)
    assert [r[1] for r in requests if r[0] == "POST"] == ["week-8/release"]


PREVIOUS = "[data-ws-previous-reservations]"


@pytest.mark.parametrize("mismatch", [False, True], ids=["release", "stale-summary"])
def test_prior_reservation_is_independent_of_newest_even_beyond_first_page(workspace, mismatch):
    page, records, requests, terminal = workspace
    terminal.add((BTC, "weekly"))
    records[:0] = [
        dict(plan(f"other-{i}", status="reserved"), opportunity_id="other") for i in range(21)
    ]
    records.extend(plan(f"draft-{i}") for i in range(21))
    records.append(dict(plan("old-held", status="reserved"), snapshot_id="previous-publication"))
    assert page.goto(START).status == 200
    panel = restored_panel(page)
    prior = panel.locator(PREVIOUS)
    prior.locator("summary").click()
    expect(prior).to_contain_text("old-held")
    expect(prior).not_to_contain_text("other-")
    expect(prior).to_contain_text("previous-publication")
    expect(panel.locator('[data-ws-plan-action="reserve"]')).to_have_count(0)
    if mismatch:
        records[-1]["snapshot_id"] = "different-snapshot"
    else:
        capture(page, "plan-previous-reservation.png")
    prior.locator("button").click()
    expect(prior).to_have_count(0)
    expect(panel.locator(ID)).to_have_text("week-8")
    if mismatch:
        expect(panel.locator("[data-ws-plan-notice]")).to_contain_text("未提交释放")
        assert all(req[0] == "GET" for req in requests)
    else:
        expect(panel.locator("[data-ws-plan-notice]")).to_contain_text("已释放")
        assert [
            (method, path)
            for method, path, *_ in requests
            if path == "old-held" or method == "POST"
        ] == [
            ("GET", "old-held"),
            ("POST", "old-held/release"),
            ("GET", "old-held"),
        ]
        assert page.reload().status == 200
        restored_panel(page)
        expect(page.locator(PREVIOUS)).to_have_count(0)


def test_save_revision_keeps_previous_reservation_available(workspace):
    page, records, requests, _ = workspace
    records[0]["status"] = "reserved"
    assert page.goto(START).status == 200
    panel = restored_panel(page)
    panel.get_by_text("修改条件并另存为新计划", exact=True).click()
    panel.locator('[data-ws-plan-field="amount"]').fill("250")
    panel.locator('[data-ws-plan-action="preview"]').click()
    panel.locator('[data-ws-plan-action="save"]').click()
    expect(panel.locator(ID)).to_have_text("saved-now")
    panel.locator(PREVIOUS + " summary").click()
    expect(panel.locator(PREVIOUS)).to_contain_text("week-8")
    panel.locator(PREVIOUS + " button").click()
    expect(panel.locator(PREVIOUS)).to_have_count(0)
    expect(panel.locator(ID)).to_have_text("saved-now")
    expect(panel.locator('[data-ws-plan-action="reserve"]')).to_be_enabled()
    assert [r[1] for r in requests if r[0] == "POST"] == ["", "week-8/release"]


def test_multiple_opportunities_keep_plans_and_reservations_separate(
    workspace, extra_opportunities
):
    page, records, requests, _ = workspace
    other = "second:retest|long"
    extra_opportunities.extend(
        [
            {
                "opportunity_id": other,
                "market": "crypto",
                "primary_horizon": "weekly",
                "setup": "breakout_retest",
                "state": "triggered",
                "direction": "long",
                "current_validity": {"status": "terminal", "terminal_kind": "stop_hit"},
                "trigger": {"entry_zone_low": "103", "entry_zone_high": "118", "target": "148.15"},
                "invalidation": {"protective_stop": "88"},
            },
            {
                "opportunity_id": "wrong-instrument",
                "market": "crypto",
                "primary_horizon": "weekly",
                "instrument_id": ETH,
            },
            {"opportunity_id": "wrong-horizon", "market": "crypto", "primary_horizon": "daily"},
        ]
    )
    records.insert(0, dict(plan("prior", status="reserved"), opportunity_id=other))
    reads = []
    page.on("request", lambda req: reads.append(req.url) if "/opportunities?" in req.url else None)
    page.goto(START)
    panel = restored_panel(page)
    buttons = panel.locator("[data-ws-opportunity]")
    expect(buttons).to_have_count(2)
    buttons.last.click()
    expect(panel).to_be_visible()
    expect(buttons.last).to_have_attribute("aria-pressed", "true")
    expect(panel.locator(ID)).to_have_text("prior")
    expect(panel.locator("[data-ws-trigger-validity=terminal]")).to_be_visible()
    expect(panel.locator("[data-ws-plan-action=release]")).to_be_enabled()
    expect(panel.locator("[data-ws-plan-action=reserve]")).to_have_count(0)
    expect(panel.locator(".tws-opportunity")).to_contain_text("148.15")
    judgment_reads = []

    def wrong_history(route):
        judgment_reads.append(urlsplit(route.request.url).path)
        route.fulfill(json={"opportunity_id": "shared-opportunity", "judgments": []})

    page.route("**/opportunities/*/judgments?**", wrong_history)
    page.locator("[data-ws-judgment-action=load]").click()
    expect(page.locator("[data-ws-judgment-section]")).to_contain_text("记录与当前机会不匹配")
    assert judgment_reads[0].endswith("/second%3Aretest%7Clong/judgments")
    capture(page, "opportunity-terminal-reserved.png")
    buttons.first.click()
    expect(panel.locator(ID)).to_have_text("week-8")
    expect(panel.locator("[data-ws-plan-action=release]")).to_be_disabled()
    expect(panel).not_to_contain_text("148.15")
    expect(page.locator("[data-ws-judgment-section]")).to_have_attribute(
        "data-ws-judgment-stage", "idle"
    )
    buttons.last.click()
    buttons.first.click()
    expect(panel.locator(ID)).to_have_text("week-8")
    expect(buttons.first).to_have_attribute("aria-pressed", "true")
    assert len(reads) == 1
    assert all(method == "GET" for method, *_ in requests)

    # Re-reading the same view keeps the choice. If the selected row leaves
    # the publication, its plan and reservations must disappear with it.
    buttons.last.click()
    expect(panel.locator(ID)).to_have_text("prior")
    weekly = page.locator('button[data-ws-horizon="weekly"]')
    with page.expect_response("**/trading-workspace/opportunities?**"):
        weekly.click()
    expect(buttons.last).to_have_attribute("aria-pressed", "true")
    expect(panel.locator(ID)).to_have_text("prior")
    extra_opportunities.clear()
    weekly.click()
    expect(buttons).to_have_count(0)
    expect(panel.locator(ID)).to_have_text("week-8")
    expect(panel.locator("[data-ws-plan-action=release]")).to_be_disabled()
