"""Liquidity context remains compact, scoped, cancellable and captured in v4."""

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from retained_research_components import install_retained_components
from test_research_browser import install_research, open_research_evidence
from test_research_liquidity import book, specification, trades
from test_research_readings_browser import install_capture, open_saved_reading
from test_workbench_browser_contract import BASE_URL

from app.repositories.research_repository import fact_identity
from app.schemas.research import EvidenceRecord
from app.schemas.research_liquidity import (
    LiquidityLevelObservation,
    LiquidityMarket,
    LiquidityPersistence,
    LiquiditySourceView,
    ResearchLiquidityView,
)
from app.services.research_liquidity_parser import liquidity_fact, parse_instrument, parse_liquidity


def liquidity_view(asset, product, cutoff):
    at = datetime.fromisoformat(cutoff.replace("Z", "+00:00"))
    market = LiquidityMarket(asset=asset, product=product)
    spec = parse_instrument(market, [specification(market)])
    observations = []
    for seconds in [10, 40, 70]:
        when = at - timedelta(seconds=seconds)
        fact = liquidity_fact(
            parse_liquidity(spec, "book", book(when), received_at=when), received_at=when
        )
        observations.append(
            EvidenceRecord(fact_id=fact_identity(fact), recorded_at=when, fact=fact)
        )
    when = at - timedelta(seconds=10)
    fact = liquidity_fact(
        parse_liquidity(spec, "trades", trades(market, when), received_at=when), received_at=when
    )
    tape = EvidenceRecord(fact_id=fact_identity(fact), recorded_at=when, fact=fact)
    current = observations[0]
    sampled = LiquidityPersistence(
        status="observed_samples",
        calculated_at=at,
        observations=observations,
        sample_fact_ids=[record.fact_id for record in observations],
        sample_count=3,
        first_event_at=observations[-1].fact.event_time,
        last_event_at=current.fact.event_time,
        levels=[
            LiquidityLevelObservation(
                side=side,
                price=current.fact.values[f"large_{side}_price"],
                quote_amount_usdt=current.fact.values[f"large_{side}_quote_usdt"],
                comparable_samples=3,
                visible_samples=3,
            )
            for side in ["bid", "ask"]
        ],
    )
    return ResearchLiquidityView(
        asset=asset,
        product=product,
        instrument_id=market.instrument,
        as_of=at,
        sources=[
            LiquiditySourceView(
                kind=kind,
                status="ready",
                record=record,
                checked_at=when,
                attempt_id=f"fixture-{asset}-{product}-{kind}",
            )
            for kind, record in [("book", current), ("trades", tape)]
        ],
        persistence=sampled,
    ).model_dump(mode="json")


def install_liquidity(page, state):
    def handle(route):
        state.setdefault("liquidity_requests", []).append(route.request.url)
        query = parse_qs(urlsplit(route.request.url).query)
        asset = urlsplit(route.request.url).path.split("/liquidity/")[1].split("/")[0]
        product = query.get("product", ["SPOT"])[0]
        cutoff = query.get("as_of", [datetime.now(UTC).isoformat()])[0]
        if state.get("liquidity_failure"):
            route.abort("failed")
            return
        route.fulfill(json=liquidity_view(asset, product, cutoff))

    def verify(route):
        if state.get("hold_liquidity_verify"):
            state["held_liquidity_verify"] = route
            return
        route.fulfill(json={"matched": True, "network_used": False})

    page.route("**/api/v1/research/liquidity/**", handle)
    page.route("**/api/v1/research/liquidity-attempts/**", verify)


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_liquidity_context_details_capture_replay_and_market_isolation(width, height):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        state = {"with_fib": True}
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        install_retained_components(page)
        install_research(page, state)
        install_liquidity(page, state)
        install_capture(page, state)
        page.goto(f"{BASE_URL}/research-page")
        expect(page.locator("[data-liquidity-reading]")).to_contain_text("采样")
        open_research_evidence(page)
        page.locator('[data-research-disclosure="fundingDetails"]').click()
        details = page.locator("#research-fundingDetails-body")
        expect(details).to_contain_text("3 次样本覆盖该价，3 次可见")
        expect(details).to_contain_text("完整 4H 成交")
        page.get_by_role("button", name="核验盘口原文", exact=True).click()
        expect(page.locator("[data-liquidity-verification]")).to_contain_text("重算一致")
        page.get_by_role("button", name="判断留档", exact=True).click()
        page.get_by_role("button", name="保存当前判断", exact=True).click()
        open_saved_reading(page)
        expect(page.locator(".research-reading-capture")).to_be_visible()
        assert state["posts"][0]["output"]["version"] == "research-reading-v27"
        assert state["posts"][0]["inputs"]["liquidity"]["product"] == "SPOT"
        assert any(
            row["id"] == "liquidity_structure" for row in state["posts"][0]["output"]["reasons"]
        )
        page.get_by_role("button", name="按留档规则离线重算", exact=True).click()
        expect(page.locator("[data-reading-verification]")).to_contain_text("重算一致")
        page.evaluate("window.scrollTo({top:0,left:0,behavior:'instant'})")
        assert page.evaluate("scrollY") == 0
        output = Path(
            os.getenv(
                "RESEARCH_SCREENSHOT_DIR",
                "../reports/crypto-upgrade-20261019/liquidity-integration/browser",
            )
        )
        output.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(output / f"liquidity-{width}x{height}.png"), full_page=True)
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        page.locator('[data-product="SWAP"]').click()
        expect(page.locator("#research-fundingDetails-body")).to_contain_text("OKX SWAP")
        page.locator('[data-research-asset="ETH"]').click()
        expect(page.locator("#research-fundingDetails-body")).to_contain_text("OKX SWAP")
        assert not errors
        browser.close()


def test_closing_raw_details_cancels_verification_and_does_not_lock_new_context():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {"with_fib": True, "hold_liquidity_verify": True}
        install_retained_components(page)
        install_research(page, state)
        install_liquidity(page, state)
        page.goto(f"{BASE_URL}/research-page")
        open_research_evidence(page)
        expect(page.locator("[data-liquidity-reading]")).to_be_visible()
        page.locator('[data-research-disclosure="fundingDetails"]').click()
        page.get_by_role("button", name="核验盘口原文", exact=True).click()
        expect(page.get_by_role("button", name="核验盘口原文", exact=True)).to_be_disabled()
        open_research_evidence(page)
        page.locator('[data-research-disclosure="fundingDetails"]').click()
        open_research_evidence(page)
        page.locator('[data-research-disclosure="fundingDetails"]').click()
        expect(page.get_by_role("button", name="核验盘口原文", exact=True)).to_be_enabled()
        # Closing the outer card must cancel the same held verification too.
        page.get_by_role("button", name="核验盘口原文", exact=True).click()
        expect(page.get_by_role("button", name="核验盘口原文", exact=True)).to_be_disabled()
        page.locator('[data-research-disclosure="evidencePanel"]').click()
        expect(page.locator("#research-evidencePanel-body")).to_be_hidden()
        open_research_evidence(page)
        expect(page.get_by_role("button", name="核验盘口原文", exact=True)).to_be_enabled()
        state["hold_liquidity_verify"] = False
        page.locator('[data-product="SWAP"]').click()
        expect(page.locator("#research-fundingDetails-body")).to_contain_text("OKX SWAP")
        page.get_by_role("button", name="核验成交原文", exact=True).click()
        expect(page.locator("[data-liquidity-verification]")).to_contain_text("重算一致")
        browser.close()
