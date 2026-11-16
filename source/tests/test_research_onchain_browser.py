"""Synthetic dates/values for UI behavior; production-chain proof is separate."""

import os
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from retained_research_components import install_retained_components
from test_coinmetrics_parser import REFERENCE, ROWS
from test_research_browser import install_research, open_research_evidence
from test_research_readings_browser import install_capture, open_saved_reading
from test_workbench_browser_contract import BASE_URL

from app.integrations.coinmetrics_parser import row_fact
from app.repositories.research_repository import fact_identity
from app.schemas.research import EvidenceRecord
from app.schemas.research_onchain import ResearchOnchainView


def onchain_view(asset, cutoff):
    at = datetime.fromisoformat(cutoff.replace("Z", "+00:00"))
    if asset not in {"BTC", "ETH"}:
        return ResearchOnchainView(
            asset=asset, as_of=at, status="not_applicable", error_code="onchain_asset_not_supported"
        ).model_dump(mode="json")
    row = deepcopy(next(r for r in ROWS if r["asset"] == asset.lower()))
    day = at.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=2)
    row["time"] = day.isoformat().replace("+00:00", "Z")
    for metric in ["FlowInExNtv", "FlowOutExNtv"]:
        row[metric + "-status-time"] = (
            (day + timedelta(hours=26)).isoformat().replace("+00:00", "Z")
        )
    fact, _ = row_fact(row, REFERENCE, asset=asset, received_at=at - timedelta(seconds=1))
    record = EvidenceRecord(fact_id=fact_identity(fact), recorded_at=fact.available_at, fact=fact)
    return ResearchOnchainView(
        asset=asset,
        as_of=at,
        status="ready",
        records=[record],
        omitted_reports=[{"report_time": day + timedelta(days=1), "missing_metrics": ["outflow"]}],
        checked_at=at,
        published_at=at,
        publication_attempt_id=f"fixture-onchain-{asset}",
    ).model_dump(mode="json")


