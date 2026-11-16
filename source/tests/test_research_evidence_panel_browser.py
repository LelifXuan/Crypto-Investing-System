"""Secondary evidence folds by default and scrolls without moving the price view."""

import os
import re
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research
from test_workbench_browser_contract import BASE_URL


@pytest.mark.parametrize("width,height", [(2560, 1440), (1280, 800)])
def test_evidence_panel_default_and_contained_scroll(width, height):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(
            viewport={"width": width, "height": height}, reduced_motion="reduce"
        )
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on(
            "console",
            lambda message: errors.append(message.text) if message.type == "error" else None,
        )
        install_research(page, {"with_changes": True, "with_fib": True})
        response = page.goto(BASE_URL + "/research-page", wait_until="domcontentloaded")
        assert response.status == 200
        canvas = page.locator("#research-candle-chart")
        expect(canvas).to_have_attribute("data-snapshot-id", re.compile("^research-price:"))
        expect(page.locator(".research-workbench")).to_have_attribute(
            "data-research-activity", "idle"
        )
        toggle = page.locator("#research-evidence-toggle")
        body = page.locator("#research-evidencePanel-body")
        rail = page.locator(".research-rail")
        expect(toggle).to_have_attribute("aria-expanded", "false")
        expect(body).to_be_hidden()
        rail_height = rail.evaluate("el => el.clientHeight")
        assert rail_height <= min(960, height - 96)
        out = Path(os.getenv("WORKBENCH_SCREENSHOT_DIR", "../reports/research-evidence-panel"))
        out.mkdir(parents=True, exist_ok=True)
        page.evaluate("scrollTo(0,0)")
        page.screenshot(path=str(out / f"evidence-collapsed-{width}.png"), full_page=True)
        toggle.focus()
        toggle.press("Enter")
        expect(body).to_be_visible()
        expect(toggle).to_have_attribute("aria-expanded", "true")
        assert rail.evaluate("el => el.clientHeight") == rail_height
        page.evaluate("scrollTo(0,0)")
        page.screenshot(path=str(out / f"evidence-expanded-{width}.png"), full_page=True)
        # Add clearly labelled layout content, without fabricating market facts.
        body.evaluate(r"""el => {
            const p = document.createElement('p');
            p.dataset.scrollProbe = '';
            p.style.whiteSpace = 'pre-line';
            p.textContent = Array.from({length:100}, (_,i)=>`滚动布局验证 ${i+1}`).join('\n');
            el.append(p);
        }""")
        page.locator(".research-main-grid").evaluate(
            "el => el.scrollIntoView({block:'start',behavior:'instant'})"
        )
        rail.evaluate("el => el.scrollTop=0")
        before = page.evaluate("""() => ({pageY:scrollY,
            chartY:document.querySelector('#research-candle-chart').getBoundingClientRect().top,
            hash:document.querySelector('#research-candle-chart').dataset.inputHash})""")
        rect = rail.bounding_box()
        page.mouse.move(rect["x"] + rect["width"] / 2, min(height - 40, rect["y"] + 180))
        page.mouse.wheel(0, 600)
        page.wait_for_function("document.querySelector('.research-rail').scrollTop>0")
        assert page.evaluate("scrollY") == before["pageY"]
        assert abs(canvas.bounding_box()["y"] - before["chartY"]) <= 1
        rail.evaluate("el => el.scrollTop=el.scrollHeight")
        page.mouse.wheel(0, 500)
        page.evaluate(
            "() => new Promise(resolve => requestAnimationFrame("
            "() => requestAnimationFrame(resolve)))"
        )
        assert page.evaluate("scrollY") == before["pageY"]
        assert canvas.get_attribute("data-input-hash") == before["hash"]
        toggle.click()
        expect(body).to_be_hidden()
        assert rail.evaluate("el => el.clientHeight") == rail_height
        assert page.evaluate("scrollY") == before["pageY"]
        # Re-entry is a fresh default, even when the user left the card open.
        toggle.click()
        page.locator('[data-research-asset="ETH"]').click()
        expect(page.locator(".research-evidence-card header > span")).to_contain_text("ETH")
        expect(body).to_be_visible()
        expect(toggle).to_have_attribute("aria-expanded", "true")
        page.locator('a[href="/indicators-page"]').first.evaluate("el => el.click()")
        expect(page.locator(".analysis-hero-grid")).to_be_visible()
        page.locator('a[href="/research-page"]').first.evaluate("el => el.click()")
        expect(toggle).to_have_attribute("aria-expanded", "false")
        expect(body).to_be_hidden()
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth+1")
        assert not errors, errors
        browser.close()
