"""Synthetic real wire shapes through production DTO; Browser plugin unavailable."""

from copy import deepcopy

import pytest
from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_btc_derivatives_overview_browser import install
from test_btc_history_inputs import AS_OF, inputs
from test_btc_native_history_browser import chart
from test_btc_perpetual_inputs import bitget_payload, okx_payload
from test_btc_perpetual_quote_contract import NOW, bybit_payload
from test_workbench_browser_contract import capture_workbench, reveal_tools

from app.schemas.btc_derivatives import BtcDerivativesDashboardResponse
from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope
from app.services.btc_derivatives.cached_quote_projection import project_cached_quote
from app.services.btc_derivatives.live_service import _empty_dashboard
from app.services.btc_derivatives.sources.adapters import AdapterResult, PublicProviderAdapter
from app.services.btc_derivatives.sources.history_inputs import normalize_binance_history
from app.services.btc_derivatives.sources.registry import PROVIDER_REGISTRY


def payload():
    sources = {
        "bybit": {"linear_tickers": bybit_payload()},
        "bitget": bitget_payload(),
        "okx": okx_payload(),
    }
    rows = []
    for key, spec in PROVIDER_REGISTRY.items():
        result = AdapterResult(provider=key)
        data = sources.get(key, {})
        PublicProviderAdapter(spec, None, None)._normalize(
            data, result, received_at={name: NOW for name in data}
        )
        rows.extend(result.perps)
    envelope = LiveSnapshotEnvelope(
        snapshot_state="live",
        data_timestamp=NOW,
        perps=rows,
        price_history=normalize_binance_history(inputs(), as_of=AS_OF),
    )
    return _empty_dashboard(
        envelope, expiry_mode="fixed", maturity_bucket="60D", window=None, strike_range_pct="30"
    ).model_dump(mode="json")


def test_three_provider_quote_units_side_and_partial_recovery_keep_reading_state(base_url):
    state = {"payload": payload()}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440}, reduced_motion="reduce")
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        install(page, state)
        assert (
            page.goto(base_url + "/btc-derivatives-page", wait_until="domcontentloaded").status
            == 200
        )
        chart(page)
        usd = page.locator('[data-oi-currency="USD"]')
        usdt = page.locator('[data-oi-currency="USDT"]')
        expect(usd).to_contain_text("已覆盖 1/2")
        expect(usdt).to_contain_text("已覆盖 2/4")
        details = page.locator("[data-futures-details]")
        details.locator("summary").click()
        expect(details.locator("tbody tr")).to_have_count(7)
        bybit = details.locator("tbody tr").filter(has_text="Bybit")
        expect(bybit.locator('[data-futures-field="open_interest_quote"]')).to_have_text(
            "1,600,000.12 USDT"
        )
        okx = details.locator("tbody tr").filter(has_text="BTC-USDT-SWAP")
        expect(okx.locator('[data-futures-field="mark_price"]')).to_have_text("80,001.01 USDT")
        expect(okx.locator('[data-futures-field="open_interest_usd"]')).to_have_text("$9,876,543")
        capture_workbench(page, "perpetual-currency-and-side")
        legacy = deepcopy(state["payload"])
        row = next(r for r in legacy["futures"]["rows"] if r["exchange"] == "bybit")
        row.update(
            input_contract_version=None, open_interest_usd="999999999", open_interest_quote=None
        )
        projected, changed = project_cached_quote(legacy)
        assert changed
        state["next"] = BtcDerivativesDashboardResponse.model_validate(projected).model_dump(
            mode="json"
        )
        wake_reader(page)
        expect(page.locator(".btc-warming-panel")).to_contain_text("暂无可展示")
        expect(details).to_have_count(0)
        expect(usdt).to_have_count(0)
        expect(page.locator(".btc-derivatives-page")).not_to_contain_text("999,999,999")
        state["next"] = payload()
        wake_reader(page)
        expect(usdt).to_contain_text("已覆盖 2/4")
        if not details.evaluate("e=>e.open"):
            details.locator("summary").click()
        expect(bybit.locator('[data-futures-field="open_interest_quote"]')).to_have_text(
            "1,600,000.12 USDT"
        )
        page.set_viewport_size({"width": 1280, "height": 800})
        capture_workbench(page, "perpetual-currency-and-side-1280")
        reveal_tools(page)
        page.locator('[data-page-link="knowledge-base"]').click()
        page.wait_for_url("**/knowledge-page")
        expect(page.locator("[data-futures-details]")).to_have_count(0)
        assert not errors
        browser.close()


@pytest.mark.parametrize("kind", ["quote", "pair"])
def test_readable_facts_without_charts_hide_on_transport_failure_and_recover(base_url, kind):
    from test_btc_price_oi_browser import paired_payload

    data = payload()
    data["futures"]["metrics"] = {}
    for row in data["futures"]["rows"]:
        for field in (
            "mark_price",
            "funding_rate",
            "open_interest_usd",
            "open_interest_quote",
            "native_open_interest",
            "basis_pct",
        ):
            row[field] = None
    if kind == "quote":
        next(row for row in data["futures"]["rows"] if row["exchange"] == "bybit")["mark_price"] = (
            "80000"
        )
    else:
        named = paired_payload()
        data["data_timestamp"] = named["data_timestamp"]
        data["futures"]["price_oi"] = named["futures"]["price_oi"]
    for area in ("futures", "options"):
        for value in data[area]["charts"].values():
            value.update(status="data_insufficient", labels=[], datasets=[])
    state = {"payload": data, "fail": False}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440}, reduced_motion="reduce")
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        install(page, state)

        def failing_read(route):
            if state["fail"] and route.request.method == "GET":
                state["failures"] = state.get("failures", 0) + 1
                route.fulfill(status=503, json={"detail": "verification transport failure"})
            else:
                route.fallback()

        page.route("**/api/v1/btc-derivatives/dashboard**", failing_read)
        assert (
            page.goto(base_url + "/btc-derivatives-page", wait_until="domcontentloaded").status
            == 200
        )
        details = page.locator("[data-futures-details]")
        expect(details).to_be_visible()
        details.locator("summary").click()
        target = (
            details.locator("tr")
            .filter(has_text="Bybit")
            .locator('[data-futures-field="mark_price"]')
            if kind == "quote"
            else page.locator(".btc-price-oi-readings")
        )
        expect(target).to_contain_text("80,000 USDT" if kind == "quote" else "标记价+2%")
        before = target.text_content()
        state["fail"] = True
        wake_reader(page)
        expect(page.locator(".btc-warming-panel")).to_contain_text("暂无可展示")
        expect(target).to_have_count(0)
        assert state.get("failures", 0) and not state.get("refreshes", 0)
        state["fail"] = False
        wake_reader(page)
        expect(details).to_be_visible()
        if not details.evaluate("e=>e.open"):
            details.locator("summary").click()
        expect(target).to_have_text(before)
        capture_workbench(page, f"readable-{kind}-without-charts-recovered")
        assert not errors
        browser.close()
