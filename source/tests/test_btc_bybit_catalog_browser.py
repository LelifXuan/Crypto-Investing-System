"""Browser plugin unavailable; repository Playwright with owned backend fixtures."""

from datetime import datetime, timedelta, timezone

from automatic_read_support import recover_stale_options, wake_reader
from playwright.sync_api import expect, sync_playwright
from test_btc_derivatives_overview_browser import install
from test_btc_option_iv import OPTION_SNAPSHOT_AT
from test_workbench_browser_contract import capture_workbench

from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope
from app.services.btc_derivatives.cached_option_currency import project_cached_option_currency
from app.services.btc_derivatives.service import BtcDerivativesService
from app.services.btc_derivatives.snapshot_clock import SNAPSHOT_CLOCK_VERSION
from app.services.btc_derivatives.sources.normalizer import normalize_bybit_options


def reading(*, mark_iv="0.5"):
    now = OPTION_SNAPSHOT_AT
    metadata, tickers = [], []
    for side, delta in (("C", "0.25"), ("P", "-0.25")):
        symbol = f"BTC-27NOV26-80000-{side}-USDT"
        metadata.append(
            {
                "symbol": symbol,
                "baseCoin": "BTC",
                "quoteCoin": "USDT",
                "settleCoin": "USDT",
                "deliveryTime": int(
                    datetime(2026, 11, 27, 8, tzinfo=timezone.utc).timestamp() * 1000
                ),
            }
        )
        tickers.append(
            {
                "symbol": symbol,
                "markPrice": "1000",
                "bid1Price": "990",
                "ask1Price": "1010",
                "underlyingPrice": "80000",
                "indexPrice": "80000",
                "markIv": mark_iv,
                "delta": delta,
                "openInterest": "100",
                "volume24h": "20",
            }
        )
    rows = normalize_bybit_options(
        metadata, tickers, collected_at=now, metadata_at=now - timedelta(hours=1)
    )
    for row in rows:
        row.observed_at, row.observation_clock_basis = now, "received"
    return (
        BtcDerivativesService()
        .build_dashboard(
            live_snapshot=LiveSnapshotEnvelope(
                snapshot_state="live",
                options=rows,
                data_timestamp=now,
                data_clock_version=SNAPSHOT_CLOCK_VERSION,
                primary_option_provider="bybit",
            ),
            expiry_mode="fixed",
            expiry="2026-11-27",
        )
        .model_dump(mode="json")
    )


def test_currency_metadata_recovers_without_losing_reading_state_or_market_values(base_url):
    raw = reading()
    raw["data_quality"]["option_currency"].pop("version")
    old, changed = project_cached_option_currency(raw)
    assert changed
    projected = old["options"]["maturity_ladder"][0]
    assert projected["atm_iv"] == 0.5
    assert projected["protection_cost"]["put_protection_cost_pct"] == 0.0125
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
        recover_stale_options(page, state, reading(mark_iv="0.45"))
        button = page.locator(".btc-audit-toggle")
        button.click()
        row = page.locator(".btc-maturity-table tbody tr").filter(has_text="2026-11-27")
        expect(row.locator("td").nth(8)).to_have_text("45%")
        expect(row.locator("td").nth(9)).to_contain_text("1.25%")
        capture_workbench(page, "bybit-catalog-verified-metadata")
        button.focus()
        state["next"] = reading()
        with page.expect_response(
            lambda response: "/api/v1/btc-derivatives/dashboard" in response.url
        ):
            wake_reader(page)
        expect(page.locator("#page-root")).to_have_attribute("data-btc-fetch-state", "idle")
        expect(row.locator("td").nth(8)).to_have_text("50%")
        expect(row.locator("td").nth(9)).to_contain_text("1.25%")
        expect(button).to_be_focused()
        expect(button).to_have_attribute("aria-expanded", "true")
        assert "bybit-native-currency" not in page.locator(".btc-evidence-grid").inner_text()
        capture_workbench(page, "bybit-catalog-metadata-recovered")
        narrow = page.add_style_tag(content="#page-root { max-width: 1100px; }")
        capture_workbench(page, "bybit-catalog-metadata-recovered-narrow")
        assert page.locator("#page-root").evaluate("el => el.scrollWidth <= el.clientWidth")
        narrow.evaluate("el => el.remove()")
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        assert state["refreshes"] == 1
        assert not errors
        browser.close()
