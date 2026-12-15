from pathlib import Path
from urllib.parse import quote

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
MOTION = (ROOT / "app/static/ui/semanticMotion.js").read_text(encoding="utf-8")
CSS = (ROOT / "app/static/editorial.css").read_text(encoding="utf-8")
BTC = (ROOT / "app/static/pages/btc_derivatives.js").read_text(encoding="utf-8")


def test_btc_interaction_lifecycle() -> None:
    # BTC no longer owns selectable inspector values or their animation state.
    assert "previousWorkbenchValues" not in BTC
    assert "interactionController?.abort()" in BTC


def test_reduced_motion_keeps_stable_final_state() -> None:
    assert "prefers-reduced-motion: reduce" in MOTION
    assert "@media (prefers-reduced-motion: reduce)" in CSS
    assert ".is-semantic-value-change" in CSS


def test_pulse_restart_abort_and_completion_follow_the_actual_css_animation() -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.set_content("<output id='quote'>42</output>")
        page.add_style_tag(content=CSS)
        page.evaluate(
            """async url => {
                const {animateValueChange, animateStateChange} = await import(url);
                const el = document.querySelector('output');
                el.style.setProperty('--dur-semantic-feedback', '8s');
                const old = new AbortController();
                const current = new AbortController();
                window.change = (a, b, signal) => animateValueChange(el, a, b, {signal});
                window.state = () => animateStateChange(el, 'pending', 'ready');
                window.change(40, 41, old.signal);
                window.change(41, 42, current.signal);
                old.abort();
                window.abortCurrent = () => current.abort();
            }""",
            "data:text/javascript," + quote(MOTION),
        )
        has_value = (
            "document.querySelector('output').classList.contains('is-semantic-value-change')"
        )
        assert page.evaluate(has_value)
        assert not page.evaluate("change('42', 42)")
        assert not page.evaluate("change(42, 43, AbortSignal.abort())")
        assert page.evaluate(has_value)
        page.evaluate("abortCurrent()")
        assert not page.evaluate(has_value)

        page.evaluate("() => { change(42, 43); state(); }")
        assert page.evaluate("""document.querySelector('output').getAnimations()
            .map(a => a.effect.getTiming().duration)""") == [8000, 8000]
        page.evaluate("""() => document.querySelector('output').getAnimations()
            .find(a => a.animationName === 'semanticValueChange').finish()""")
        page.wait_for_function(f"!({has_value})")
        assert (
            page.evaluate("document.querySelector('output').className")
            == "is-semantic-state-change"
        )
        page.emulate_media(reduced_motion="reduce")
        page.wait_for_function("document.querySelector('output').className === ''")
        assert page.evaluate("""() => {
            const el = document.querySelector('output');
            return change(43, 44) && el.dataset.semanticChanged === 'true'
                && el.getAnimations().length === 0;
        }""")
        assert page.locator("output").get_attribute("data-semantic-changed") is None
        browser.close()
