"""Current macro/news visibility, independent failures, freshness and job lifecycle."""

import os
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api


def macro(value="4.5", job=None):
    return {
        "freshness_state": "stale" if job else "fresh",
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
                        "status": "ok",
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
            if state.get("complete") and not state.get("unchanged"):
                state["macro"] = macro("4.75")
            route.fulfill(json={"status": "completed" if state.get("complete") else "queued"})
        elif key and key in state.get("fail", set()):
            route.fulfill(status=503, json={"detail": "source unavailable"})
        elif key == "macro":
            route.fulfill(json=state.get("macro", macro()))
        elif key == "news":
            if "news" in state:
                route.fulfill(json={"items": state["news"]})
                return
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
    page.screenshot(path=str(folder / f"{name}.png"), full_page=True)


@pytest.mark.parametrize("total", [5, 18])
def test_calendar_uses_news_height_and_keeps_full_schedule(base_url, total):
    events = [
        {"display_title": f"经济数据 {i}", "timing": "upcoming", "publisher": "BLS"}
        for i in range(total)
    ]
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chromium")
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install(page, {})
        page.route(
            "**/trading-workspace/context?**",
            lambda route: route.fulfill(json={"event_timeline": {"all_events": events}}),
        )
        page.goto(base_url + "/context")
        rows = page.locator(".mc-timeline-window li")
        expect(rows).to_have_count(total)
        news = page.locator(".mc-news:has(.mc-news-window)")
        expect(news).to_be_visible()
        calendar = page.locator(".mc-timeline")
        assert abs(calendar.bounding_box()["height"] - news.bounding_box()["height"]) < 1
        window = page.locator(".mc-timeline-window")
        if total == 5:
            assert (
                abs(
                    rows.last.bounding_box()["y"]
                    + rows.last.bounding_box()["height"]
                    - window.bounding_box()["y"]
                    - window.bounding_box()["height"]
                )
                < 2
            )
        else:
            window.evaluate("el => el.scrollTop = el.scrollHeight")
            assert window.evaluate("el => el.scrollTop") > 0
            expect(rows.last).to_be_in_viewport()
        capture(page, f"calendar-{total}-events")
        browser.close()


def test_macro_readings_round_and_use_published_impact(base_url):
    overview = macro()
    rows = overview["layers"][0]["indicators"]
    cases = [
        (0, "3.7377", "3.74", "neutral", "--neutral-chip-ink"),
        (1, "4.851", "4.85", "bearish", "--bearish-chip-ink"),
        (2, "-0.004", "0", "bullish", "--bullish-chip-ink"),
        (6, "12345.5000", "12,345.5", "bullish", "--bullish-chip-ink"),
        (7, "100.00", "100", "unscored", "--ink"),
    ]
    for idx, raw, _, tone, _ in cases:
        rows[idx].update(value_num=raw, is_scored=tone != "unscored", direction=tone)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chromium")
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install(page, {"macro": overview})
        page.goto(base_url + "/context")
        for idx, raw, display, tone, token in cases:
            if idx == 6:
                page.locator('button[data-mc-fold="liquidity_rates"]').click()
            row = page.locator(f'[data-observation="rate_{idx}"]')
            value = row.locator(".mc-val")
            label = row.locator(".mc-impact-label")
            if tone == "unscored":
                expect(label).to_have_count(0)
            else:
                expect(label).to_be_visible()
                labels = {"bullish": "偏多", "bearish": "偏空", "neutral": "中性"}
                expect(label).to_have_text(labels[tone])
                contrast = label.evaluate(
                    """el => {
                        const luminance = rgb => {
                            const linear = rgb.match(/[0-9.]+/g).slice(0, 3).map(Number)
                                .map(c => c / 255)
                                .map(c => c <= .04045 ? c / 12.92 : ((c + .055) / 1.055) ** 2.4);
                            return linear[0] * .2126 + linear[1] * .7152 + linear[2] * .0722;
                        };
                        const style = getComputedStyle(el);
                        const a = luminance(style.color), b = luminance(style.backgroundColor);
                        return (Math.max(a, b) + .05) / (Math.min(a, b) + .05);
                    }"""
                )
                assert contrast >= 4.5
            expect(value).to_have_text(f"{display} %")
            expect(value).to_have_attribute("value", raw)
            expect(value).to_have_attribute("data-impact", tone)
            assert value.evaluate(
                """(el, token) => {
                    const probe = document.createElement('span');
                    probe.style.color = 'var(' + token + ')';
                    el.append(probe);
                    const matches = getComputedStyle(el).color === getComputedStyle(probe).color;
                    probe.remove();
                    return matches;
                }""",
                token,
            )
        browser.close()


@pytest.mark.parametrize("availability", ["available", "downloadable", "gesture", "unavailable"])
def test_news_translation_fallback_and_scroll(base_url, availability):
    news = [
        {
            "event_id": f"fixture-news-{i}",
            "title": f"Market report {i}",
            "summary": "Bitcoin markets and trading volumes. " * 8,
            "source": "NewsBTC",
            "ts_event": "2026-11-19T06:00:00Z",
            "payload_json": {
                "url": f"https://example.com/news/{i}",
                "translation_status": "error",
                "translation_error": "mymemory_daily_quota_exhausted",
            },
        }
        for i in range(12)
    ]
    news[0]["payload_json"] = {"translated_title": "已发布中文", "translated_summary": "已发布摘要"}
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chromium")
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        model_state = "downloadable" if availability == "gesture" else availability
        page.add_init_script(
            "window.addEventListener('click', "
            "e=>{if(e.isTrusted) window.translationGesture=true},true);"
            "window.translationCalls=[]; window.Translator = {"
            f"availability: async()=>'{model_state}',"
            "create: async()=>{"
            + (
                "if (!window.translationGesture || !navigator.userActivation.isActive) "
                "throw new DOMException('', 'NotAllowedError');"
                if availability == "gesture"
                else ""
            )
            + "return {translate: async text=>{window.translationCalls.push(text);"
            "return '本地译文 '+text.slice(-3)}, destroy(){}}}}"
        )
        install(page, {"news": news})
        page.goto(base_url + "/context")
        panel = page.get_by_role("region", name="市场动态")
        folds = panel.locator("li > details[data-mc-news-id]")
        expect(folds).to_have_count(len(news))
        expect(panel.locator("details[open]")).to_have_count(0)
        expect(panel.locator("h4").first).to_have_text("已发布中文")
        # Use the detail link as a stable identity across translation and feed reordering.
        href = news[-1]["payload_json"]["url"]
        story = folds.filter(has=page.locator(f'a[href="{href}"]'))
        summary = story.locator(":scope > summary")
        article = story.locator("p")
        link = story.locator(f'a[href="{href}"]')
        expect(article).to_be_hidden()
        expect(link).to_be_hidden()
        expect(summary.locator("a")).to_have_count(0)
        if availability == "gesture":
            expect(page.get_by_role("button", name="继续翻译")).to_be_visible()
        summary.locator("h4").click()
        expect(story).to_have_js_property("open", True)
        expect(article).to_be_visible()
        expect(story.locator("footer")).to_contain_text("NewsBTC")
        expect(story.locator("footer")).to_contain_text("2026-11-19 06:00 UTC")
        expect(link).to_be_visible()
        expect(link).to_have_attribute("target", "_blank")
        assert page.url.endswith("/context") and len(page.context.pages) == 1
        expect(page.locator(".mc-drawer")).to_be_hidden()
        if availability == "unavailable":
            expect(page.locator(".mc-news-status")).to_contain_text("翻译服务免费额度已用尽")
            expect(summary.locator("h4")).to_have_text(news[-1]["title"])
            expect(article).to_have_text(news[-1]["summary"].strip())
        else:
            expect(summary.locator("h4")).to_contain_text("本地译文")
            expect(article).to_contain_text("本地译文")
            assert "Market report 0" not in page.evaluate("window.translationCalls")
        expect(story).to_have_js_property("open", True)
        assert panel.evaluate("el => el.scrollHeight > el.clientHeight && el.clientHeight < 520")
        panel.focus()
        page.keyboard.press("End")
        page.wait_for_function("document.querySelector('.mc-news-window').scrollTop > 0")
        # Swap adjacent stories while retaining the one being read in the scroll window.
        news[-1], news[-2] = news[-2], news[-1]
        page.locator("[data-mc-retry]").click()
        expect(page.locator("[data-mc-retry]")).to_be_enabled()
        expect(folds.nth(len(news) - 2).locator("a")).to_have_attribute("href", href)
        expect(panel.locator("details[open]")).to_have_count(1)
        expect(story).to_have_js_property("open", True)
        assert panel.evaluate("el => el.scrollTop > 0")
        summary.press("Enter")
        expect(story).to_have_js_property("open", False)
        expect(link).to_be_hidden()
        browser.close()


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
        expect(page.locator("[data-mc-retry]")).to_be_enabled()
        for key in ["macro", "context", "news"]:
            expect(page.locator(f'[data-mc-source="{key}"]')).to_contain_text(
                "暂不可用" if key in failed else "已读取"
            )
        if "macro" not in failed:
            expect(page.locator('[data-observation="rate_0"] .mc-val')).to_have_text("0 %")
            expect(page.locator('[data-observation="rate_0"] time')).to_have_text("2026-11-18")
        if "news" not in failed:
            expect(page.locator(".mc-news")).to_contain_text("市场最新动态")
            assert page.locator(".mc-news script, .mc-news a").count() == 0
        if not failed:
            state["fail"] = {"macro", "context", "news"}
            page.locator("[data-mc-retry]").click()
            expect(page.locator('[data-mc-source="macro"]')).to_contain_text("暂不可用")
            expect(page.locator("[data-observation]")).to_have_count(0)
            expect(page.locator(".mc-pending")).to_have_count(0)
            state["fail"] = set()
            state["macro"] = {"layers": [], "status": "unavailable"}
            page.locator("[data-mc-retry]").click()
            expect(page.locator('[data-mc-source="macro"]')).to_contain_text("暂不可用")
            expect(page.locator("[data-observation]")).to_have_count(0)
            expect(page.locator(".mc-pending")).to_have_count(0)
            capture(page, "macro-unavailable")
            state["macro"] = macro("5.25")
            expect(page.locator('[data-observation="rate_1"] .mc-val')).to_have_text(
                "5.25 %", timeout=12000
            )
            page.locator(".mc-root").evaluate("el => el.style.width = '720px'")
            assert page.locator(".mc-root").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        assert not errors
        browser.close()


def test_macro_drawer_keeps_cards_compact_and_returns_focus(base_url):
    overview = macro()
    rows = overview["layers"][0]["indicators"]
    rows.extend(dict(rows[1], indicator_key=f"rate_{i}", label=f"利率 {i}") for i in range(8, 80))
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chromium")
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        cdp = page.context.new_cdp_session(page)
        cdp.send(
            "Emulation.setEmulatedMedia",
            {"features": [{"name": "prefers-reduced-transparency", "value": "no-preference"}]},
        )
        install(page, {"macro": overview})
        page.goto(base_url + "/context")
        card = page.locator('[data-mc-group="liquidity_rates"]')
        trigger = card.locator("button[data-mc-fold]")
        expect(trigger).to_be_visible()
        expect(card.locator("[data-observation]")).to_have_count(6)
        card_height = card.bounding_box()["height"]
        heights = [
            page.locator(".mc-observations .mc-group").nth(index).bounding_box()["height"]
            for index in range(3)
        ]
        assert max(heights) - min(heights) < 1
        dialog = page.locator("dialog.mc-drawer")
        trigger.press("Enter")
        expect(dialog).to_be_visible()
        assert dialog.evaluate("el => el.matches(':modal')")
        expect(dialog).to_have_css("backdrop-filter", "blur(20px)")
        expect(dialog.locator("[data-observation]")).to_have_count(74)
        expect(dialog.locator("[data-observation]").first).to_have_attribute(
            "data-observation", "rate_6"
        )
        assert card.bounding_box()["height"] == card_height
        body = dialog.locator(".mc-drawer-body")
        body.evaluate("el => el.scrollTop = el.scrollHeight")
        assert body.evaluate("el => el.scrollTop") > 0
        expect(dialog.locator('[data-observation="rate_79"]')).to_be_in_viewport()
        capture(page, "macro-observation-drawer")
        page.keyboard.press("Escape")
        expect(dialog).to_be_hidden()
        expect(trigger).to_be_focused()
        trigger.click()
        dialog.locator("[data-mc-drawer-close]").click()
        expect(trigger).to_be_focused()
        trigger.click()
        page.mouse.click(4, 4)
        expect(dialog).to_be_hidden()
        expect(trigger).to_be_focused()
        browser.close()


def test_tracked_macro_completion_rereads_and_navigation_cancels_poll(base_url):
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chromium")
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {
            "macro": macro(job="tracked-macro-job"),
            "complete": False,
            "news": [
                {
                    "event_id": "release",
                    "title": "市场观察",
                    "source": "示例",
                    "ts_event": "2026-11-19T06:00:00Z",
                    "payload_json": {"translated_title": "市场观察"},
                }
            ],
        }
        install(page, state)
        page.goto(base_url + "/context")
        skeleton = page.locator(".mc-observations .mc-pending")
        expect(skeleton).to_have_count(3)
        expect(page.locator("[data-observation]")).to_have_count(0)
        expect(page.locator(".mc-news-window")).to_be_visible()
        expect(page.locator(".mc-timeline-window")).to_be_visible()
        expect(skeleton.first.locator("div")).to_have_css("animation-name", "skeletonShimmer")
        capture(page, "macro-updating")
        state["complete"] = True
        trigger = page.locator('button[data-mc-fold="liquidity_rates"]')
        trigger.click()
        drawer_value = page.locator('dialog.mc-drawer [data-observation="rate_6"] .mc-val')
        expect(drawer_value).to_have_text("4.75 %", timeout=15000)
        expect(drawer_value).to_be_visible()
        page.keyboard.press("Escape")
        expect(trigger).to_be_focused()
        expect(page.locator('[data-observation="rate_1"] .mc-val')).to_have_text(
            "4.75 %", timeout=15000
        )
        page.emulate_media(reduced_motion="reduce")
        state["complete"] = False
        state["macro"] = macro(job="running-macro-job")
        page.locator("[data-mc-retry]").click()
        expect(skeleton).to_have_count(3)
        expect(skeleton.first.locator("div")).to_have_css("animation-name", "none")
        expect(page.locator(".mc-observations [data-observation]")).to_have_count(0)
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


def test_only_verified_observations_reach_card_and_drawer(base_url):
    overview = macro()
    rows = overview["layers"][0]["indicators"]
    for code in ["stale", "cached", "web_cached", "missing", "suspect_zero", "unrecognized"]:
        rows.insert(0, dict(rows[-1], status=code, indicator_key=code, value_num="99999"))
    rows.append(dict(rows[-1], status="stale", indicator_key="old", value_num="99999"))
    rows.append(
        dict(rows[-1], fallback_level="seed_cache", indicator_key="seed", value_num="99999")
    )
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chromium")
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {"macro": overview}
        install(page, state)
        page.goto(base_url + "/context")
        page.locator('button[data-mc-fold="liquidity_rates"]').click()
        expect(page.locator("dialog.mc-drawer [data-observation]")).to_have_count(2)
        expect(page.locator('[data-observation="rate_0"] .mc-val')).to_have_text("0 %")
        expect(page.locator('data[value="99999"]')).to_have_count(0)
        page.keyboard.press("Escape")
        state["macro"]["freshness_state"] = "stale"
        page.locator("[data-mc-retry]").click()
        expect(page.locator('[data-mc-source="macro"]')).to_contain_text("暂不可用")
        expect(page.locator("[data-observation]")).to_have_count(0)
        expect(page.locator(".mc-pending")).to_have_count(0)
        expect(page.locator(".mc-news-window")).to_be_visible()
        browser.close()


def test_completed_job_with_unpublished_macro_does_not_show_previous_values(base_url):
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chromium")
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {"macro": macro(job="lagging"), "complete": True, "unchanged": True}
        install(page, state)
        page.goto(base_url + "/context")
        expect(page.locator(".mc-macro-empty")).to_be_visible()
        expect(page.locator(".mc-pending")).to_have_count(0)
        expect(page.locator("[data-observation]")).to_have_count(0)
        expect(page.locator(".mc-timeline-window")).to_be_visible()
        expect(page.locator(".mc-news-window")).to_be_visible()
        assert state["polls"] == 1
        browser.close()


def test_news_items_show_direction_tags(base_url):
    items = [
        ("bullish", "偏多", "SEC approves spot Bitcoin ETF"),
        ("bearish", "偏空", "Exchange hacked and funds drained"),
        ("neutral", "中性", "Dario Amodei asks his horse for advice"),
        (None, "中性", "Market commentary without direction"),
    ]
    news = [
        {
            "event_id": f"direction-{index}",
            "title": title,
            "summary": "",
            "source": "NewsBTC",
            "ts_event": "2026-12-15T06:00:00Z",
            "payload_json": (
                {"translated_title": title, "translation_status": "translated"}
                | ({"news_direction": direction} if direction else {})
            ),
        }
        for index, (direction, _, title) in enumerate(items)
    ]
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chromium")
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install(page, {"news": news})
        page.goto(base_url + "/context")
        rows = page.locator(".mc-news-window li")
        expect(rows).to_have_count(len(news))
        for index, (direction, label, _) in enumerate(items):
            tone = direction or "neutral"
            chip = rows.nth(index).locator(".mc-news-tone")
            expect(chip).to_be_visible()
            expect(chip).to_have_text(label)
            expect(chip).to_have_attribute("data-news-direction", tone)
            assert f"mc-reading--{tone}" in (chip.get_attribute("class") or "")
        capture(page, "news-direction-tags")
        browser.close()