def install_onchain(page, state):
    def handle(route):
        state.setdefault("onchain_requests", []).append(route.request.url)
        if route.request.method == "POST":
            route.fulfill(json={"jobs": []})
            return
        if state.get("onchain_failure"):
            route.abort("failed")
            return
        url = urlsplit(route.request.url)
        asset = url.path.split("/onchain/")[1].split("/")[0]
        cutoff = parse_qs(url.query).get("as_of", [datetime.now(UTC).isoformat()])[0]
        route.fulfill(json=onchain_view(asset, cutoff))

    page.route("**/api/v1/research/onchain/**", handle)
    page.route(
        "**/api/v1/research/onchain-attempts/**",
        lambda route: route.fulfill(json={"matched": True, "network_used": False}),
    )


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_daily_transfer_context_is_folded_scoped_saved_and_replayed(width, height):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        state, errors = {"history_count": 700}, []
        page.on("pageerror", lambda error: errors.append(str(error)))
        install_retained_components(page)
        install_research(page, state)
        install_capture(page, state)
        install_onchain(page, state)
        response = page.goto(f"{BASE_URL}/research-page", wait_until="domcontentloaded")
        assert response.status == 200
        expect(page.locator("[data-onchain-reading]")).to_contain_text("初值待复核")
        expect(page.locator("[data-onchain-reading]")).to_contain_text("报告日数据未齐")
        expect(page.locator("[data-onchain-reading]")).to_contain_text(
            "不能替代对 4H 结构是否失效的判断"
        )
        expect(page.locator("#research-fundingDetails-body")).to_be_hidden()
        open_research_evidence(page)
        page.locator('[data-research-disclosure="fundingDetails"]').click()
        expect(page.locator("[data-onchain-details]")).to_contain_text("日度链上转移")
        page.get_by_role("button", name="核验链上转移原文", exact=True).click()
        expect(page.locator("[data-onchain-verification]")).to_contain_text("重算一致")
        page.get_by_role("button", name="判断留档", exact=True).click()
        page.get_by_role("button", name="保存当前判断", exact=True).click()
        open_saved_reading(page)
        expect(page.locator(".research-reading-capture")).to_be_visible()
        body = state["posts"][0]
        assert body["output"]["version"] == "research-reading-v27"
        assert body["inputs"]["onchain"]["asset"] == "BTC"
        assert body["inputs"]["onchain"]["omitted_reports"][0]["missing_metrics"] == ["outflow"]
        assert "不能当作投资者净买卖" in body["output"]["onchainTakeaway"]
        assert "也不抵消 4H 结构失效" in body["output"]["onchainTakeaway"]
        page.get_by_role("button", name="按留档规则离线重算", exact=True).click()
        expect(page.locator("[data-reading-verification]")).to_contain_text("重算一致")
        page.get_by_role("button", name="返回当前研究", exact=True).click()
        page.get_by_role("button", name="查看证据覆盖", exact=True).click()
        expect(page.locator('[data-coverage="onchain_transfers"]')).to_contain_text("已有发布")
        page.evaluate("window.scrollTo({top:0,left:0,behavior:'instant'})")
        output = Path(
            os.getenv(
                "RESEARCH_SCREENSHOT_DIR",
                "../reports/crypto-upgrade-20261019/onchain-integration/browser",
            )
        )
        output.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(output / f"onchain-{width}x{height}.png"), full_page=True)
        assert page.evaluate("scrollY===0 && document.documentElement.scrollWidth<=innerWidth")
        state["onchain_failure"] = True
        wake_reader(page)
        expect(page.locator("[data-onchain-reading]")).to_contain_text("上次链上证据")
        expect(page.locator('[data-coverage="onchain_transfers"]')).to_contain_text("上次证据")
        state["onchain_failure"] = False
        page.locator('[data-product="SWAP"]').click()
        expect(page.locator("[data-onchain-reading]")).to_contain_text("不能当作投资者净买卖")
        page.locator('[data-research-asset="ETH"]').click()
        expect(page.locator("[data-onchain-details]")).to_contain_text("ETH")
        page.locator('[data-research-asset="HYPE"]').click()
        expect(page.locator("[data-onchain-reading]")).to_have_count(0)
        expect(page.locator('[data-coverage="onchain_transfers"]')).to_contain_text("不适用")
        assert not errors
        browser.close()


def test_all_supplement_reads_fail_without_erasing_published_price_context():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state, errors, failed = {"history_count": 700}, [], set()
        page.on("pageerror", lambda error: errors.append(str(error)))
        install_retained_components(page)
        install_research(page, state)

        def fail(route):
            failed.add(urlsplit(route.request.url).path)
            route.abort("failed")

        for pattern in [
            "**/research/coinglass/**",
            "**/research/evidence/**",
            "**/research/snapshots/*/chart?**",
            "**/research/price-changes/**",
            "**/research/observations/**",
            "**/research/liquidity/**",
            "**/research/calendar?**",
            "**/research/onchain/**",
            "**/research/macro-context**",
            "**/research/eth-staking/**",
            "**/research/eth-withdrawals/**",
        ]:
            page.route(pattern, fail)
        page.goto(f"{BASE_URL}/research-page", wait_until="domcontentloaded")
        expect(page.locator("#research-evidence")).to_contain_text("来源暂不可读")
        expect(page.locator(".research-chart-head h2")).to_contain_text("BTC")
        expect(page.locator("#research-context")).to_contain_text("日线 EMA30/60/90 多头排列")
        expect(page.locator("#research-context")).not_to_contain_text("正在读取")
        page.get_by_role("button", name="查看证据覆盖", exact=True).click()
        expect(page.locator('[data-coverage="price_4h"]')).to_contain_text("已有发布")
        expect(page.locator('[data-coverage="onchain_transfers"]')).to_contain_text("读取状态失败")
        expect(page.locator('[data-coverage="macro_policy"]')).to_contain_text("读取状态失败")
        assert any("/onchain/" in path for path in failed) and not errors
        browser.close()
