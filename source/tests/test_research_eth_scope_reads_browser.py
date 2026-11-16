"""Non-ETH views need only the cutoff-bound not-applicable projection."""

from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research, open_research_evidence
from test_research_eth_staking_browser import install_staking, synthetic_view
from test_research_eth_withdrawal_browser import flow_view, install_flow
from test_research_readings_browser import install_capture, open_saved_reading
from test_workbench_browser_contract import BASE_URL


def test_eth_sources_follow_asset_scope_without_changing_archived_inputs(tmp_path):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            errors, requests = [], []
            page.on("pageerror", lambda error: errors.append(str(error)))

            def record(request):
                url = urlsplit(request.url)
                if "/research/eth-staking/" in url.path or "/research/eth-withdrawals/" in url.path:
                    requests.append((url.path, parse_qs(url.query)))

            page.on("request", record)
            state = {"history_count": 200}
            install_research(page, state)
            install_capture(page, state)
            install_staking(page, state)
            install_flow(page, state)
            assert (
                page.goto(f"{BASE_URL}/research-page", wait_until="domcontentloaded").status == 200
            )
            expect(page.locator('[data-research-asset="BTC"]')).to_have_attribute(
                "aria-pressed", "true"
            )
            page.wait_for_load_state("networkidle")
            cutoff = state["price_markets"]["SPOT"]["generated_at"]
            btc = [(path, query) for path, query in requests if path.endswith("/BTC")]
            assert len(btc) == 2
            assert all(query.get("as_of") == [cutoff] for _, query in btc)
            assert {path.rsplit("/", 2)[-2] for path, _ in btc} == {
                "eth-staking",
                "eth-withdrawals",
            }

            # The optimized requests must still preserve the real API's
            # not-applicable projections, fixed cutoff and archive replay.
            request = playwright.request.new_context(base_url=BASE_URL)
            try:
                for name, expected in (
                    ("eth-staking", synthetic_view(cutoff, "BTC")),
                    ("eth-withdrawals", flow_view(cutoff, "BTC")),
                ):
                    response = request.get(f"/api/v1/research/{name}/BTC", params={"as_of": cutoff})
                    assert response.ok and response.json() == expected
            finally:
                request.dispose()
            page.get_by_role("button", name="判断留档", exact=True).click()
            page.get_by_role("button", name="保存当前判断", exact=True).click()
            open_saved_reading(page)
            captured = state["posts"][-1]
            assert captured["inputs"]["ethStaking"] == synthetic_view(cutoff, "BTC")
            assert captured["inputs"]["ethWithdrawals"] == flow_view(cutoff, "BTC")
            page.get_by_role("button", name="按留档规则离线重算", exact=True).click()
            expect(page.locator("[data-reading-verification]")).to_contain_text("重算一致")
            page.get_by_role("button", name="返回当前研究", exact=True).click()

            page.locator('[data-research-asset="ETH"]').click()
            expect(page.locator("[data-eth-withdrawals-reading]")).to_contain_text(
                "6.000000001 ETH"
            )
            page.wait_for_load_state("networkidle")
            eth = [(path, query) for path, query in requests if path.endswith("/ETH")]
            for source in ("eth-staking", "eth-withdrawals"):
                calls = [query for path, query in eth if f"/{source}/" in path]
                # A newer publication can trigger one extra barrier refresh.
                assert any("as_of" not in query for query in calls)
                assert any(query.get("as_of") == [cutoff] for query in calls)
                assert all("as_of" not in query or query["as_of"] == [cutoff] for query in calls)
            expect(page.locator("[data-eth-withdrawals-reading]")).to_contain_text(
                "不能据此增加空头确认"
            )
            open_research_evidence(page)
            funding = page.locator('[data-research-disclosure="fundingDetails"]')
            if funding.get_attribute("aria-expanded") != "true":
                funding.click()
            zero_balance = page.locator("[data-eth-staking-values] .research-fact-row").filter(
                has_text="执行层零地址凭证余额"
            )
            expect(zero_balance.locator("dd")).to_have_text("0.000000000 ETH")
            page.locator("details").evaluate_all("items => items.forEach(item => item.open = true)")
            guide = page.locator(".page-guide-fab")
            if guide.count() and guide.get_attribute("aria-expanded") == "false":
                guide.click()
            zero_balance.scroll_into_view_if_needed()
            page.screenshot(path=str(tmp_path / "eth-zero-balance.png"), full_page=True)
            expect(page.locator("[data-eth-withdrawals-values]")).to_contain_text("5.000000001 ETH")
            amount = page.locator("[data-eth-withdrawals-values]").get_by_text("5.000000001 ETH")
            amount.scroll_into_view_if_needed()
            expect(amount).to_be_in_viewport()
            page.screenshot(
                path=str(tmp_path / "eth-evidence-after-scope-change.png"), full_page=True
            )
            if guide.count() and guide.get_attribute("aria-expanded") == "true":
                guide.click()
            for asset in ("HYPE", "OKB", "BTC"):
                before = len(requests)
                page.locator(f'[data-research-asset="{asset}"]').click()
                expect(page.locator(f'[data-research-asset="{asset}"]')).to_have_attribute(
                    "aria-pressed", "true"
                )
                expect(page.locator("[data-eth-withdrawals-reading]")).to_have_count(0)
                expect(page.locator("[data-eth-staking-reading]")).to_have_count(0)
                page.wait_for_load_state("networkidle")
                calls = [
                    (path, query) for path, query in requests[before:] if path.endswith(f"/{asset}")
                ]
                assert len(calls) == 2
                assert all(query.get("as_of") == [cutoff] for _, query in calls)
            assert not errors
        finally:
            browser.close()


def test_eth_values_are_readable_in_current_coverage(tmp_path):
    """Exercise the shipped coverage panel without retained-component overrides."""
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            state = {"history_count": 200}
            install_research(page, state)
            install_staking(page, state)
            install_flow(page, state)
            assert (
                page.goto(f"{BASE_URL}/research-page", wait_until="domcontentloaded").status == 200
            )
            page.locator('[data-research-asset="ETH"]').click()
            expect(page.locator("[data-eth-withdrawals-reading]")).to_contain_text(
                "6.000000001 ETH"
            )
            open_research_evidence(page)
            page.locator('[data-research-disclosure="fundingDetails"]').click()
            zero_balance = page.locator(
                ".research-coverage [data-eth-staking-values] .research-fact-row"
            ).filter(has_text="执行层零地址凭证余额")
            expect(zero_balance.locator("dd")).to_have_text("0.000000000 ETH")
            label = zero_balance.locator("dt")
            assert label.bounding_box()["width"] >= 200
            assert label.bounding_box()["height"] < 60
            page.locator("details").evaluate_all("items => items.forEach(item => item.open = true)")
            guide = page.locator(".page-guide-fab")
            if guide.count() and guide.get_attribute("aria-expanded") == "false":
                guide.click()
            zero_balance.scroll_into_view_if_needed()
            page.screenshot(path=str(tmp_path / "current-eth-values.png"), full_page=True)
            assert not errors
        finally:
            browser.close()
