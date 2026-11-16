"""Browser plugin unavailable; repository Playwright with owned backend fixtures."""

from datetime import datetime, timedelta, timezone

from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_btc_derivatives_overview_browser import install
from test_workbench_browser_contract import capture_workbench

from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope
from app.services.btc_derivatives.cached_option_currency import project_cached_option_currency
from app.services.btc_derivatives.service import BtcDerivativesService
from app.services.btc_derivatives.snapshot_clock import SNAPSHOT_CLOCK_VERSION
from app.services.btc_derivatives.sources.normalizer import normalize_bybit_options


def reading():
    now = datetime.now(timezone.utc)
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
                "markIv": "0.5",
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
    fresh = reading()
    fresh["data_quality"]["option_currency"].pop("version")
    old, changed = project_cached_option_currency(fresh)
    assert changed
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
        button = page.locator(".btc-audit-toggle")
        button.click()
        row = page.locator(".btc-maturity-table tbody tr").filter(has_text="2026-11-27")
        expect(row.locator("td").nth(8)).to_have_text("50%")
        expect(row.locator("td").nth(9)).to_contain_text("1.25%")
        capture_workbench(page, "bybit-catalog-legacy-metadata")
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
        page.set_viewport_size({"width": 1280, "height": 800})
        capture_workbench(page, "bybit-catalog-metadata-recovered-1280")
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        assert not errors
        browser.close()
