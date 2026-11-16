"""Synthetic full-window credits: compact interpretation, exact detail and replay."""

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import expect, sync_playwright
from retained_research_components import install_retained_components
from test_research_browser import install_research, open_research_evidence
from test_research_eth_staking_browser import install_staking
from test_research_readings_browser import install_capture, open_saved_reading
from test_workbench_browser_contract import BASE_URL

from app.repositories.research_repository import fact_identity
from app.schemas.research import EvidenceFact, EvidenceRecord
from app.schemas.research_eth_withdrawals import ETHWithdrawalView
from app.services.research_eth_withdrawals import target_window


def flow_view(cutoff, asset):
    at = datetime.fromisoformat(cutoff.replace("Z", "+00:00"))
    end, seen = target_window(at), at - timedelta(seconds=1)
    if asset != "ETH":
        return ETHWithdrawalView(
            asset=asset, as_of=at, target_window_end=end, status="not_applicable"
        ).model_dump(mode="json")
    fact = EvidenceFact(
        family="staking",
        asset="ETH",
        metric="actual_withdrawals_4h",
        source="publicnode_blockscout",
        source_url="https://eth.blockscout.com/api/v2/withdrawals",
        source_event_id="synthetic-window",
        revision="synthetic",
        event_time=end,
        available_at=seen,
        availability_basis="first_observed",
        values={"total": "6.000000001", "zero_address": "1", "nonzero_address": "5.000000001"},
        unit="ETH",
        quality="reported",
        formula_version="eth-withdrawal-commitments-v1",
        metadata={
            "scope": "complete_closed_4h_withdrawals",
            "window_start": (end - timedelta(hours=4)).isoformat(),
            "window_end": end.isoformat(),
            "block_count": 1200,
            "withdrawal_count": 3,
            "amount_basis": "rewards_and_principal_not_separated",
            "integrity": "execution_header_keccak_and_withdrawal_trie_verified",
            "finality": "provider_reported_not_light_client_verified",
            "market_direction": "not_inferred",
            "exchange_destination": "not_observed",
            "sale": "not_observed",
        },
    )
    return ETHWithdrawalView(
        as_of=at,
        target_window_end=end,
        status="ready",
        records=[EvidenceRecord(fact_id=fact_identity(fact), fact=fact, recorded_at=seen)],
        checked_at=seen,
        published_at=seen,
        publication_attempt_id="research-attempt:flow-synthetic",
    ).model_dump(mode="json")


def install_flow(page, state):
    def read(route):
        url = urlsplit(route.request.url)
        if state.get("flow_failure"):
            return route.abort("failed")
        cutoff = parse_qs(url.query).get("as_of", [datetime.now(timezone.utc).isoformat()])[0]
        view = flow_view(cutoff, url.path.rsplit("/", 1)[-1])
        if route.request.method == "POST":
            return route.fulfill(
                json={
                    "status": "current",
                    "target_window_end": view["target_window_end"],
                    "job": None,
                }
            )
        route.fulfill(json=view)

    page.route("**/api/v1/research/eth-withdrawals/**", read)
    page.route(
        "**/api/v1/research/eth-withdrawals-attempts/**",
        lambda r: r.fulfill(json={"matched": True, "network_used": False}),
    )


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_complete_credits_merge_into_existing_summary_and_preserve_exact_replay(width, height):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        state, errors = {"history_count": 700}, []
        page.on("pageerror", lambda e: errors.append(str(e)))
        install_retained_components(page)
        install_research(page, state)
        install_capture(page, state)
        install_staking(page, state)
        install_flow(page, state)
        assert page.goto(BASE_URL + "/research-page", wait_until="domcontentloaded").status == 200
        expect(page.locator("[data-eth-withdrawals-reading]")).to_have_count(0)
        page.locator('[data-research-asset="ETH"]').click()
        summary = page.locator("[data-eth-withdrawals-reading]")
        expect(summary).to_contain_text("6.000000001 ETH")
        expect(summary).not_to_contain_text("实际到账与交易所去向仍缺证据")
        expect(summary).to_contain_text("不能据此增加空头确认")
        expect(page.locator("#research-fundingDetails-body")).to_be_hidden()
        open_research_evidence(page)
        page.locator('[data-research-disclosure="fundingDetails"]').click()
        expect(page.locator("[data-eth-withdrawals-values]")).to_contain_text("5.000000001 ETH")
        page.get_by_role("button", name="核验实际提款原文", exact=True).click()
        expect(page.locator("[data-eth-withdrawals-verification]")).to_contain_text("重算一致")
        page.get_by_role("button", name="判断留档", exact=True).click()
        page.get_by_role("button", name="保存当前判断", exact=True).click()
        open_saved_reading(page)
        expect(page.locator(".research-reading-capture")).to_be_visible()
        body = state["posts"][-1]
        assert body["output"]["version"] == "research-reading-v27"
        assert (
            body["inputs"]["ethWithdrawals"]["records"][0]["fact"]["values"]["total"]
            == "6.000000001"
        )
        page.get_by_role("button", name="按留档规则离线重算", exact=True).click()
        expect(page.locator("[data-reading-verification]")).to_contain_text("重算一致")
        page.get_by_role("button", name="返回当前研究", exact=True).click()
        page.get_by_role("button", name="查看证据覆盖", exact=True).click()
        expect(page.locator('[data-coverage="eth_withdrawals_4h"]')).to_contain_text("已有发布")
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        output = Path(os.environ.get("RESEARCH_SCREENSHOT_DIR", "tests/screenshots/research"))
        output.mkdir(parents=True, exist_ok=True)
        page.evaluate("window.scrollTo({top:0,left:0,behavior:'instant'})")
        page.screenshot(path=str(output / f"eth-withdrawals-{width}x{height}.png"), full_page=True)
        page.locator('[data-research-asset="HYPE"]').click()
        expect(page.locator("[data-eth-withdrawals-reading]")).to_have_count(0)
        expect(page.locator('[data-coverage="eth_withdrawals_4h"]')).to_have_count(0)
        assert not errors
        browser.close()


