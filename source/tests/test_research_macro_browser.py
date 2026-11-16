"""Explicit synthetic forecast/UI cases; real public source acceptance is separate."""

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from automatic_read_support import wake_reader
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import expect, sync_playwright
from retained_research_components import install_retained_components
from test_research_browser import install_research, open_research_evidence
from test_research_macro_parser import HTML, RSS, synthetic_row
from test_research_readings_browser import install_capture, open_saved_reading
from test_workbench_browser_contract import BASE_URL

from app.integrations.macro_public_parser import forecasts, latest_statement, policy_fact
from app.repositories.research_macro import forecast_identity
from app.repositories.research_repository import fact_identity
from app.schemas.research import EvidenceRecord
from app.schemas.research_macro import MacroForecastRecord, MacroSourceView, ResearchMacroView


def macro_view(cutoff, empty=False):
    at = datetime.fromisoformat(cutoff.replace("Z", "+00:00"))
    seen = at - timedelta(seconds=1)
    fact, _ = policy_fact(HTML, latest_statement(RSS, received_at=seen), received_at=seen)
    date = (at + timedelta(days=1)).replace(hour=12, minute=30, second=0, microsecond=0)
    row = {**synthetic_row(), "date": date.isoformat()}
    forecast, _ = forecasts(json.dumps([row]).encode(), received_at=seen)[0]
    return ResearchMacroView(
        as_of=at,
        sources=[
            MacroSourceView(
                source="fed_policy",
                status="ready",
                facts=[EvidenceRecord(fact_id=fact_identity(fact), recorded_at=seen, fact=fact)],
                checked_at=at,
                published_at=at,
                publication_attempt_id="research-attempt:macro-policy-fixture",
            ),
            MacroSourceView(
                source="ff_forecasts",
                status="ready",
                forecasts=[]
                if empty
                else [
                    MacroForecastRecord(
                        forecast_id=forecast_identity(forecast), recorded_at=seen, forecast=forecast
                    )
                ],
                checked_at=at,
                published_at=at,
                publication_attempt_id="research-attempt:macro-forecast-fixture",
                reported_feed_rows=86,
            ),
        ],
    ).model_dump(mode="json")


def install_macro(page, state):
    def handle(route):
        state.setdefault("macro_requests", []).append(route.request.url)
        if route.request.method == "POST":
            route.fulfill(json={"jobs": []})
        elif state.get("macro_failure"):
            route.abort("failed")
        elif state.get("macro_malformed"):
            route.fulfill(json={"sources": {}})
        else:
            cutoff = parse_qs(urlsplit(route.request.url).query).get(
                "as_of", [datetime.now(UTC).isoformat()]
            )[0]
            route.fulfill(json=macro_view(cutoff, state.get("macro_empty", False)))

    def verify(route):
        state["macro_verifications"] = state.get("macro_verifications", 0) + 1
        route.fulfill(json={"matched": True, "network_used": False})

    page.route("**/api/v1/research/macro-context**", handle)
    page.route("**/api/v1/research/macro-attempts/**", verify)


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_policy_and_forecast_context_is_folded_scoped_saved_and_replayed(width, height):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        state, errors = {"history_count": 700}, []
        page.on("pageerror", lambda error: errors.append(str(error)))
        install_retained_components(page)
        install_research(page, state)
        install_capture(page, state)
        install_macro(page, state)
        response = page.goto(BASE_URL + "/research-page", wait_until="domcontentloaded")
        assert response.status == 200
        expect(page.locator("[data-macro-context-reading]")).to_have_count(0)
        expect(page.locator("#research-fundingDetails-body")).to_be_hidden()
        open_research_evidence(page)
        page.locator('[data-research-disclosure="fundingDetails"]').click()
        expect(page.locator("[data-macro-context-details]")).to_contain_text("排期前观测")
        page.get_by_role("button", name="核验政策原文", exact=True).click()
        expect(page.locator("[data-macro-verification]")).to_contain_text("重算一致")
        page.get_by_role("button", name="核验预期原文", exact=True).click()
        expect(page.locator("[data-macro-verification]")).to_contain_text("重算一致")
        assert state["macro_verifications"] == 2
        page.get_by_role("button", name="判断留档", exact=True).click()
        page.get_by_role("button", name="保存当前判断", exact=True).click()
        open_saved_reading(page)
        expect(page.locator(".research-reading-capture")).to_be_visible()
        body = state["posts"][0]
        assert body["output"]["version"] == "research-reading-v27"
        assert body["inputs"]["macroContext"]["scope"] == "GLOBAL"
        assert body["output"]["macroContextTakeaway"] == ""
        assert body["output"]["macroReleases"]["status"] == "unknown"
        page.get_by_role("button", name="按留档规则离线重算", exact=True).click()
        expect(page.locator("[data-reading-verification]")).to_contain_text("重算一致")
        page.get_by_role("button", name="返回当前研究", exact=True).click()
        page.get_by_role("button", name="查看证据覆盖", exact=True).click()
        expect(page.locator('[data-coverage="macro_policy"]')).to_contain_text("已有发布")
        expect(page.locator('[data-coverage="macro_forecast"]')).to_contain_text("缺少观测")
        page.evaluate("window.scrollTo({top:0,left:0,behavior:'instant'})")
        output = Path(
            os.getenv(
                "RESEARCH_SCREENSHOT_DIR",
                "../reports/crypto-upgrade-20261019/macro-release-integration/browser",
            )
        )
        output.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(output / f"macro-{width}x{height}.png"), full_page=True)
        assert page.evaluate("scrollY===0 && document.documentElement.scrollWidth<=innerWidth")
        state["macro_failure"] = True
        wake_reader(page)
        expect(page.locator('[data-coverage="macro_policy"]')).to_contain_text("上次证据")
        state.update(macro_failure=False, macro_malformed=True)
        page.locator('[data-product="SWAP"]').click()
        expect(page.locator('[data-coverage="macro_policy"]')).to_contain_text("上次证据")
        state.update(macro_malformed=False, macro_empty=True)
        page.locator('[data-research-asset="HYPE"]').click()
        expect(page.locator("[data-macro-context-reading]")).to_have_count(0)
        expect(page.locator("[data-macro-context-details]")).to_contain_text("未含目标预期")
        expect(page.locator('[data-coverage="macro_forecast"]')).to_contain_text("缺少观测")
        assert not errors
        browser.close()


