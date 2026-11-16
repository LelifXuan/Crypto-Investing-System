"""Translation visibility is local; reads and source changes keep cache identity."""

from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api, navigate_with_sidebar
from test_workbench_browser_contract import capture_workbench


def install_events(page, state):
    enabled = "false" if state.get("initial_translate") is False else "true"
    page.add_init_script(f"localStorage.setItem('terminal.events.translate','{enabled}')")

    def route_api(route):
        url = route.request.url
        if "/market-events/supply-event-calendar" in url:
            if state.get("hold_calendar"):
                state.setdefault("held", []).append(route)
            elif state.get("calendar_error"):
                route.fulfill(status=503, json={"detail": "verification unavailable"})
            else:
                route.fulfill(json=state.get("calendar", {"items": [], "coverage": []}))
        elif "/marketevents?" in url:
            state["reads"] = state.get("reads", 0) + 1
            if state.get("feed_error"):
                route.fulfill(status=503, json={"detail": "verification offline"})
                return
            translated = parse_qs(urlparse(url).query).get("translate") == ["true"]
            revision = state.get("revision", 1)
            items = []
            for index in range(state.get("count", 1)):
                payload = {
                    "translation_status": state.get("translation_status", "pending")
                    if translated
                    else "disabled"
                }
                if translated:
                    payload["translation_target_language"] = state.get("target_language", "zh-CN")
                if translated and index in state.get("completed", [0]):
                    payload.update(
                        translation_status="translated",
                        translated_title=f"市场新闻译文 {revision}-{index}",
                        translated_summary="中文摘要",
                    )
                items.append(
                    {
                        "event_id": f"event-{index}",
                        "title": f"Original market news {revision}-{index}",
                        "summary": f"Original market summary {revision}-{index}",
                        "category": "macro",
                        "source": "fixture",
                        "ts_event": "2026-10-14T00:00:00Z",
                        "payload_json": payload,
                        "instrument_ids": [],
                        "is_frozen": state.get("frozen", False),
                    }
                )
            route.fulfill(json={"items": items})
        elif "/market-events/event-0/freeze" in url:
            state["frozen"] = True
            route.fulfill(json={"status": "ok"})
        elif "/market-events/translations/refresh" in url:
            state["translation_posts"] = state.get("translation_posts", 0) + 1
            assert parse_qs(urlparse(url).query).get("force") == ["false"]
            route.fulfill(json={"status": "queued"})
        elif "/market-events/translations/status" in url:
            state["status_reads"] = state.get("status_reads", 0) + 1
            route.fulfill(json={"pending": 999, "queued": 999, "disabled": False})
        elif "/market-events/sync" in url:
            route.fulfill(json={"status": "ok"})
        else:
            fixture_api(route)

    page.route("**/api/v1/**", route_api)


@pytest.mark.parametrize("width", [2560, 390])
def test_completed_translations_toggle_without_fetch_or_translation_restart(base_url, width):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(
            viewport={"width": width, "height": 1440 if width == 2560 else 844},
            reduced_motion="reduce",
        )
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        state = {}
        install_events(page, state)
        page.goto(f"{base_url}/market-events-page", wait_until="domcontentloaded")
        expect(page.locator(".event-card strong")).to_have_text("市场新闻译文 1-0")
        before = state["reads"]
        for _ in range(6):
            page.get_by_role("button", name="关闭中文翻译", exact=True).click()
            expect(page.locator(".event-card strong")).to_have_text("Original market news 1-0")
            page.get_by_role("button", name="开启中文翻译", exact=True).click()
            expect(page.locator(".event-card strong")).to_have_text("市场新闻译文 1-0", timeout=500)
        assert state["reads"] == before
        assert state.get("translation_posts", 0) == 0
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        capture_workbench(page, f"events-translation-cache-{width}")
        # SPA remount still paints LKG even if the next feed read fails.
        navigate_with_sidebar(page, "知识百科")
        expect(page.locator(".knowledge-hero")).to_be_visible()
        state["feed_error"] = True
        page.evaluate("""async () => {
          const {invalidateCache}=await import('/static/core/api.js');
          invalidateCache('/marketevents');
        }""")
        navigate_with_sidebar(page, "市场事件")
        expect(page.locator(".event-card strong")).to_have_text("市场新闻译文 1-0", timeout=1000)
        expect(page.locator(".events-cache-notice")).to_contain_text("已保留上次数据")
        state["feed_error"] = False
        page.reload(wait_until="domcontentloaded")
        expect(page.locator(".event-card strong")).to_have_text("市场新闻译文 1-0")
        assert state.get("translation_posts", 0) == 0
        assert errors == []
        browser.close()


