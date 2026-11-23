"""Raw Binance metadata -> existing read model -> native period display/recovery.

Synthetic source fixtures; Browser plugin unavailable, repository Playwright.
"""

from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_btc_binance_funding import NOW, TS, premium
from test_btc_derivatives_overview_browser import install
from test_btc_history_inputs import AS_OF, inputs
from test_btc_native_history_browser import chart
from test_workbench_browser_contract import capture_workbench, reveal_tools

from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope
from app.services.btc_derivatives.live_service import _empty_dashboard
from app.services.btc_derivatives.sources.adapters import AdapterResult, PublicProviderAdapter
from app.services.btc_derivatives.sources.history_inputs import normalize_binance_history
from app.services.btc_derivatives.sources.registry import PROVIDER_REGISTRY


def payload(hours, rate="0.0001"):
    result = AdapterResult(provider="binance_futures")
    adapter = PublicProviderAdapter(PROVIDER_REGISTRY["binance_futures"], None, None)
    adapter._normalize(
        {
            "premium_index": premium(lastFundingRate=rate),
            "funding_info": [{"symbol": "BTCUSDT", "fundingIntervalHours": hours}] if hours else [],
            "open_interest": {"symbol": "BTCUSDT", "openInterest": "100", "time": TS},
        },
        result,
        received_at={"premium_index": NOW, "funding_info": NOW, "open_interest": NOW},
    )
    source = LiveSnapshotEnvelope(
        snapshot_state="live",
        data_timestamp=NOW,
        perps=result.perps,
        price_history=normalize_binance_history(inputs(), as_of=AS_OF),
    )
    return _empty_dashboard(
        source, expiry_mode="fixed", maturity_bucket="60D", window=None, strike_range_pct="30"
    ).model_dump(mode="json")


def test_explicit_binance_period_and_missing_metadata_recover_without_manual_operation(base_url):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440}, reduced_motion="reduce")
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        state = {"payload": payload(8)}
        install(page, state)
        assert (
            page.goto(base_url + "/btc-derivatives-page", wait_until="domcontentloaded").status
            == 200
        )
        chart(page)
        details = page.locator("[data-futures-details]")
        details.locator("summary").click()
        cell = (
            details.locator("tr")
            .filter(has_text="Binance")
            .locator('[data-futures-field="funding_rate"]')
        )
        expect(cell).to_contain_text("/8h")
        expect(cell.locator("[data-funding-value]")).to_have_text("0.01%")
        assert (
            state["payload"]["futures"]["metrics"]["funding_comparison"]["included_contracts"] == 1
        )
        for hours, expected, rate in [
            (4, "/4h", "0.0001"),
            (None, "周期未确认", "0.0001"),
            (8, "/8h", "0"),
        ]:
            state["next"] = payload(hours, rate)
            wake_reader(page)
            expect(cell).to_contain_text(expected)
            expect(cell.locator("[data-funding-value]")).to_have_text(
                "0%" if rate == "0" else "0.01%"
            )
            assert details.evaluate("e=>e.open")
            assert state["payload"]["futures"]["metrics"]["funding_comparison"][
                "included_contracts"
            ] == (1 if hours == 8 else 0)
        assert page.locator("#btc-refresh").count() == 0
        chart(page)
        capture_workbench(page, "binance-explicit-funding-period")
        reveal_tools(page)
        page.locator('[data-page-link="knowledge-base"]').click()
        page.wait_for_url("**/knowledge-page")
        expect(page.locator("[data-futures-details]")).to_have_count(0)
        assert not errors
        browser.close()
