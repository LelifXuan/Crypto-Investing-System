"""Real local schedule endpoint; chart fixtures only, no paid API or live workers."""

import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research, open_research_evidence
from test_research_readings_browser import install_capture, open_saved_reading
from test_workbench_browser_contract import BASE_URL


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_official_schedule_is_compact_frozen_replayable_and_kept_when_read_fails(
    width, height, monkeypatch
):
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            # Keep this upcoming-event scenario independent of the wall clock.
            # On the real FOMC day, "today's event" is the correct application output.
            value = datetime(2026, 10, 26, 12, tzinfo=UTC)
            return value.astimezone(tz) if tz else value.replace(tzinfo=None)

    monkeypatch.setattr("test_research_browser.datetime", FixedDateTime)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        state, errors, received = {"history_count": 700}, [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        install_research(page, state)
        install_capture(page, state)

        def calendar_route(route):
            received.append(route.request.url)
            if state.get("calendar_failed"):
                route.abort("failed")
            else:
                route.continue_()  # Real owned backend reads packaged official dates.

        page.route("**/api/v1/research/calendar?**", calendar_route)
        response = page.goto(f"{BASE_URL}/research-page", wait_until="domcontentloaded")
        assert response.status == 200 and "research" in page.url
        macro = page.locator("[data-macro-reading]")
        expect(macro).to_contain_text("下一已列事件")
        expect(macro).not_to_contain_text("交易许可")
        expect(page.locator("#research-fundingDetails-body")).to_be_hidden()
        expect(page.locator("#research-coverage-body")).to_be_hidden()
        original = macro.inner_text()
        page.get_by_role("button", name="判断留档", exact=True).click()
        page.get_by_role("button", name="保存当前判断", exact=True).click()
        open_saved_reading(page)
        expect(page.locator("[data-captured-macro]")).to_have_text(original)
        captured = state["posts"][0]
        assert captured["output"]["version"] == "research-reading-v27"
        assert captured["inputs"]["calendar"]["source_text"]
        assert datetime.fromisoformat(
            captured["inputs"]["calendar"]["as_of"]
        ) == datetime.fromisoformat(captured["inputs"]["data"]["generated_at"])
        page.get_by_role("button", name="按留档规则离线重算", exact=True).click()
        expect(page.locator("[data-reading-verification]")).to_contain_text("重算一致")
        page.get_by_role("button", name="返回当前研究", exact=True).click()
        open_research_evidence(page)
        for name in ["fundingDetails", "coverage", "reasoning"]:
            page.locator(f'[data-research-disclosure="{name}"]').click()
        expect(page.locator("[data-macro-calendar-details]")).to_contain_text("纽约日期")
        expect(page.locator("[data-macro-calendar-details]")).not_to_contain_text("时刻待核")
        expect(page.locator('[data-coverage="macro_schedule"]')).to_contain_text("已有发布")
        page.evaluate("window.scrollTo({top:0,left:0,behavior:'instant'})")
        output = Path(
            os.getenv(
                "RESEARCH_SCREENSHOT_DIR",
                "../reports/crypto-upgrade-20261019/macro-research-integration/browser",
            )
        )
        output.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(output / f"macro-{width}x{height}.png"), full_page=True)
        assert page.evaluate("scrollY===0 && document.documentElement.scrollWidth<=innerWidth")
        state["calendar_failed"] = True
        count = len(received)
        wake_reader(page)
        expect(macro).to_contain_text("上次排期")
        expect(page.locator('[data-coverage="macro_schedule"]')).to_contain_text("上次证据")
        assert len(received) > count
        expect(page.locator("#research-candle-chart")).to_be_visible()
        assert not errors
        browser.close()
