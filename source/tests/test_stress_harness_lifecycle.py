"""Real DOM replacement must not turn a successful refresh into a harness error."""

import pytest
from playwright.sync_api import sync_playwright
from stress_test import _rapid_click


@pytest.fixture
def page():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.set_content(
            '<button id="refresh" onclick="window.hits++">Refresh</button>'
            "<script>window.hits=0</script>"
        )
        yield page
        browser.close()


class ReplacingPage:
    """Inject a render exactly between resolving and inspecting a control."""

    def __init__(self, page):
        self.page = page
        self.replacements = 0

    def replace(self):
        self.page.evaluate("document.querySelector('#refresh').outerHTML += ''")
        self.replacements += 1

    def query_selector(self, selector):
        old = self.page.query_selector(selector)
        self.replace()
        return old

    def locator(self, selector):
        parent = self
        locator = self.page.locator(selector)

        class UpdatingLocator:
            def is_disabled(self, **kwargs):
                parent.replace()
                return locator.is_disabled(**kwargs)

            def click(self, **kwargs):
                return locator.click(**kwargs)

        return UpdatingLocator()

    def click(self, selector, **kwargs):
        return self.page.click(selector, **kwargs)

    def wait_for_timeout(self, milliseconds):
        self.page.wait_for_timeout(milliseconds)


def test_refresh_node_replacement_between_resolution_and_state_check(page):
    replacing = ReplacingPage(page)
    result = {"actions": []}
    _rapid_click(replacing, {"selector": "#refresh", "label": "refresh"}, 5, result)
    assert replacing.replacements == 5
    assert page.evaluate("window.hits") == 5
    assert len(result["actions"]) == 5
    assert all(action["ok"] for action in result["actions"])


def test_disabled_refresh_is_skipped_without_clicking(page):
    page.locator("#refresh").evaluate("node => node.disabled = true")
    result = {"actions": []}
    _rapid_click(page, {"selector": "#refresh", "label": "refresh"}, 3, result)
    assert page.evaluate("window.hits") == 0
    assert result["actions"] == [{"label": "refresh", "status": "skipped-disabled[3/3]"}]


def test_missing_control_is_recorded_as_failure_instead_of_skipped(page):
    page.locator("#refresh").evaluate("node => node.remove()")
    result = {"actions": []}
    _rapid_click(page, {"selector": "#refresh", "label": "refresh"}, 1, result)
    assert len(result["actions"]) == 1 and result["actions"][0]["ok"] is False
    assert result["actions"][0]["error"]
