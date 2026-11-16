"""Browser plugin absent: prove refresh failure keeps its actual evidence window."""

import copy
import re
import time
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

import pytest
from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research
from test_research_loading_browser import capture
from test_workbench_browser_contract import BASE_URL


def setup(page, *, cold=False, jobs=("price-job",)):
    state, errors, requests, polls = {}, [], [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda request: requests.append(request.url))
    install_research(page, state)
    state["workbench_reads"] = 0

    def workbench(route):
        product = parse_qs(urlsplit(route.request.url).query)["product"][0]
        value = copy.deepcopy(state["price_markets"][product])
        state["workbench_reads"] += 1
        if state["workbench_reads"] == 1 and jobs:
            for index, view in enumerate(
                item for item in value["prices"] if item["series"]["asset"] == "BTC"
            ):
                view.update(
                    refresh={"job_id": jobs[index % len(jobs)], "status": "running"},
                    status="building" if cold else "stale_revalidating",
                )
                if cold:
                    view.update(snapshot=None, trend_systems=None)
        else:
            value["generated_at"] = datetime.now(timezone.utc).isoformat()
        state.setdefault("cutoffs", []).append(value["generated_at"])
        route.fulfill(json=value)

    page.route("**/research/workbench?**", workbench)
    page.route("**/refresh-jobs/*", lambda route: polls.append(route))
    return state, errors, requests, polls


def terminal(route, status):
    identifier = urlsplit(route.request.url).path.rsplit("/", 1)[-1]
    route.fulfill(json={"job_id": identifier, "status": status, "phase": status})


def wait_for(page, condition, timeout=8):
    deadline = time.monotonic() + timeout
    while not condition() and time.monotonic() < deadline:
        page.wait_for_timeout(30)
    assert condition()


def observation_urls(requests):
    return [url for url in requests if "/research/observations/" in url]


@pytest.mark.parametrize("status", ["failed", "missing"])
def test_failed_job_preserves_pending_observation_cutoff_and_late_receipts(status):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state, errors, requests, polls = setup(page)
        observations, sources, aborted = [], [], []
        page.on("requestfailed", lambda request: aborted.append(request.url))
        page.route("**/research/observations/BTC?**", lambda route: observations.append(route))
        page.route("**/research/coinglass/BTC", lambda route: sources.append(route))
        page.goto(BASE_URL + "/research-page")
        canvas = page.locator("#research-candle-chart")
        expect(canvas).to_have_attribute("data-snapshot-id", re.compile("research-price:.*"))
        canvas.evaluate("el=>window.savedResearchCanvas=el")
        canvas.focus()
        wait_for(page, lambda: observations and sources and polls)
        terminal(polls[0], status)
        expect(page.locator("#research-job-status")).to_contain_text("保留原观察窗口")
        assert not any("/research/observations/" in url for url in aborted)
        # This queued receipt was sent before failure and arrives after it.
        sources[0].fulfill(
            json={"asset": "BTC", "configured": False, "sources": [], "refresh_job_id": "price-job"}
        )
        observations[0].fallback()
        page.unroute("**/research/observations/BTC?**")
        page.wait_for_timeout(1200)
        assert state["workbench_reads"] == 1
        assert len(observation_urls(requests)) == 1
        assert len(polls) == 1
        assert parse_qs(urlsplit(observation_urls(requests)[0]).query)["as_of"] == state["cutoffs"]
        assert canvas.evaluate("el=>el===window.savedResearchCanvas")
        expect(canvas).to_be_focused()
        expect(page.locator(".research-reading-status")).to_have_count(0)
        expect(page.locator('.research-horizon-notice[role="status"]')).to_contain_text(
            "当前价格待核验"
        )
        capture(page, "refresh-" + status)
        assert not errors, errors
        browser.close()


def test_failed_cold_job_stops_activity_without_a_price_or_market_conclusion():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state, errors, requests, polls = setup(page, cold=True)
        page.goto(BASE_URL + "/research-page")
        wait_for(page, lambda: polls)
        terminal(polls[0], "failed")
        expect(page.locator(".research-chart-empty")).to_have_text("暂无可展示的已发布行情")
        expect(page.locator(".research-reading-status")).to_have_count(0)
        expect(page.locator("#research-job-status")).to_contain_text("更新未成功")
        assert state["workbench_reads"] == 1 and not observation_urls(requests)
        assert not page.locator("#research-candle-chart").get_attribute("data-snapshot-id")
        assert "0.00" not in page.locator("#research-context").inner_text()
        capture(page, "refresh-cold-failed")
        assert not errors, errors
        browser.close()


@pytest.mark.parametrize("mixed", [False, True])
def test_success_crosses_one_fresh_barrier_even_when_another_job_failed(mixed):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state, errors, requests, polls = setup(
            page, jobs=("price-job", "other-job") if mixed else ("price-job",)
        )
        page.goto(BASE_URL + "/research-page")
        expect(page.locator("#research-candle-chart")).to_have_attribute(
            "data-snapshot-id", re.compile("research-price:.*")
        )
        wait_for(page, lambda: len(polls) == (2 if mixed else 1) and observation_urls(requests))
        original = state["price_markets"]["SPOT"]["prices"]
        view = next(
            v for v in original if (v["series"]["asset"], v["series"]["timeframe"]) == ("BTC", "4h")
        )
        old_id = view["snapshot"]["snapshot_id"]
        new_id = "research-price:" + "c" * 64
        changed = copy.deepcopy(view["snapshot"])
        changed["snapshot_id"] = new_id
        view["snapshot"] = changed
        state["price_snapshots"][new_id] = changed
        state["price_histories"][new_id] = state["price_histories"][old_id]
        for index, route in enumerate(polls[:]):
            terminal(route, "failed" if mixed and index else "success")
        expect(page.locator("#research-candle-chart")).to_have_attribute("data-snapshot-id", new_id)
        wait_for(page, lambda: len(observation_urls(requests)) == 2)
        assert state["workbench_reads"] == 2
        assert state["cutoffs"][0] != state["cutoffs"][1]
        query = parse_qs(urlsplit(observation_urls(requests)[-1]).query)
        assert query["as_of"] == [state["cutoffs"][1]] and query["snapshot_id"] == [new_id]
        assert not errors, errors
        browser.close()


