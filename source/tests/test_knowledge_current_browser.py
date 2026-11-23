"""Read every maintained entry and exercise the actual filter/hash lifecycle."""

import os
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright
from test_analysis_workbench import capture_errors
from test_command_palette_browser_contract import fixture_api
from test_knowledge_user_guides import reveal_navigation
from test_workbench_browser_contract import BASE_URL, capture_workbench


def capture_article(page, identity, name):
    if destination := os.getenv("WORKBENCH_SCREENSHOT_DIR"):
        page.locator(f"#{identity}").screenshot(path=str(Path(destination) / f"{name}.png"))


@pytest.mark.parametrize("width,height", [(2560, 1440), (1280, 800)])
def test_catalog_navigation_keeps_titles_clear_and_actions_beside_the_term(width, height):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(
            viewport={"width": width, "height": height}, reduced_motion="reduce"
        )
        page.route("**/api/v1/**", fixture_api)
        errors = capture_errors(page)
        page.goto(BASE_URL + "/knowledge-page")
        page.locator('.knowledge-section-nav a[href="#section-btc-derivatives"]').click()
        expect(page.locator("#section-btc-derivatives .knowledge-entry-list")).to_be_visible()
        page.wait_for_function("""() => {
          const heading = document.querySelector('#section-btc-derivatives h2');
          const title = heading.getBoundingClientRect();
          const bar = document.querySelector('.app-topbar').getBoundingClientRect();
          return title.top >= bar.bottom + 12 && title.bottom <= bar.bottom + 96;
        }""")
        card = page.locator("#call-wall")
        # Capture related rectangles in one frame while the smooth chapter
        # scroll may still be moving; separate reads can observe different y's.
        geometry = card.evaluate("""card => {
          const rect = element => element.getBoundingClientRect().toJSON();
          return {
            title: rect(card.querySelector('.knowledge-entry-heading > strong')),
            actions: rect(card.querySelector('.knowledge-card-actions')),
            card: rect(card)
          };
        }""")
        title, actions = geometry["title"], geometry["actions"]
        assert actions["x"] - geometry["card"]["x"] <= 320
        assert 0 <= actions["x"] - title["x"] - title["width"] <= 24
        assert abs(actions["y"] + actions["height"] / 2 - title["y"] - title["height"] / 2) <= 2
        button = card.locator("[data-toggle-knowledge]")
        button.click()
        expect(card.locator(".knowledge-body")).to_be_visible()
        expect(button).to_have_attribute("aria-expanded", "true")
        card.locator(".knowledge-page-refs-trigger").focus()
        popover = card.locator(".knowledge-page-refs-popover")
        expect(popover).to_be_visible()
        assert popover.bounding_box()["x"] >= card.bounding_box()["x"]
        capture_workbench(page, f"knowledge-nearby-actions-{width}")
        button.click()
        expect(button).to_have_attribute("aria-expanded", "false")
        page.goto(BASE_URL + "/knowledge-page#constant-maturity")
        expect(page.locator("#constant-maturity .knowledge-body")).to_be_visible()
        page.wait_for_function("""() => {
          const top = document.querySelector('#constant-maturity').getBoundingClientRect().top;
          const bottom = document.querySelector('.app-topbar').getBoundingClientRect().bottom;
          return top >= bottom + 12 && top <= bottom + 40;
        }""")
        assert not page.evaluate("document.documentElement.scrollWidth > innerWidth + 1")
        assert errors == []
        browser.close()