def test_failed_read_keeps_old_credit_context_and_fold_cancels_verification():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state, held = {"history_count": 700}, []
        install_retained_components(page)
        install_research(page, state)
        install_flow(page, state)
        page.route("**/research/eth-withdrawals-attempts/**", lambda r: held.append(r))
        page.goto(BASE_URL + "/research-page", wait_until="domcontentloaded")
        page.locator('[data-research-asset="ETH"]').click()
        open_research_evidence(page)
        expect(page.locator("[data-eth-withdrawals-reading]")).to_be_visible()
        page.locator('[data-research-disclosure="fundingDetails"]').click()
        page.get_by_role("button", name="核验实际提款原文", exact=True).click()
        expect(page.locator("[data-eth-withdrawals-verification]")).to_contain_text("正在")
        open_research_evidence(page)
        page.locator('[data-research-disclosure="fundingDetails"]').click()
        try:
            held[0].fulfill(json={"matched": True})
        except PlaywrightError:
            pass
        open_research_evidence(page)
        page.locator('[data-research-disclosure="fundingDetails"]').click()
        expect(page.locator("[data-eth-withdrawals-verification]")).not_to_contain_text("正在")
        state["flow_failure"] = True
        page.locator('[data-timeframe="1d"]').click()
        expect(page.locator("[data-eth-withdrawals-reading]")).to_contain_text("上次已核验提款窗")
        page.locator('[data-research-asset="BTC"]').click()
        expect(page.locator("[data-eth-withdrawals-values]")).to_have_count(0)
        browser.close()


def test_new_publication_crosses_workbench_cutoff_once_without_a_refresh_loop():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state, counts = {"history_count": 700}, {"current": 0, "historical": 0}
        install_retained_components(page)
        install_research(page, state)
        old = datetime.fromisoformat(state["price_markets"]["SPOT"]["generated_at"])
        newer = old + timedelta(seconds=2)

        def race(route):
            url = urlsplit(route.request.url)
            asset = url.path.rsplit("/", 1)[-1]
            cutoff = parse_qs(url.query).get("as_of", [None])[0]
            if cutoff is None:
                counts["current"] += 1
                if asset == "ETH":
                    state["price_markets"]["SPOT"]["generated_at"] = newer.isoformat()
                return route.fulfill(json=flow_view(newer.isoformat(), asset))
            counts["historical"] += 1
            view = flow_view(cutoff, asset)
            if asset == "ETH" and datetime.fromisoformat(cutoff.replace("Z", "+00:00")) < newer:
                view.update(
                    records=[],
                    publication_attempt_id=None,
                    published_at=None,
                    status="source_unavailable",
                )
            route.fulfill(json=view)

        page.route("**/api/v1/research/eth-withdrawals/**", race)
        page.goto(BASE_URL + "/research-page", wait_until="domcontentloaded")
        page.locator('[data-research-asset="ETH"]').click()
        expect(page.locator("[data-eth-withdrawals-reading]")).to_contain_text("6.000000001 ETH")
        # Two detail passes plus initial BTC; a stable publication must not loop.
        page.wait_for_timeout(300)
        assert 2 <= counts["current"] <= 4 and 2 <= counts["historical"] <= 4
        browser.close()
