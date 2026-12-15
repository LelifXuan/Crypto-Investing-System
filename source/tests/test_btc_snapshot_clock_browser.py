"""Page generation cannot refresh the displayed observation; no Browser plugin."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone

from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_btc_derivatives_overview_browser import install
from test_btc_snapshot_clock import perp
from test_workbench_browser_contract import capture_workbench

from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope
from app.services.btc_derivatives.live_service import _empty_dashboard
from app.services.btc_derivatives.snapshot_clock import SNAPSHOT_CLOCK_VERSION, snapshot_clock


def reading(known=True):
    rows = [perp()]
    if not known:
        rows[0].provider_timestamp = None
        rows[0].field_timestamps.clear()
    envelope = LiveSnapshotEnvelope(
        snapshot_state="live" if known else "stale",
        perps=rows,
        data_timestamp=snapshot_clock(perps=rows) if known else None,
        data_clock_version=SNAPSHOT_CLOCK_VERSION,
    )
    return _empty_dashboard(
        envelope, expiry_mode="fixed", maturity_bucket="60D", window=None, strike_range_pct="30"
    ).model_dump(mode="json")


def reveal(page):
    button = page.locator(".btc-audit-toggle")
    if button.get_attribute("aria-expanded") == "false":
        button.click()
    details = page.locator(".btc-governance-disclosure")
    if not details.evaluate("e=>e.open"):
        details.locator("summary").click()
    snapshot = page.locator(".governance-ledger__snapshot")
    expect(snapshot).to_be_visible()
    return snapshot


def recover(page):
    with page.expect_response(
        lambda response: (
            "/api/v1/btc-derivatives/dashboard" in response.url and "/refresh" not in response.url
        )
    ):
        wake_reader(page)
    expect(page.locator("#page-root")).to_have_attribute("data-btc-fetch-state", "idle")


def test_reassembly_keeps_original_display_clock_and_expanded_details(base_url):
    data = reading()
    expected = datetime.fromisoformat(data["data_timestamp"]).strftime("%Y-%m-%d %H:%M UTC")
    state = {"payload": data}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(
            viewport={"width": 2560, "height": 1440},
            timezone_id="Asia/Shanghai",
            reduced_motion="reduce",
        )
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        install(page, state)
        response = page.goto(base_url + "/btc-derivatives-page", wait_until="domcontentloaded")
        assert response.status == 200 and page.title()
        details = page.locator("[data-futures-details]")
        details.locator("summary").click()
        snapshot = reveal(page)
        expect(snapshot.locator("strong")).to_have_text(expected)
        button = page.locator(".btc-governance-disclosure > summary")
        button.focus()
        state["next"] = deepcopy(data)
        state["next"]["generated_at"] = (
            datetime.now(timezone.utc) + timedelta(minutes=5)
        ).isoformat()
        recover(page)
        expect(snapshot.locator("strong")).to_have_text(expected)
        expect(snapshot).to_be_visible()
        assert details.evaluate("e=>e.open")
        expect(button).to_be_focused()
        capture_workbench(page, "btc-observation-clock-stable")
        page.set_viewport_size({"width": 1280, "height": 800})
        capture_workbench(page, "btc-observation-clock-stable-1280")
        assert not errors
        browser.close()


def test_unknown_observation_hides_unverified_prices_until_recovery(base_url):
    data = reading(False)
    assert data["generated_at"] and data["data_timestamp"] is None
    state = {"payload": data}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440}, reduced_motion="reduce")
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        install(page, state)
        page.goto(base_url + "/btc-derivatives-page", wait_until="domcontentloaded")
        details = page.locator("[data-futures-details]")
        expect(page.locator("#page-root")).to_contain_text("恢复后将自动显示")
        expect(page.locator("#page-root")).not_to_contain_text("$80,000")
        expect(page.locator("canvas")).to_have_count(0)
        state["next"] = reading()
        recover(page)
        details.locator("summary").click()
        expect(details.locator('[data-futures-field="mark_price"]')).to_have_text("$80,000")
        snapshot = reveal(page)
        expect(snapshot.locator("strong")).to_contain_text("UTC")
        expect(snapshot).to_be_visible()
        expect(snapshot.locator("strong")).not_to_contain_text("待确认")
        assert details.evaluate("e=>e.open")
        capture_workbench(page, "btc-observation-clock-recovery")
        assert not errors
        browser.close()
