"""Original receipt, truthful units and automatic recovery in contract details."""

from copy import deepcopy

from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_btc_derivatives_overview_browser import install
from test_btc_hyperliquid_inputs import NOW, normalized, payload
from test_btc_perpetual_quote_browser import payload as base_payload
from test_workbench_browser_contract import capture_workbench

from app.schemas.btc_derivatives import BtcDerivativesDashboardResponse
from app.services.btc_derivatives.cached_quote_projection import project_cached_quote
from app.services.btc_derivatives.futures_read_model import futures_read_rows, futures_snapshots


def reading(raw=None):
    data = base_payload()
    rows, _ = futures_read_rows(futures_snapshots([normalized(raw)]), as_of=NOW.date())
    old = next(i for i, r in enumerate(data["futures"]["rows"]) if r["exchange"] == "hyperliquid")
    data["futures"]["rows"][old] = rows[0]
    return BtcDerivativesDashboardResponse.model_validate(data).model_dump(mode="json")


def test_hyperliquid_quote_receipt_and_native_quantity_survive_partial_refresh(base_url):
    state = {"payload": reading()}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440}, reduced_motion="reduce")
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        install(page, state)
        response = page.goto(base_url + "/btc-derivatives-page", wait_until="domcontentloaded")
        assert response.status == 200 and page.title()
        expect(page.locator('[data-oi-currency="USDT"]')).to_contain_text("已覆盖 3/4")
        details = page.locator("[data-futures-details]")
        details.locator("summary").click()
        row = details.locator("tbody tr").filter(has_text="Hyperliquid")
        price = row.locator('[data-futures-field="mark_price"]')
        oi = row.locator('[data-futures-field="open_interest_quote"]')
        funding = row.locator('[data-futures-field="funding_rate"]')
        expect(price).to_have_text("80,000.12 USDT")
        expect(price).to_have_attribute("title", "采集 2026-10-30 00:00 UTC")
        expect(oi).to_contain_text("USDT")
        expect(funding).to_contain_text("0.00125%")
        expect(funding).to_contain_text("/1h")
        expect(row.locator('[data-futures-field="basis_pct"]')).to_have_attribute(
            "title", "相对预言机 · 采集 2026-10-30 00:00 UTC"
        )
        capture_workbench(page, "hyperliquid-quote-and-receipt")
        raw = payload()
        raw[1][1]["markPx"] = None
        state["next"] = reading(raw)
        wake_reader(page)
        expect(row.locator('[data-futures-field="native_open_interest"]')).to_have_text("12.12 BTC")
        expect(price).to_have_text("—")
        assert details.evaluate("e=>e.open")
        state["next"] = reading()
        wake_reader(page)
        expect(price).to_have_text("80,000.12 USDT")
        expect(oi).to_contain_text("USDT")
        assert details.evaluate("e=>e.open")
        page.set_viewport_size({"width": 1280, "height": 800})
        capture_workbench(page, "hyperliquid-quote-and-receipt-1280")
        assert not errors
        browser.close()


def test_hyperliquid_legacy_usd_readout_is_withdrawn_then_recovers_without_controls(base_url):
    data = reading()
    row = next(r for r in data["futures"]["rows"] if r["exchange"] == "hyperliquid")
    row.update(
        input_contract_version=None,
        quote_currency=None,
        oi_currency=None,
        open_interest_usd="999999999",
        open_interest_quote=None,
    )
    original = deepcopy(data)
    data, changed = project_cached_quote(data)
    assert changed and original["futures"]["rows"] != data["futures"]["rows"]
    state = {
        "payload": BtcDerivativesDashboardResponse.model_validate(data).model_dump(mode="json")
    }
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440}, reduced_motion="reduce")
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        install(page, state)
        page.goto(base_url + "/btc-derivatives-page", wait_until="domcontentloaded")
        details = page.locator("[data-futures-details]")
        expect(page.locator(".btc-warming-panel")).to_contain_text("暂无可展示")
        expect(details).to_have_count(0)
        expect(page.locator("[data-basis-contract]")).to_have_count(0)
        expect(page.locator(".btc-derivatives-page")).not_to_contain_text("999,999,999")
        state["next"] = reading()
        wake_reader(page)
        expect(details).to_be_visible()
        details.locator("summary").click()
        row = details.locator("tbody tr").filter(has_text="Hyperliquid")
        expect(row.locator('[data-futures-field="open_interest_quote"]')).to_contain_text("USDT")
        expect(row).not_to_contain_text("含旧值")
        assert details.evaluate("e=>e.open")
        capture_workbench(page, "hyperliquid-legacy-recovered")
        assert not errors
        browser.close()
