"""News dates reflect source evidence and old feeds remain visibly old."""

from datetime import UTC, datetime, timedelta

from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api


def install_news(page, state):
    page.add_init_script("localStorage.setItem('terminal.events.translate','false')")

    def route_api(route):
        url = route.request.url
        if "/market-events/supply-event-calendar" in url:
            route.fulfill(json={"items": [], "coverage": []})
        elif "/marketevents?" in url:
            route.fulfill(json={"items": [state["event"]]})
        else:
            fixture_api(route)

    page.route("**/api/v1/**", route_api)


def event(updated, published):
    return {
        "event_id": "news-1",
        "title": "A recorded news item",
        "summary": "A source item",
        "category": "news",
        "source": "Test feed",
        "ts_event": updated,
        "payload_json": {
            "source_event_time_kind": "updated",
            "source_published_at": published,
            "translation_status": "disabled",
        },
        "instrument_ids": [],
        "is_frozen": False,
    }


def test_old_publication_is_visible_even_when_update_is_recent_then_recovers(base_url, tmp_path):
    now = datetime.now(UTC)
    old = now - timedelta(days=296)
    state = {"event": event(now.isoformat(), old.isoformat())}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            install_news(page, state)
            response = page.goto(f"{base_url}/market-events-page", wait_until="domcontentloaded")
            assert response.status == 200
            expect(page.locator(".event-card strong")).to_have_text("A recorded news item")
            notice = page.locator(".events-age-notice")
            expect(notice).to_contain_text("当前可识别的最新新闻记录于")
            expected = page.evaluate(
                "value => new Intl.DateTimeFormat('zh-CN', {timeZone:'Asia/Shanghai', "
                "year:'numeric', month:'2-digit', day:'2-digit'}).format(new Date(value))",
                old.isoformat(),
            )
            expect(notice).to_contain_text(expected)
            expect(page.locator('.event-card small[title="发布时间"]')).to_have_text(expected)
            page.screenshot(path=str(tmp_path / "stale-news.png"), full_page=True)

            # Same event identity and update time, changed publication provenance.
            state["event"] = event(now.isoformat(), now.isoformat())
            wake_reader(page)
            expect(notice).to_have_count(0)
            expect(page.locator(".event-card strong")).to_have_text("A recorded news item")
            assert errors == []
        finally:
            browser.close()


def test_unverifiable_news_time_is_not_presented_as_current(base_url):
    state = {"event": event("invalid", "invalid")}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            install_news(page, state)
            page.goto(f"{base_url}/market-events-page", wait_until="domcontentloaded")
            expect(page.locator(".events-age-notice")).to_have_text("新闻记录时间暂不可核验。")
            expect(page.locator('.event-card small[title="发布时间"]')).to_have_text("-")
        finally:
            browser.close()


def test_legacy_feed_time_is_identified_as_unverified(base_url):
    legacy = event(datetime.now(UTC).isoformat(), None)
    legacy["payload_json"] = {"feed_url": "https://example.test/feed"}
    state = {"event": legacy}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            install_news(page, state)
            page.goto(f"{base_url}/market-events-page", wait_until="domcontentloaded")
            expect(page.locator(".events-age-notice")).to_have_text(
                "部分新闻的历史记录时间来源暂无法核验。"
            )
            expect(page.locator(".event-card strong")).to_have_text("A recorded news item")
        finally:
            browser.close()
