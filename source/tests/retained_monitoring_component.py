"""Explicit compatibility harness for the retired composite monitoring renderer.

These tests exercise the preserved component, never the production home route.
Production home behavior is covered by test_macro_home_browser and the browser
gates, without this adapter. No application code imports this module.
"""


def install_retained_monitoring(page):
    page.route(
        "**/static/pages/monitoringHome.js*",
        lambda route: route.fulfill(
            content_type="application/javascript",
            body='export { renderMonitoring } from "./monitoring.js";',
        ),
    )
