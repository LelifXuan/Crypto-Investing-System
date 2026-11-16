"""Compact v13 delta, frozen six-module replay and chart/market isolation.

Synthetic UI histories prove rendering; canonical capture is tested separately.
Browser plugin unavailable: use the project's owned Playwright backend.
"""

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research
from test_research_readings_browser import install_capture, open_saved_reading
from test_workbench_browser_contract import BASE_URL

from app.schemas.research_observations import (
    ResearchConditionContext,
    ResearchHistoricalConditions,
)
from app.schemas.research_price import ResearchPriceSnapshot
from app.services.research_temporal import condition_frame


def install_conditions(page, data):
    def supplement(payload):
        if payload["series"]["asset"] != "BTC":
            return payload
        product = payload["series"]["product"]
        four = ResearchPriceSnapshot.model_validate(data["price_snapshots"][payload["snapshot_id"]])
        day_raw = next(
            p["snapshot"]
            for p in data["price_markets"][product]["prices"]
            if p["series"]["asset"] == "BTC" and p["series"]["timeframe"] == "1d"
        )
        day = ResearchPriceSnapshot.model_validate(day_raw)
        end = four.analysis.event_time_ms
        prior = end - 14_400_000
        previous = condition_frame(
            four,
            data["price_histories"][four.snapshot_id],
            closed_by_ms=prior,
            basis="truncated_current_history",
        )
        daily = condition_frame(
            day,
            data["price_histories"][day.snapshot_id],
            closed_by_ms=prior,
            basis="truncated_current_history",
        )
        ctx = ResearchConditionContext(
            status="ready" if daily else "four_hour_only",
            snapshot_id=four.snapshot_id,
            input_hash=four.analysis.input_hash,
            day_snapshot_id=day.snapshot_id,
            as_of=datetime.fromisoformat(payload["as_of"]),
            from_close_ms=prior,
            to_close_ms=end,
            previous_four_hour=previous,
            previous_daily=daily,
            historical=ResearchHistoricalConditions(
                status="missing_publication",
                as_of=datetime.fromtimestamp(end // 1000, timezone.utc) - timedelta(milliseconds=1),
            ),
        ).model_dump(mode="json")
        if data.get("wrong_context_day"):
            ctx["day_snapshot_id"] = "research-price:" + "f" * 64
        payload["condition_context"] = ctx
        return payload

    data["observation_transform"] = supplement
    install_research(page, data)


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_compact_delta_six_module_replay_and_lifecycle(width, height):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        errors, observed = [], []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        page.on(
            "request",
            lambda req: (
                observed.append(parse_qs(urlsplit(req.url).query))
                if "/research/observations/" in req.url
                else None
            ),
        )
        data = {"history_count": 1000, "with_retest": True}
        install_conditions(page, data)
        install_capture(page, data)
        response = page.goto(f"{BASE_URL}/research-page", wait_until="domcontentloaded")
        assert response.status == 200
        delta = page.locator("[data-condition-change]")
        expect(delta).to_be_visible()
        expect(delta).to_contain_text("等待复测推进到本根复测")
        expect(delta).not_to_contain_text("closed-price")
        assert observed[-1]["include_context"] == ["true"]
        assert observed[-1]["day_snapshot_id"]
        page.get_by_role("button", name="展开判断依据", exact=True).click()
        reason = page.locator('[data-reason="condition_change"]')
        expect(reason).to_contain_text("按当前已知历史回算")
        expect(reason).to_contain_text("未取得完整的收盘前已知发布")
        expect(reason).not_to_contain_text("research-price:")
        expect(page.locator(".research-reading-clock")).to_contain_text("分析截止")
        page.get_by_role("button", name="判断留档", exact=True).click()
        page.get_by_role("button", name="保存当前判断", exact=True).click()
        open_saved_reading(page)
        expect(page.locator(".research-reading-capture")).to_be_visible()
        first = data["posts"][-1]["output"]["conditionChanges"]
        assert first["currentHistory"]["change"] == "advanced"
        page.get_by_role("button", name="按留档规则离线重算", exact=True).click()
        expect(page.locator("[data-reading-verification]")).to_contain_text("重算一致")
        page.locator(".research-reading-capture details summary").click()
        expect(
            page.locator('.research-reading-capture [data-reason="condition_change"]')
        ).to_be_visible()
        output = Path(os.getenv("RESEARCH_SCREENSHOT_DIR", "../reports/research-condition-v13"))
        output.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(output / f"condition-{width}x{height}.png"), full_page=True)
        page.get_by_role("button", name="返回当前研究", exact=True).click()
        page.locator('[data-chart-limit="480"]').click()
        page.locator('[data-timeframe="1d"]').click()
        expect(page.locator(".research-chart-head h2")).to_have_text("BTC · 日线")
        expect(delta).to_contain_text("等待复测推进到本根复测")
        page.get_by_role("button", name="判断留档", exact=True).click()
        with page.expect_response(
            lambda r: r.request.method == "POST" and r.url.endswith("/research/readings")
        ) as saved:
            page.get_by_role("button", name="保存当前判断", exact=True).click()
        open_saved_reading(page)
        assert saved.value.status == 201
        expect(page.locator("[data-reading-status]")).to_contain_text("已读取当时留档")
        assert len(data["posts"]) == 2
        assert data["posts"][-1]["output"]["conditionChanges"] == first
        page.get_by_role("button", name="返回当前研究", exact=True).click()
        page.locator('[data-research-asset="ETH"]').click()
        expect(page.locator(".research-chart-head h2")).to_have_text("ETH · 日线")
        expect(delta).to_have_count(0)
        page.locator('[data-research-asset="BTC"]').click()
        page.locator('[data-product="SWAP"]').click()
        expect(page.locator(".research-source-line")).to_contain_text("SWAP")
        expect(delta).to_be_visible()
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        assert not errors
        browser.close()


@pytest.mark.parametrize("unavailable", ["wrong_context_day", "observations_failure"])
def test_wrong_context_or_missing_observations_do_not_invent_a_transition(unavailable):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        data = {"history_count": 1000, "with_retest": True, unavailable: True}
        install_conditions(page, data)
        page.goto(f"{BASE_URL}/research-page", wait_until="domcontentloaded")
        expect(page.locator(".research-chart-head h2")).to_have_text("BTC · 4H")
        expect(page.locator(".research-source-line")).to_contain_text("OKX")
        expect(page.locator("[data-condition-change]")).to_have_count(0)
        expect(page.locator("#research-context")).not_to_contain_text("condition_context")
        browser.close()
