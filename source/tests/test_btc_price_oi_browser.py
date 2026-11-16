"""Named contract readings supplement the display without voting in its direction."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone

from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_btc_derivatives_overview_browser import finite_chart, install, payload_for
from test_workbench_browser_contract import capture_workbench

from app.schemas.btc_price_oi import PerpPriceOiWindow
from app.services.btc_derivatives.price_oi_pairing import SOURCES


def paired_payload():
    payload = payload_for(price_oi_state="data_insufficient", skew_state="put_skew_high")
    end = datetime(2026, 8, 29, 2, tzinfo=timezone.utc)
    pair = PerpPriceOiWindow(
        provider="bybit",
        oi_field="singleOpenInterest",
        start_at=end - timedelta(days=1),
        end_at=end,
        price_start="100",
        price_end="102",
        oi_start="100",
        oi_end="95",
        source_urls=SOURCES["bybit"],
    )
    payload["futures"]["price_oi"] = pair.model_dump(mode="json")
    return payload


def test_named_24h_reading_keeps_direction_scope_and_recovers_after_gaps(base_url):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        state = {"payload": paired_payload()}
        install(page, state)
        page.goto(f"{base_url}/btc-derivatives-page", wait_until="domcontentloaded")
        original_chart = finite_chart(page)
        title = page.locator("#btc-direction-title")
        expect(title).to_have_text("期权偏空")
        axis = page.locator('[data-axis="futures"]')
        readings = axis.locator(".btc-price-oi-readings")
        expect(readings).to_contain_text("Bybit · BTCUSDT 永续 · 24h")
        expect(readings).to_contain_text("标记价+2%")
        expect(readings).to_contain_text("持仓量-5%")
        expect(readings).to_contain_text("2026-08-28 02:00 至 2026-08-29 02:00 UTC")
        expect(axis).not_to_contain_text("价仓变化数据不足")
        expect(page.locator(".btc-direction-overview")).not_to_contain_text("证据不全")
        capture_workbench(page, "btc-paired-24h-ready")

        changed = deepcopy(state["payload"])
        changed["futures"]["price_oi"].update(availability="stale")
        state["next"] = changed
        wake_reader(page)
        expect(readings).to_contain_text("上次读数")
        expect(readings).to_contain_text("2026-08-29 02:00 UTC")
        capture_workbench(page, "btc-paired-24h-stale")

        # Incompatible product, mismatched clock and absent values remain gaps.
        for damage in ({"product": "COIN_PERPETUAL"}, {"end_at": "2026-08-30T02:00:00Z"}, None):
            changed = paired_payload()
            if damage:
                changed["futures"]["price_oi"].update(damage)
            else:
                changed["futures"]["price_oi"] = None
            state["next"] = changed
            wake_reader(page)
            expect(readings).to_have_count(0)
            expect(axis).to_contain_text("价仓变化数据不足")
            expect(title).to_have_text("期权偏空")

        changed = paired_payload()
        changed["futures"]["price_oi"].update(
            provider="binance_futures", oi_field="sumOpenInterest"
        )
        state["next"] = changed
        wake_reader(page)
        expect(readings).to_contain_text("Binance · BTCUSDT 永续 · 24h")
        expect(title).to_have_text("期权偏空")
        assert finite_chart(page) == original_chart
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        assert not errors
        browser.close()
