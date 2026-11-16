"""Same-window inference, independent display controls and five-source degradation."""

import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright
from test_research_browser import (
    expect_partial_vegas_trend,
    install_research,
    open_research_evidence,
)
from test_workbench_browser_contract import BASE_URL


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_retest_and_joint_window_remain_identical_when_chart_changes(width, height):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        state = {"history_count": 4800, "with_retest": True, "window_oi": (100, 120)}
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        install_research(page, state)
        with page.expect_response("**/research/observations/BTC?**") as observation_read:
            response = page.goto(f"{BASE_URL}/research-page", wait_until="domcontentloaded")
        observed = observation_read.value.json()
        assert observed["metrics"][0]["publication_attempt_id"] == "research-attempt:fixture-window"
        assert response.status == 200 and "Market Research Terminal" in page.title()
        path = page.locator('[data-research-horizon="4h"]')
        expect(path).to_have_attribute("data-structure-status", "structure_observed")
        expect(page.locator("[data-reading-regime]")).to_have_attribute(
            "data-reading-regime", "aligned_structure"
        )
        expect(page.locator(".research-funding-takeaway")).to_contain_text(
            "下行中持仓名义金额仍在扩张"
        )
        expect(page.locator(".research-funding-takeaway")).not_to_contain_text("只有当前水平")
        page.get_by_role("button", name="展开判断依据", exact=True).click()
        expect(page.locator('[data-reason="retest_long"]')).to_contain_text("突破收盘")
        expect(page.locator('[data-reason="window_oi"]')).not_to_contain_text(
            "research-attempt:fixture-window"
        )
        expect(page.locator('[data-reason="window_oi"]')).to_contain_text("20%")
        page.locator('[data-timeframe="1d"]').click()
        expect(page.locator(".research-chart-head h2")).to_have_text("BTC · 日线")
        expect(path).to_have_attribute("data-structure-status", "structure_observed")
        expect(page.locator(".research-funding-takeaway")).to_contain_text("同一 4H")
        with page.expect_response("**/chart?limit=60*") as chart_read:
            page.locator('[data-chart-limit="60"]').click()
        assert len(chart_read.value.json()["points"]) == 60
        expect(page.locator('[data-chart-limit="60"]')).to_have_attribute("aria-pressed", "true")
        expect(path).to_have_attribute("data-structure-status", "structure_observed")
        open_research_evidence(page)
        page.get_by_role("button", name="展开资金与供需原值", exact=True).click()
        expect(page.locator("#research-fundingDetails-body")).to_contain_text("100 USD")
        page.get_by_role("button", name="查看证据覆盖", exact=True).click()
        expect(page.locator('[data-coverage="price_4h"]')).to_contain_text(
            "窗口对照及复测见判断依据"
        )
        expect(page.locator('[data-coverage="oi"]')).to_contain_text("已有发布 / 事实")
        expect(page.locator('[data-coverage="oi"]')).to_contain_text("独立同窗核验")
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        assert not page.locator("vite-error-overlay,nextjs-portal").count()
        out = Path(os.getenv("RESEARCH_SCREENSHOT_DIR", "../reports/research-observations-browser"))
        out.mkdir(parents=True, exist_ok=True)
        page.evaluate("window.scrollTo({top:0,left:0,behavior:'instant'})")
        page.screenshot(path=str(out / f"observations-{width}x{height}.png"), full_page=True)
        # A fresh joint-read cutoff must recheck the supplement. Its old input is
        # retained with an explicit label when that read fails.
        state["observations_failure"] = True
        old = state["price_markets"]["SPOT"]["generated_at"]
        state["price_markets"]["SPOT"]["generated_at"] = (
            datetime.fromisoformat(old) + timedelta(seconds=1)
        ).isoformat()
        page.evaluate(
            "Object.defineProperty(document,'hidden',{configurable:true,value:true});"
            "document.dispatchEvent(new Event('visibilitychange'))"
        )
        page.evaluate(
            "Object.defineProperty(document,'hidden',{configurable:true,value:false});"
            "document.dispatchEvent(new Event('visibilitychange'))"
        )
        expect(path).to_have_attribute("data-structure-status", "last_known_structure")
        expect(path).to_contain_text("上次核验")
        expect(page.locator('[data-coverage="price_4h"]')).to_contain_text("核验读取失败")
        page.locator('[data-research-asset="ETH"]').click()
        expect(page.locator(".research-chart-head h2")).to_have_text("ETH · 日线")
        expect(page.locator("#research-context")).not_to_contain_text("fixture-window")
        assert not errors
        browser.close()


def test_five_parallel_failures_settle_without_erasing_published_price():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {"with_changes": True}
        errors = []
        install_research(page, state)
        page.on("pageerror", lambda err: errors.append(str(err)))
        for pattern in [
            "**/research/coinglass/**",
            "**/research/evidence/**",
            "**/research/snapshots/*/chart*",
            "**/research/price-changes/**",
            "**/research/observations/**",
        ]:
            page.route(pattern, lambda route: route.abort("failed"))
        page.goto(f"{BASE_URL}/research-page")
        expect(page.locator(".research-source-line")).to_contain_text("最新收盘")
        expect_partial_vegas_trend(page)
        expect(page.locator(".research-chart-empty")).to_contain_text("图表暂不可读")
        page.get_by_role("button", name="查看证据覆盖", exact=True).click()
        expect(page.locator('[data-coverage="price_4h"]')).to_contain_text("已有发布 / 事实")
        expect(page.locator('[data-coverage="price_4h"]')).to_contain_text(
            "窗口对照与复测核验读取失败"
        )
        expect(page.locator('[data-coverage="oi"]')).to_contain_text("读取状态失败")
        assert not errors
        browser.close()


def test_wrong_market_supplement_is_rejected_and_labelled():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_research(page, {"wrong_observation_market": True})
        page.goto(f"{BASE_URL}/research-page")
        page.get_by_role("button", name="查看证据覆盖", exact=True).click()
        expect(page.locator('[data-coverage="price_4h"]')).to_contain_text("核验读取失败")
        expect(page.locator(".research-source-line")).to_contain_text("最新收盘")
        browser.close()