def test_stored_freeze_fact_survives_translation_without_management_controls(base_url):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {"frozen": True}
        install_events(page, state)
        page.goto(f"{base_url}/market-events-page", wait_until="domcontentloaded")
        expect(page.locator(".event-card")).to_have_class("event-card event-feed-item is-frozen")
        expect(page.locator(".event-freeze-btn, .event-frozen-badge")).to_have_count(0)
        page.get_by_role("button", name="关闭中文翻译", exact=True).click()
        page.get_by_role("button", name="开启中文翻译", exact=True).click()
        expect(page.locator(".event-card")).to_have_class("event-card event-feed-item is-frozen")
        expect(page.locator(".event-freeze-btn, .event-frozen-badge")).to_have_count(0)
        assert state["frozen"] is True
        browser.close()


@pytest.mark.parametrize("status", ["error", "failed"])
def test_translation_error_does_not_poll_forever(base_url, status):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {"completed": [], "translation_status": status}
        install_events(page, state)
        page.goto(f"{base_url}/market-events-page", wait_until="domcontentloaded")
        expect(page.locator(".event-card strong")).to_contain_text("Original")
        expect(page.get_by_role("button", name="重试未完成翻译", exact=True)).to_have_count(0)
        assert page.locator(".events-feed-actions #events-continue-translate").count() == 0
        expect(page.locator(".event-card")).to_contain_text("译文暂缺")
        reads = state["reads"]
        page.wait_for_timeout(3300)
        assert state["reads"] == reads
        assert state.get("status_reads", 0) == 0
        browser.close()


def test_unfinished_translations_are_recovered_automatically(base_url):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.clock.install()
        state = {"completed": [], "translation_status": "error"}
        install_events(page, state)
        page.goto(f"{base_url}/market-events-page", wait_until="domcontentloaded")
        expect(page.locator(".event-card strong")).to_contain_text("Original")
        expect(page.locator("#events-continue-translate")).to_have_count(0)
        # The original text is already visible before recovery starts. Wait
        # for the actual maintenance response rather than treating unchanged
        # text as proof that the asynchronous POST has completed.
        with page.expect_response(
            lambda response: (
                "/market-events/translations/refresh" in response.url
                and response.request.method == "POST"
            )
        ):
            page.clock.fast_forward(61000)
        expect(page.locator(".event-card strong")).to_contain_text("Original")
        assert state["translation_posts"] == 1
        page.wait_for_timeout(250)
        state.update(completed=[0], translation_status="translated")
        page.clock.fast_forward(61000)
        expect(page.locator(".event-card strong")).to_have_text("市场新闻译文 1-0")
        assert state["translation_posts"] == 1
        browser.close()


def test_first_enable_after_originals_only_reload_reads_stored_translation(base_url):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {"initial_translate": False}
        install_events(page, state)
        page.goto(f"{base_url}/market-events-page", wait_until="domcontentloaded")
        expect(page.locator(".event-card strong")).to_contain_text("Original")
        before = state["reads"]
        page.get_by_role("button", name="开启中文翻译", exact=True).click()
        expect(page.locator(".event-card strong")).to_have_text("市场新闻译文 1-0")
        assert state["reads"] == before + 1
        page.get_by_role("button", name="关闭中文翻译", exact=True).click()
        page.get_by_role("button", name="开启中文翻译", exact=True).click()
        expect(page.locator(".event-card strong")).to_have_text("市场新闻译文 1-0")
        assert state["reads"] == before + 1
        assert state.get("translation_posts", 0) == 0
        browser.close()


