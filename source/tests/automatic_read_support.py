"""Exercise the normal recovery wakeup; no private refresh APIs or hidden controls."""


def wake_reader(page):
    page.wait_for_function("""() => {
        const state = document.querySelector('#page-root')?.dataset || {};
        return state.analysisFetchState !== 'reading' && state.structureFetchState !== 'reading'
            && state.btcFetchState !== 'reading';
    }""")
    page.evaluate("window.dispatchEvent(new Event('online'))")
    page.wait_for_timeout(50)


def recover_stale_options(page, state, fresh_payload):
    """Keep the entire old snapshot hidden through refresh, then wake a normal read."""
    from playwright.sync_api import expect

    root = page.locator("#page-root")
    assert state["payload"]["snapshot_state"] == "stale"
    expect(page.locator(".btc-warming-panel")).to_contain_text("暂无可展示")
    expect(root).to_have_attribute("data-btc-fetch-state", "idle")
    expect(
        page.locator(
            ".btc-audit-toggle, .btc-maturity-table, .btc-workbench-layout, "
            ".btc-derivatives-page canvas"
        )
    ).to_have_count(0)
    assert state.get("refreshes") == 1
    assert fresh_payload["snapshot_state"] == "live"
    state["next"] = fresh_payload
    with page.expect_response(
        lambda response: (
            "/api/v1/btc-derivatives/dashboard" in response.url and response.request.method == "GET"
        )
    ):
        wake_reader(page)
    expect(root).to_have_attribute("data-btc-fetch-state", "idle")
    expect(page.locator(".btc-audit-toggle")).to_be_visible()
    expect(page.locator(".btc-warming-panel")).to_have_count(0)
    assert state["refreshes"] == 1
