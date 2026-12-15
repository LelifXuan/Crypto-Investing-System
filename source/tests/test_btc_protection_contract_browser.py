"""Browser plugin unavailable; owned Playwright backend and explicit fixtures."""

from automatic_read_support import recover_stale_options, wake_reader
from playwright.sync_api import expect, sync_playwright
from test_btc_derivatives_overview_browser import install
from test_btc_option_iv import OPTION_SNAPSHOT_AT, quote, set_quote_prices
from test_workbench_browser_contract import capture_workbench

from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope
from app.services.btc_derivatives.cached_protection_projection import project_cached_protection
from app.services.btc_derivatives.service import BtcDerivativesService
from app.services.btc_derivatives.snapshot_clock import SNAPSHOT_CLOCK_VERSION


def reading(put_delta=-0.25):
    now = OPTION_SNAPSHOT_AT
    rows = []
    for side, delta in (("call", 0.25), ("put", put_delta)):
        row = quote(value="50")
        row.option_type = side
        row.instrument = row.instrument[:-1] + ("C" if side == "call" else "P")
        row.delta, row.open_interest, row.volume_24h = delta, 100, 20
        bid, ask = (990, 1010) if side == "put" else (None, None)
        set_quote_prices(row, bid, ask, 1000, now)
        rows.append(row)
    return (
        BtcDerivativesService()
        .build_dashboard(
            live_snapshot=LiveSnapshotEnvelope(
                snapshot_state="live",
                options=rows,
                data_timestamp=now,
                data_clock_version=SNAPSHOT_CLOCK_VERSION,
                primary_option_provider="deribit",
            ),
            expiry_mode="fixed",
            expiry="2026-11-27",
        )
        .model_dump(mode="json")
    )


def run_recovery(base_url, old, name):
    state = {"payload": old}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440}, reduced_motion="reduce")
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on(
            "console",
            lambda message: errors.append(message.text) if message.type == "error" else None,
        )
        install(page, state)
        assert (
            page.goto(base_url + "/btc-derivatives-page", wait_until="domcontentloaded").status
            == 200
        )
        if old["snapshot_state"] == "stale":
            # A new reading with native zero delta still cannot supply a protection cost.
            recover_stale_options(page, state, reading(0))
        button = page.locator(".btc-audit-toggle")
        button.click()
        row = page.locator(".btc-maturity-table tbody tr").filter(has_text="2026-11-27")
        expect(row.locator("td").nth(9)).to_have_text("—")
        expect(row.locator("td").nth(8)).to_have_text("50%")
        expect(row.locator("td").nth(5)).to_have_text("$80,000")
        expect(page.locator(".btc-evidence-grid")).to_contain_text("保护成本待确认")
        capture_workbench(page, name)
        button.focus()
        state["next"] = reading()
        with page.expect_response(
            lambda response: "/api/v1/btc-derivatives/dashboard" in response.url
        ):
            wake_reader(page)
        expect(page.locator("#page-root")).to_have_attribute("data-btc-fetch-state", "idle")
        cell = row.locator("td").nth(9)
        expect(cell).to_contain_text("1.25%")
        expect(cell).to_contain_text("流动性可用")  # Missing Call spread does not downgrade Put.
        expect(cell).to_have_attribute(
            "title", "deribit · 2026-11-27 · Put $80,000 · Δ -0.25 · 交易所Delta · 中间价估值"
        )
        expect(button).to_have_attribute("aria-expanded", "true")
        expect(button).to_be_focused()
        capture_workbench(page, name + "-recovered")
        page.set_viewport_size({"width": 1280, "height": 800})
        capture_workbench(page, name + "-recovered-1280")
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        assert not errors
        browser.close()


def test_native_zero_delta_never_produces_a_model_protection_cost(base_url):
    run_recovery(base_url, reading(0), "btc-protection-native-zero")


def test_legacy_cost_recovers_without_losing_iv_or_oi(base_url):
    raw = reading()
    raw["options"]["metrics"]["constant_maturity_protection_cost"].pop("contract_version")
    for term in raw["options"]["maturity_ladder"]:
        term["protection_cost"].pop("contract_version")
    projected, changed = project_cached_protection(raw)
    assert changed
    term = projected["options"]["maturity_ladder"][0]
    assert projected["snapshot_state"] == "stale"
    assert term["protection_cost"]["put_protection_cost_pct"] is None
    assert term["protection_cost"]["call_protection_cost_pct"] is None
    assert term["atm_iv"] == 0.5 and term["total_oi"] == "200"
    assert term["max_pain"] == "80000"
    run_recovery(base_url, projected, "btc-protection-legacy")
