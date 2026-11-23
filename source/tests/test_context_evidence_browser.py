"""Current macro/news visibility, independent failures, LKG and job lifecycle."""

import os
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api


def macro(value="4.5", job=None):
    return {
        "freshness_state": "stale",
        "refresh_task_key": job,
        "layers": [
            {
                "layer_key": "rates_policy",
                "indicators": [
                    {
                        "indicator_key": f"rate_{i}",
                        "label": f"有效利率 {i}",
                        "value_num": value if i else "0",
                        "unit": "%",
                        "status": "stale",
                        "source_provider": "fred",
                        "observation_ts": "2026-11-18T00:00:00",
                    }
                    for i in range(8)
                ],
            },
            {
                "layer_key": "inflation",
                "indicators": [
                    {
                        "indicator_key": "cpi",
                        "label": "CPI同比",
                        "value_num": "2.7",
                        "unit": "%",
                        "status": "ok",
                    }
                ],
            },
            {
                "layer_key": "cross_asset_confirmation",
                "indicators": [
                    {
                        "indicator_key": "vix",
                        "label": "VIX",
                        "value_num": "19.25",
                        "unit": "",
                        "status": "ok",
                    }
                ],
            },
        ],
    }


def install(page, state):
    def respond(route):
        url = route.request.url
        key = (
            "macro"
            if "/monitoring/macro-overview" in url
            else "news"
            if "/marketevents" in url
            else "context"
            if "/trading-workspace/context" in url
            else None
        )
        if "/precompute/tasks/" in url:
            state["polls"] = state.get("polls", 0) + 1
            if state.get("complete"):
                state["macro"] = macro("4.75", "tracked-macro-job")
            route.fulfill(json={"status": "completed" if state.get("complete") else "queued"})
        elif key and key in state.get("fail", set()):
            route.fulfill(status=503, json={"detail": "source unavailable"})
        elif key == "macro":
            route.fulfill(json=state.get("macro", macro()))
        elif key == "news":
            route.fulfill(
                json={
                    "items": [
                        {
                            "event_id": "news1",
                            "title": "BTC市场报道",
                            "source": "The Block",
                            "ts_event": "2026-11-19T06:00:00Z",
                            "payload_json": {
                                "translated_title": "市场最新动态 <script>alert(1)</script>",
                                "url": "javascript:alert(1)",
                            },
                        }
                    ]
                }
            )
        elif key == "context":
            route.fulfill(
                json={
                    "availability": "missing",
                    "environment": {"groups": []},
                    "event_timeline": {
                        "summary_events": [
                            {
                                "display_title": "联储会议",
                                "event_time": "2026-11-20T18:00:00Z",
                                "timing": "upcoming",
                                "publisher": "Federal Reserve",
                            }
                        ]
                    },
                }
            )
        else:
            fixture_api(route)

    page.route("**/api/v1/**", respond)


def capture(page, name):
    folder = Path(os.getenv("WORKBENCH_SCREENSHOT_DIR", "reports/context-browser"))
    folder.mkdir(parents=True, exist_ok=True)
    for item in page.locator("details").all():
        item.evaluate("el=>el.open=true")
    page.screenshot(path=str(folder / f"{name}.png"), full_page=True)


@pytest.mark.parametrize(
    "failed", [set(), {"macro"}, {"context"}, {"news"}, {"macro", "context", "news"}]
)
def test_independent_sources_show_values_or_specific_failures(base_url, failed):
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chromium")
        page = browser.new_page(
            viewport={"width": 2560, "height": 1440}, timezone_id="Asia/Shanghai"
        )
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        state = {"fail": failed}
        install(page, state)
        assert page.goto(base_url + "/context").status == 200
        expect(page.locator("[data-mc-retry]")).to_be_visible()
        for key in ["macro", "context", "news"]:
            expect(page.locator(f'[data-mc-source="{key}"]')).to_contain_text(
                "读取失败" if key in failed else "已读取"
            )
        if "macro" not in failed:
            expect(page.locator('[data-observation="rate_0"] .mc-val')).to_have_text("0 %")
            expect(page.locator('[data-observation="rate_0"] time')).to_have_text("2026-11-18")
        if "news" not in failed:
            expect(page.locator(".mc-news")).to_contain_text("市场最新动态")
            assert page.locator(".mc-news script, .mc-news a").count() == 0
        if not failed:
            page.locator("details summary").click()
            state["fail"] = {"macro", "context", "news"}
            page.locator("[data-mc-retry]").click()
            expect(page.locator('[data-mc-source="macro"]')).to_contain_text("读取失败")
            expect(page.locator('[data-observation="rate_0"]')).to_be_visible()
            assert page.locator("details").evaluate("el=>el.open")
            state["fail"] = set()
            state["macro"] = {"layers": [], "status": "unavailable"}
            page.locator("[data-mc-retry]").click()
            expect(page.locator('[data-mc-source="macro"]')).to_contain_text("读取失败")
            expect(page.locator('[data-observation="rate_0"]')).to_be_visible()
            capture(page, "current-observations-lkg")
            page.set_viewport_size({"width": 720, "height": 1000})
            assert not page.evaluate("document.documentElement.scrollWidth > innerWidth + 1")
            capture(page, "narrow-observations")
        assert not errors
        browser.close()


def test_tracked_macro_completion_rereads_and_navigation_cancels_poll(base_url):
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chromium")
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {"macro": macro(job="tracked-macro-job"), "complete": True}
        install(page, state)
        page.goto(base_url + "/context")
        expect(page.locator('[data-observation="rate_1"] .mc-val')).to_have_text(
            "4.75 %", timeout=15000
        )
        state["complete"] = False
        state["macro"] = macro(job="running-macro-job")
        page.locator("[data-mc-retry]").click()
        expect(page.locator('[data-observation="rate_1"] .mc-val')).to_have_text("4.5 %")
        # Let an active queued task poll once before leaving; completion above
        # has no timer left and alone would not prove cancellation.
        page.wait_for_timeout(1800)
        assert state.get("polls", 0) >= 2
        page.locator('[data-shell-action="toggle-tools"]').click()
        page.locator('[data-page-link="knowledge-base"]').click()
        page.wait_for_url("**/knowledge-page")
        polls = state.get("polls", 0)
        page.wait_for_timeout(1800)
        assert state.get("polls", 0) == polls
        assert page.locator(".mc-root").count() == 0
        browser.close()