def test_poll_transport_failure_retries_then_failed_receipt_keeps_evidence():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state, errors, requests, polls = setup(page)
        page.goto(BASE_URL + "/research-page")
        wait_for(page, lambda: polls)
        polls[0].abort("failed")
        wait_for(page, lambda: len(polls) == 2)
        terminal(polls[1], "failed")
        expect(page.locator("#research-job-status")).to_contain_text("保留原观察窗口")
        assert state["workbench_reads"] == 1
        assert len(observation_urls(requests)) == 1
        assert not errors, errors
        browser.close()


def test_failed_source_job_clears_building_state_and_ignores_its_late_copy():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state, errors, requests, polls = setup(page, jobs=())

        def source(route):
            query = parse_qs(urlsplit(route.request.url).query)
            if "as_of" in query:
                route.fallback()
            else:
                route.fulfill(
                    json={"asset": "BTC", "product": "SPOT", "refresh_job_id": "liquidity-job"}
                )

        page.route("**/research/liquidity/BTC?**", source)
        page.goto(BASE_URL + "/research-page#coverage")
        wait_for(page, lambda: polls)
        row = page.locator('[data-coverage="liquidity_book"]')
        expect(row).to_have_attribute("data-source-state", "building")
        terminal(polls[0], "failed")
        expect(row).to_have_attribute("data-source-state", "missing")
        page.locator('[data-timeframe="1d"]').click()
        expect(page.locator(".research-chart-head h2")).to_have_text("BTC · 日线")
        page.wait_for_timeout(1100)
        expect(row).to_have_attribute("data-source-state", "missing")
        assert len(polls) == 1 and state["workbench_reads"] == 1
        assert len(observation_urls(requests)) == 1
        assert not errors, errors
        browser.close()


@pytest.mark.parametrize("action", ["online", "periodic"])
def test_failed_refresh_does_not_prevent_next_automatic_read(action):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.clock.install()
        state, errors, requests, polls = setup(page)
        page.goto(BASE_URL + "/research-page")
        wait_for(page, lambda: polls and observation_urls(requests))
        terminal(polls[0], "failed")
        expect(page.locator("#research-job-status")).to_contain_text("保留原观察窗口")
        if action == "online":
            wake_reader(page)
        else:
            page.clock.fast_forward(60000)
        wait_for(page, lambda: len(observation_urls(requests)) == 2)
        assert state["workbench_reads"] == 2
        assert parse_qs(urlsplit(observation_urls(requests)[-1]).query)["as_of"] == [
            state["cutoffs"][-1]
        ]
        assert state["cutoffs"][0] != state["cutoffs"][-1]
        expect(page.locator("#research-job-status")).not_to_contain_text("更新未成功")
        expect(page.locator("#research-job-status")).not_to_contain_text("已安排更新")
        assert not errors, errors
        browser.close()


def test_product_switch_cancels_old_poll_barrier_before_it_can_restart_details():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        _, errors, requests, polls = setup(page)
        page.goto(BASE_URL + "/research-page")
        expect(page.locator("#research-candle-chart")).to_have_attribute(
            "data-snapshot-id", re.compile("research-price:.*")
        )
        wait_for(page, lambda: polls)
        held = []
        page.route("**/research/workbench?product=SPOT", lambda route: held.append(route))
        terminal(polls[0], "success")
        wait_for(page, lambda: held)
        page.locator('[data-product="SWAP"]').click()
        expect(page.locator(".research-source-line")).to_contain_text("SWAP")
        wait_for(
            page,
            lambda: any("product=SWAP" in url for url in observation_urls(requests)),
        )
        page.wait_for_timeout(200)
        assert len([url for url in observation_urls(requests) if "product=SWAP" in url]) == 1
        assert not errors, errors
        browser.close()


def test_success_with_same_price_ids_rechecks_sources_and_reuses_the_chart():
    """A source may publish without changing the immutable price snapshot IDs."""
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state, errors, requests, polls = setup(page)
        page.goto(BASE_URL + "/research-page")
        canvas = page.locator("#research-candle-chart")
        expect(canvas).to_have_attribute("data-snapshot-id", re.compile("research-price:.*"))
        canvas.evaluate("el=>window.savedResearchCanvas=el")
        wait_for(page, lambda: polls and observation_urls(requests))
        terminal(polls[0], "success")
        wait_for(page, lambda: len(observation_urls(requests)) == 2)
        first, second = (parse_qs(urlsplit(url).query) for url in observation_urls(requests))
        assert first["snapshot_id"] == second["snapshot_id"]
        assert first["day_snapshot_id"] == second["day_snapshot_id"]
        assert first["as_of"] != second["as_of"] == [state["cutoffs"][-1]]
        wait_for(
            page,
            lambda: any(
                "/research/liquidity/BTC?" in url
                and parse_qs(urlsplit(url).query).get("as_of") == second["as_of"]
                for url in requests
            ),
        )
        assert state["workbench_reads"] == 2
        assert len([url for url in requests if "/chart?" in url]) == 1
        assert canvas.evaluate("el=>el===window.savedResearchCanvas")
        assert not errors, errors
        browser.close()