def test_target_language_change_invalidates_local_translation(base_url):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {}
        install_events(page, state)
        page.goto(f"{base_url}/market-events-page", wait_until="domcontentloaded")
        expect(page.locator(".event-card strong")).to_have_text("市场新闻译文 1-0")
        state.update(target_language="ja", completed=[])
        wake_reader(page)
        expect(page.locator(".event-card strong")).to_have_text("Original market news 1-0")
        assert state.get("translation_posts", 0) == 0
        browser.close()


def test_error_then_background_success_can_be_read_on_enable(base_url):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {"completed": [], "translation_status": "error"}
        install_events(page, state)
        page.goto(f"{base_url}/market-events-page", wait_until="domcontentloaded")
        expect(page.locator(".event-card strong")).to_contain_text("Original")
        state.update(completed=[0], translation_status="translated")
        page.get_by_role("button", name="关闭中文翻译", exact=True).click()
        page.get_by_role("button", name="开启中文翻译", exact=True).click()
        expect(page.locator(".event-card strong")).to_have_text("市场新闻译文 1-0")
        assert state.get("translation_posts", 0) == 0
        browser.close()


def test_partial_translations_render_while_other_jobs_remain_pending(base_url):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {"count": 3, "completed": [0]}
        install_events(page, state)
        page.goto(f"{base_url}/market-events-page", wait_until="domcontentloaded")
        expect(page.locator(".event-card")).to_have_count(3)
        state["completed"] = [0, 1]
        expect(page.locator('[data-event-id="event-1"] strong')).to_have_text(
            "市场新闻译文 1-1", timeout=5000
        )
        expect(page.locator('[data-event-id="event-2"] strong')).to_contain_text("Original")
        state["completed"] = [0, 1, 2]
        expect(page.locator('[data-event-id="event-2"] strong')).to_have_text(
            "市场新闻译文 1-2", timeout=5000
        )
        reads = state["reads"]
        page.wait_for_timeout(3300)
        assert state["reads"] == reads
        assert state.get("translation_posts", 0) == 0
        capture_workbench(page, "events-translations-incremental")
        browser.close()


def test_changed_source_does_not_reuse_previous_translation(base_url):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {}
        install_events(page, state)
        page.goto(f"{base_url}/market-events-page", wait_until="domcontentloaded")
        expect(page.locator(".event-card strong")).to_have_text("市场新闻译文 1-0")
        state.update(revision=2, completed=[])
        wake_reader(page)
        expect(page.locator(".event-card strong")).to_have_text("Original market news 2-0")
        state["completed"] = [0]
        expect(page.locator(".event-card strong")).to_have_text("市场新闻译文 2-0", timeout=5000)
        browser.close()


def test_calendar_outage_does_not_block_feed_or_erase_calendar_lkg(base_url):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {
            "hold_calendar": True,
            "calendar": {
                "items": [
                    {
                        "node_id": "unlock-1",
                        "asset": "HYPE",
                        "instrument_id": "hype-usdt-perp",
                        "node_type": "scheduled_unlock",
                        "event_at": (datetime.now(UTC) + timedelta(days=30)).isoformat(),
                        "unlock_quantity": "100",
                        "market_value": "1000",
                        "source": "fixture",
                    }
                ],
                "coverage": [],
            },
        }
        install_events(page, state)
        page.goto(f"{base_url}/market-events-page", wait_until="domcontentloaded")
        expect(page.locator(".event-card strong")).to_have_text("市场新闻译文 1-0", timeout=1500)
        assert state["held"]
        state["hold_calendar"] = False
        state["held"][0].fulfill(json=state["calendar"])
        page.locator(".supply-calendar-toggle").click()
        expect(page.locator(".supply-calendar-node")).to_have_count(1)
        state["calendar_error"] = True
        wake_reader(page)
        expect(page.locator("#events-supply-calendar")).to_contain_text("已保留上次数据")
        expect(page.locator(".supply-calendar-node")).to_have_count(1)
        expect(page.locator(".event-card strong")).to_have_text("市场新闻译文 1-0")
        capture_workbench(page, "events-calendar-lkg-outage")
        browser.close()
