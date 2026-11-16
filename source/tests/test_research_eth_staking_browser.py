"""Synthetic native state UI: folded detail, exact values, replay and cancel/LKG."""

import hashlib
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import expect, sync_playwright
from retained_research_components import install_retained_components
from test_research_browser import install_research, open_research_evidence
from test_research_eth_staking import fixture
from test_research_readings_browser import install_capture, open_saved_reading
from test_workbench_browser_contract import BASE_URL

from app.integrations.eth_staking_parser import GENESIS_TIME, state_facts
from app.repositories.research_repository import fact_identity
from app.schemas.research import EvidenceRecord
from app.schemas.research_eth_staking import ETHStakingView


def synthetic_view(cutoff, asset="ETH"):
    at = datetime.fromisoformat(cutoff.replace("Z", "+00:00"))
    if asset != "ETH":
        return ETHStakingView(asset=asset, as_of=at, status="not_applicable").model_dump(
            mode="json"
        )
    data = fixture()
    message = data["header"]["data"]["header"]["message"]
    slot = (int(at.timestamp()) - GENESIS_TIME) // 12 - 64
    message["slot"] = str(slot)
    leaves = (
        [slot.to_bytes(32, "little"), int(message["proposer_index"]).to_bytes(32, "little")]
        + [bytes.fromhex(message[k][2:]) for k in ["parent_root", "state_root", "body_root"]]
        + [bytes(32)] * 3
    )
    while len(leaves) > 1:
        leaves = [
            hashlib.sha256(leaves[i] + leaves[i + 1]).digest() for i in range(0, len(leaves), 2)
        ]
    data["header"]["data"]["root"] = "0x" + leaves[0].hex()
    seen = at - timedelta(seconds=1)
    records = [
        EvidenceRecord(fact_id=fact_identity(fact), fact=fact, recorded_at=seen)
        for fact, _ in state_facts(
            data["genesis"], data["header"], data["pending"], data["validators"], received_at=seen
        )
    ]
    return ETHStakingView(
        as_of=at,
        status="ready",
        records=records,
        checked_at=seen,
        published_at=seen,
        publication_attempt_id="research-attempt:eth-staking-synthetic",
    ).model_dump(mode="json")


def install_staking(page, state):
    def handle(route):
        url = urlsplit(route.request.url)
        asset = url.path.split("/")[-1]
        if route.request.method == "POST":
            return route.fulfill(json={})
        if state.get("staking_failure"):
            return route.abort("failed")
        cutoff = parse_qs(url.query).get("as_of", [datetime.now(timezone.utc).isoformat()])[0]
        route.fulfill(json=synthetic_view(cutoff, asset))

    page.route("**/api/v1/research/eth-staking/**", handle)

    def verify(route):
        state["staking_verifies"] = state.get("staking_verifies", 0) + 1
        route.fulfill(json={"matched": True, "network_used": False})

    page.route("**/api/v1/research/eth-staking-attempts/**", verify)


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_staking_is_eth_only_folded_exact_saved_and_replayed(width, height):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        state, errors = {"history_count": 700}, []
        page.on("pageerror", lambda error: errors.append(str(error)))
        install_retained_components(page)
        install_research(page, state)
        install_capture(page, state)
        install_staking(page, state)
        response = page.goto(BASE_URL + "/research-page", wait_until="domcontentloaded")
        assert response.status == 200
        expect(page.locator("[data-eth-staking-reading]")).to_have_count(0)
        page.locator('[data-research-asset="ETH"]').click()
        expect(page.locator("[data-eth-staking-reading]")).to_contain_text(
            "退出队列和部分提款申请都不是已发生卖出"
        )
        expect(page.locator("#research-fundingDetails-body")).to_be_hidden()
        open_research_evidence(page)
        page.locator('[data-research-disclosure="fundingDetails"]').click()
        expect(page.locator("[data-eth-staking-values]")).to_contain_text("3.000000000 ETH")
        expect(page.locator("[data-eth-staking-values]")).to_contain_text("这是等待余额")
        page.get_by_role("button", name="核验质押状态原文", exact=True).click()
        expect(page.locator("[data-eth-staking-verification]")).to_contain_text("重算一致")
        page.get_by_role("button", name="判断留档", exact=True).click()
        page.get_by_role("button", name="保存当前判断", exact=True).click()
        open_saved_reading(page)
        expect(page.locator(".research-reading-capture")).to_be_visible()
        captured = state["posts"][-1]
        assert (
            captured["output"]["version"] == "research-reading-v27"
            and captured["inputs"]["ethStaking"]["asset"] == "ETH"
        )
        saved_values = [
            record["fact"]["values"] for record in captured["inputs"]["ethStaking"]["records"]
        ]
        assert [
            values["execution_zero_address"]
            for values in saved_values
            if "execution_zero_address" in values
        ] == ["0E-9"]
        page.get_by_role("button", name="按留档规则离线重算", exact=True).click()
        expect(page.locator("[data-reading-verification]")).to_contain_text("重算一致")
        page.get_by_role("button", name="返回当前研究", exact=True).click()
        page.get_by_role("button", name="查看证据覆盖", exact=True).click()
        expect(page.locator('[data-coverage="eth_staking_state"]')).to_contain_text("已有发布")
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        output = Path(os.environ.get("RESEARCH_SCREENSHOT_DIR", "tests/screenshots/research"))
        output.mkdir(parents=True, exist_ok=True)
        page.evaluate("window.scrollTo({top:0,left:0,behavior:'instant'})")
        page.screenshot(path=str(output / f"eth-staking-{width}x{height}.png"), full_page=True)
        page.locator('[data-research-asset="HYPE"]').click()
        expect(page.locator("[data-eth-staking-reading]")).to_have_count(0)
        expect(page.locator('[data-coverage="eth_staking_state"]')).to_have_count(0)
        assert not errors
        browser.close()


def test_staking_failed_read_keeps_last_context_and_verification_is_cancelled():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state, held, errors = {"history_count": 700}, [], []
        install_retained_components(page)
        install_research(page, state)
        install_staking(page, state)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/research/eth-staking-attempts/**", lambda route: held.append(route))
        page.goto(BASE_URL + "/research-page", wait_until="domcontentloaded")
        page.locator('[data-research-asset="ETH"]').click()
        open_research_evidence(page)
        expect(page.locator("[data-eth-staking-reading]")).to_be_visible()
        page.locator('[data-research-disclosure="fundingDetails"]').click()
        page.get_by_role("button", name="核验质押状态原文", exact=True).click()
        expect(page.locator("[data-eth-staking-verification]")).to_contain_text("正在")
        open_research_evidence(page)
        page.locator('[data-research-disclosure="fundingDetails"]').click()
        expect(page.locator("#research-fundingDetails-body")).to_be_hidden()
        try:
            held[0].fulfill(json={"matched": True})
        except PlaywrightError:
            pass
        open_research_evidence(page)
        page.locator('[data-research-disclosure="fundingDetails"]').click()
        expect(page.locator("[data-eth-staking-verification]")).not_to_contain_text("正在")
        state["staking_failure"] = True
        page.locator('[data-timeframe="1d"]').click()
        expect(page.locator("[data-eth-staking-reading]")).to_contain_text("上次质押状态")
        page.locator('[data-research-asset="BTC"]').click()
        expect(page.locator("[data-eth-staking-values]")).to_have_count(0)
        assert not errors
        browser.close()
