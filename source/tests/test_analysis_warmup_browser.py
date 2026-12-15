"""Wait for a settled chart before warming other windows. No queue fanout."""

from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright
from test_analysis_workbench import analysis_payload, capture_errors
from test_command_palette_browser_contract import fixture_api


def test_held_publication_switch_and_hidden_page_stop_matrix(base_url):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = capture_errors(page)
        active = []
        hints = []
        polls = []
        ready = False

        def handle(route):
            req = route.request
            url = urlsplit(req.url)
            if url.path.endswith("/analysis/bundle"):
                symbol = parse_qs(url.query)["instrument_id"][0]
                payload = analysis_payload()
                payload["instrument_id"] = symbol
                if not ready:
                    payload.update(
                        status="missing", refresh_task_key="foreground", decision_state="pending"
                    )
                route.fulfill(json=payload)
            elif url.path.endswith("/precompute/tasks/foreground"):
                active.append(route)
            elif url.path.endswith("/precompute/hint"):
                hints.append(req.post_data_json)
                route.fulfill(json={"queued_keys": [f"idle-{len(hints)}"], "status": "accepted"})
            elif "/precompute/tasks/idle-" in url.path:
                polls.append(route)
            else:
                fixture_api(route)

        page.route("**/api/v1/**", handle)
        assert (
            page.goto(f"{base_url}/indicators-page?instrument=btc-usdt-perp&timeframe=1d").status
            == 200
        )
        expect(page.locator("#analysis-statusbar")).to_contain_text("正在更新分析")
        expect(page.locator("#analysis-mark-close")).to_have_text("—")
        # No warmup before a complete publication.
        page.wait_for_timeout(2100)
        assert len(active) == 1 and not hints
        ready = True
        with page.expect_request("**/precompute/tasks/idle-1?wait_ms=1500"):
            active.pop().fulfill(json={"status": "completed"})
        page.wait_for_timeout(650)
        assert len(hints) == len(polls) == 1
        assert hints[0]["instrument_id"] == "btc-usdt-perp" and hints[0]["timeframe"] != "1d"
        page.locator('button[data-instrument-id="eth-usdt-perp"]').first.click()
        with page.expect_request("**/precompute/tasks/idle-2?wait_ms=1500"):
            polls[0].fulfill(json={"status": "completed"})
        page.wait_for_timeout(350)
        assert len(hints) == len(polls) == 2
        assert hints[1]["instrument_id"] == "eth-usdt-perp" and hints[1]["timeframe"] != "1d"
        page.evaluate("""() => {
            Object.defineProperty(document,'hidden',{ configurable:true, value:true });
            document.dispatchEvent(new Event('visibilitychange'));
        }""")
        polls[1].fulfill(json={"status": "completed"})
        page.wait_for_timeout(650)
        assert len(hints) == 2
        assert all(not item["visible"] and item["priority"] in (5, 6, 8) for item in hints)
        assert not errors
        browser.close()