def test_closing_switching_and_spa_exit_abort_verification_and_ignore_late_success():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state, held, failures, errors = {"history_count": 700}, [], [], []
        install_retained_components(page)
        install_research(page, state)
        install_macro(page, state)
        page.route("**/research/macro-attempts/**", lambda route: held.append(route))
        page.on("requestfailed", lambda request: failures.append(request.url))
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(BASE_URL + "/research-page", wait_until="domcontentloaded")
        open_research_evidence(page)
        expect(page.locator('[data-research-disclosure="fundingDetails"]')).to_be_visible()
        page.locator('[data-research-disclosure="fundingDetails"]').click()
        page.get_by_role("button", name="核验政策原文", exact=True).click()
        expect(page.locator("[data-macro-verification]")).to_contain_text("正在离线核验")
        open_research_evidence(page)
        page.locator('[data-research-disclosure="fundingDetails"]').click()
        expect(page.locator("#research-fundingDetails-body")).to_be_hidden()
        try:
            held[0].fulfill(json={"matched": True})
        except PlaywrightError:
            pass  # Chromium may already have discarded it.
        open_research_evidence(page)
        page.locator('[data-research-disclosure="fundingDetails"]').click()
        expect(page.locator("[data-macro-verification]")).to_have_text("")
        page.get_by_role("button", name="核验预期原文", exact=True).click()
        expect(page.locator("[data-macro-verification]")).to_contain_text("正在离线核验")
        page.locator('[data-research-asset="ETH"]').click()
        expect(page.locator("[data-macro-verification]")).to_have_text("")
        expect(page.get_by_role("button", name="核验预期原文", exact=True)).to_be_enabled()
        page.get_by_role("button", name="核验政策原文", exact=True).click()
        expect(page.locator("[data-macro-verification]")).to_contain_text("正在离线核验")
        page.get_by_role("button", name="展开配置与参考", exact=True).click()
        page.get_by_role("link", name="知识百科", exact=True).click()
        page.wait_for_url("**/knowledge-page")
        expect(page.locator(".knowledge-workspace")).to_be_visible()
        assert sum("/macro-attempts/" in url for url in failures) == 3
        assert len(held) == 3 and not errors
        browser.close()
