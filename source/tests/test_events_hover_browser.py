"""Browser plugin absent: repository Playwright reproduces edge-hover feedback."""

from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import navigate_with_sidebar
from test_events_translation_cache_browser import install_events
from test_workbench_browser_contract import capture_workbench


def test_summary_only_expands_explicitly_and_hover_never_changes_geometry(base_url):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        state = {}
        install_events(page, state)

        def news(route):
            state["reads"] = state.get("reads", 0) + 1
            route.fulfill(
                json={
                    "items": [
                        {
                            "event_id": f"news-{i}",
                            "category": "macro",
                            "source": "fixture",
                            "title": f"Market update {i}",
                            "summary": ("Long official market summary. " * 140)
                            if i == 0
                            else "Short summary.",
                            "ts_event": "2026-10-28T15:00:00Z",
                            "payload_json": {
                                "translation_status": "translated",
                                "translation_target_language": "zh-CN",
                                "translated_title": f"市场新闻 {i}",
                                "translated_summary": "公开市场新闻摘要。" * 350
                                if i == 0
                                else "简短摘要。",
                            },
                            "instrument_ids": [],
                        }
                        for i in range(3)
                    ]
                }
            )

        page.route("**/marketevents?**", news)
        page.goto(f"{base_url}/market-events-page", wait_until="domcontentloaded")
        cards = page.locator(".event-feed-item")
        expect(cards).to_have_count(3)
        card = cards.first
        summary = card.locator("[data-event-summary-text]")
        toggle = card.locator("[data-event-summary]")
        expect(toggle).to_have_accessible_name("展开新闻摘要")
        expect(toggle).to_be_visible()
        expect(cards.nth(1).locator("[data-event-summary]")).to_be_hidden()
        assert summary.evaluate("e=>e.scrollHeight>e.clientHeight*2")
        before_reads = state["reads"]
        card.scroll_into_view_if_needed()
        # The first-paint cardFadeUp moves content by 6px. Attribute hover
        # stability after that finite entrance has finished, while keeping
        # motion enabled so a real hover transform still fails the samples.
        page.evaluate("document.fonts.ready")
        page.wait_for_function("""() => document.getAnimations().every(animation =>
          !Number.isFinite(animation.effect?.getComputedTiming().endTime)
          || (!animation.pending && animation.playState !== 'running'))""")
        for position in (0.5, 0.999):
            box = card.bounding_box()
            page.mouse.move(box["x"] + 30, box["y"] + box["height"] * position)
            samples = card.evaluate("""async e=>{
              const values=[];
              for(let i=0;i<60;i++) {
                await new Promise(requestAnimationFrame);
                const r=e.getBoundingClientRect();values.push([r.top,r.height]);
              }
              return values;
            }""")
            for dimension in (0, 1):
                assert max(v[dimension] for v in samples) - min(v[dimension] for v in samples) < 0.1
        toggle.focus()
        collapsed_height = summary.bounding_box()["height"]
        toggle.press("Enter")
        expect(toggle).to_have_attribute("aria-expanded", "true")
        expect(toggle).to_be_focused()
        assert summary.bounding_box()["height"] > collapsed_height * 2
        page.get_by_role("button", name="关闭中文翻译", exact=True).click()
        expect(card.locator("strong")).to_have_text("Market update 0")
        expect(card.locator("[data-event-summary]")).to_have_attribute("aria-expanded", "true")
        assert summary.bounding_box()["height"] > collapsed_height * 2
        collapse = card.locator("[data-event-summary]")
        expect(collapse).to_have_accessible_name("收起新闻摘要")
        collapse.press("Space")
        expect(collapse).to_have_attribute("aria-expanded", "false")
        expect(collapse).to_be_focused()
        assert state["reads"] == before_reads
        page.set_viewport_size({"width": 768, "height": 1024})
        expect(card.get_by_role("button", name="展开新闻摘要", exact=True)).to_be_visible()
        page.set_viewport_size({"width": 2560, "height": 1440})
        capture_workbench(page, "events-stable-hover-explicit-summary")
        navigate_with_sidebar(page, "知识百科")
        expect(page.locator(".knowledge-hero")).to_be_visible()
        page.set_viewport_size({"width": 1280, "height": 800})
        navigate_with_sidebar(page, "市场事件")
        expect(page.locator(".event-feed-item")).to_have_count(3)
        assert not errors
        browser.close()
