"""Rendered lifecycle guards: arrival, polling, cancellation and async routing."""

import pytest
from playwright.sync_api import sync_playwright
from test_macro_home_browser import install_home


@pytest.mark.parametrize("reduced", [False, True])
def test_publication_reveal_is_once_cancellable_and_preserves_content(base_url, reduced):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(
            viewport={"width": 2560, "height": 1440},
            reduced_motion="reduce" if reduced else "no-preference",
        )
        page.route(
            "**/motion-test",
            lambda route: route.fulfill(
                content_type="text/html",
                body='<link rel="stylesheet" href="/static/styles.css">'
                '<link rel="stylesheet" href="/static/editorial.css">'
                '<main id="page-root"><section><button>Price 125.00</button>'
                "<canvas></canvas></section></main>",
            ),
        )
        page.goto(f"{base_url}/motion-test")
        result = page.evaluate("""async () => {
          const {revealContentOnce, clearPageReveals} = await import('/static/core/dom.js');
          const root = document.getElementById('page-root');
          const button = root.querySelector('button'), canvas = root.querySelector('canvas');
          button.focus();
          const life = new AbortController();
          revealContentOnce(root, {signal: life.signal});
          const first = root.classList.contains('is-stagger-revealing');
          const next = document.createElement('section'); next.textContent = 'Next quote 126.00';
          root.append(next);
          revealContentOnce(root, {signal: life.signal});
          const pollReplayed = next.hasAttribute('data-stagger-item');
          life.abort();
          const aborted = !root.classList.contains('is-stagger-revealing')
            && !root.querySelector('[data-stagger-item]');
          clearPageReveals(root);
          root.classList.add('page-transition');
          revealContentOnce(root);
          const stacked = root.classList.contains('is-stagger-revealing');
          root.classList.remove('page-transition');
          clearPageReveals(root);
          revealContentOnce(root);
          const reentered = root.classList.contains('is-stagger-revealing');
          clearPageReveals(root);
          const detached = document.createElement('section');
          detached.innerHTML = '<b>Detached</b>';
          revealContentOnce(detached);
          return {first, pollReplayed, aborted, stacked, reentered,
            detachedAnimated: detached.classList.contains('is-stagger-revealing'),
            sameCanvas: canvas === root.querySelector('canvas'),
            focusKept: document.activeElement === button, value: button.textContent,
            markers: root.querySelectorAll('[data-stagger-item]').length};
        }""")
        assert result == {
            "first": not reduced,
            "pollReplayed": False,
            "aborted": True,
            "stacked": False,
            "reentered": not reduced,
            "detachedAnimated": False,
            "sameCanvas": True,
            "focusKept": True,
            "value": "Price 125.00",
            "markers": 0,
        }
        browser.close()


@pytest.mark.parametrize("width,height", [(2560, 1440), (1280, 800)])
def test_route_enters_when_shell_mounts_before_async_renderer_settles(base_url, width, height):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        # Start from the real macro home, whose independent reads no longer
        # consume the retired composite monitoring payload.
        install_home(page, {})
        page.route(
            "**/static/pages/knowledge.js*",
            lambda route: route.fulfill(
                content_type="application/javascript",
                body="""import {setRoot} from '/static/core/dom.js';
                  export async function renderKnowledge() {
                    window.motionRendererPending = true;
                    setRoot('<section class="card" id="motion-async-shell">'
                      + 'Mounted content</section>');
                    await new Promise(resolve => setTimeout(resolve, 650));
                    window.motionRendererPending = false;
                    return {unmount() {}};
                  }""",
            ),
        )
        page.add_init_script("""window.motionRouteEvents = [];
          document.addEventListener('animationstart', event => {
            if (event.animationName === 'pageFadeIn') window.motionRouteEvents.push({
              pending: Boolean(window.motionRendererPending),
              shell: Boolean(document.getElementById('motion-async-shell'))});
          });""")
        page.goto(f"{base_url}/monitoring-page")
        page.locator(".macro-home-groups").wait_for()
        guide = page.locator(".page-guide-fab")
        guide.click()
        assert guide.get_attribute("aria-expanded") == "true"
        guide_box = guide.bounding_box()
        footer_box = page.locator(".app-sidebar-foot").bounding_box()
        assert guide_box["y"] + guide_box["height"] <= footer_box["y"] + 0.5
        guide.click()
        if page.locator("#reference-tools-body").is_hidden():
            page.locator('[data-shell-action="toggle-tools"]').click()
        page.locator('[data-page-link="knowledge-base"]').click()
        page.wait_for_function("window.motionRouteEvents.some(e => e.shell && e.pending)")
        page.wait_for_function("window.motionRendererPending === false")
        assert page.evaluate("window.motionRouteEvents.filter(e => e.shell).length") == 1
        assert page.locator("#motion-async-shell").inner_text() == "Mounted content"
        assert not errors
        browser.close()