@pytest.mark.parametrize("width,height", [(2560, 1440), (1280, 800), (768, 1024)])
def test_current_reference_search_links_and_spa_lifecycle(width, height):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(
            viewport={"width": width, "height": height}, reduced_motion="reduce"
        )
        page.route("**/api/v1/**", fixture_api)
        errors = capture_errors(page)
        response = page.goto(f"{BASE_URL}/knowledge-page")
        assert response.status == 200
        expect(page.locator(".knowledge-hero")).to_be_visible()
        expect(page.locator(".knowledge-section-card.is-open")).to_have_count(0)
        assert page.locator("#hedge-plan-field,#portfolio-type,#confidence_label").count() == 0
        capture_workbench(page, f"knowledge-current-{width}-default")

        # Read all maintained articles against the actual lazy body data. Yield
        # between entries so the audit is not one artificial blocking task.
        failures = page.evaluate("""async () => {
          const {knowledgeSections}=await import('/static/core/knowledge.js');
          const {knowledgeNotes}=await import('/static/core/knowledgeExtended.js');
          const missing=[];
          for (const toggle of document.querySelectorAll('[data-toggle-section]')) toggle.click();
          for (const item of knowledgeSections.flatMap(s=>s.items)) {
            if(item.display_mode==='hidden' || item.type==='guide') continue;
            const card=document.getElementById(item.id);
            card?.querySelector('[data-toggle-knowledge]')?.click();
            const body=card?.querySelector('.knowledge-body');
            const note=knowledgeNotes[item.id];
            if(!body || !body.innerText.includes(note.example)) missing.push(item.id);
            for(const link of body?.querySelectorAll('a[href^="#"]') || []) {
              if(!document.getElementById(decodeURIComponent(link.hash.slice(1)))) {
                missing.push(item.id+':link');
              }
            }
            card?.querySelector('[data-toggle-knowledge]')?.click();
            await new Promise(requestAnimationFrame);
          }
          return missing;
        }""")
        assert failures == []

        search = page.locator("#knowledge-search")
        search.fill("NATR 14")
        expect(page.locator("#natr")).to_be_visible()
        expect(page.locator("#natr .knowledge-toggle-button")).to_be_visible()
        page.locator("#natr .knowledge-toggle-button").click()
        expect(page.locator("#natr .knowledge-body")).to_be_visible()
        # RSI is excluded by the active search. Hash navigation must cancel the
        # pending render, reveal the real target and clear the visible controls.
        search.fill("这一条没有任何匹配")
        page.evaluate("location.hash='rsi'")
        expect(page.locator("#rsi .knowledge-body")).to_be_visible()
        expect(search).to_have_value("")
        page.wait_for_timeout(350)
        expect(page.locator("#rsi .knowledge-body")).to_be_visible()

        section_filter = page.locator('[data-dropdown-id="knowledge-section-filter"]')
        section_filter.click()
        page.get_by_role("option", name="宏观与事件", exact=True).click()
        expect(page.locator("#section-technical")).to_have_count(0)
        level_filter = page.locator('[data-dropdown-id="knowledge-level-filter"]')
        level_filter.click()
        page.get_by_role("option", name="高级", exact=True).click()
        page.evaluate("location.hash='hidden_divergence'")
        expect(page.locator("#hidden_divergence .knowledge-body")).to_be_visible()
        expect(section_filter).to_contain_text("全部分区")
        expect(level_filter).to_contain_text("全部等级")
        capture_workbench(page, f"knowledge-current-{width}-divergence")
        capture_article(page, "hidden_divergence", f"knowledge-current-{width}-divergence-article")
        page.locator('#hidden_divergence a[href="#divergence_confirmation"]').click()
        expect(page.locator("#divergence_confirmation .knowledge-body")).to_be_visible()

        # Old controls have working bookmarks, but their obsolete instructions
        # are not resurrected in the visible catalog.
        page.evaluate("location.hash='hedge-plan-field'")
        expect(page.locator("#protection-cost .knowledge-body")).to_be_visible()
        expect(page).to_have_url(f"{BASE_URL}/knowledge-page#protection-cost")
        assert page.locator("#hedge-plan-field").count() == 0

        # Two historical IDs normalize identically; they must stay distinct.
        page.evaluate("location.hash='open-interest'")
        expect(page.locator("#open-interest .knowledge-body")).to_be_visible()
        expect(page.locator("#open-interest .list-card-head")).to_contain_text("期权 OI")
        capture_workbench(page, f"knowledge-current-{width}-options")
        capture_article(page, "open-interest", f"knowledge-current-{width}-options-article")
        page.evaluate("location.hash='open_interest'")
        expect(page.locator("#open_interest .knowledge-body")).to_be_visible()
        expect(page.locator("#open_interest .list-card-head")).to_contain_text("永续 OI")
        expect(page.locator("#open_interest.knowledge-highlight")).to_have_count(1)
        expect(page.locator(".knowledge-highlight")).to_have_count(1)

        search.fill("不存在的词条zzzz")
        expect(page.locator(".knowledge-sections")).to_contain_text("没有匹配的术语")
        page.evaluate("location.hash='section-research'")
        expect(page.locator("#section-research .knowledge-entry-list")).to_be_visible()
        expect(search).to_have_value("")
        page.evaluate("location.hash='%E0%A4%A'")
        expect(page.locator(".knowledge-hero")).to_be_visible()

        # Leave with a queued search. It must not render over another SPA page.
        search.fill("压缩")
        reveal_navigation(page)
        page.locator('a[data-page-link="market-structure"]').click()
        expect(page.locator(".knowledge-hero")).to_have_count(0)
        page.wait_for_timeout(350)
        expect(page.locator(".knowledge-hero")).to_have_count(0)
        reveal_navigation(page)
        page.locator('a[data-page-link][href="/knowledge-page"]').first.click()
        expect(page.locator(".knowledge-hero")).to_be_visible()
        expect(search).to_have_value("")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert errors == []
        browser.close()
