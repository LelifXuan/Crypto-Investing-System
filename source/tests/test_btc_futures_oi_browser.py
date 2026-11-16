"""Production REST layout must mount the OI table without private aux fields.

Browser plugin not available; repository Playwright on the owned gate backend.
Flow: cold render -> exact decimal money shown -> legacy OI missing -> refresh.
"""

from copy import deepcopy
from datetime import UTC, datetime

import pytest
from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_btc_deribit_inputs import inputs as deribit_inputs
from test_btc_deribit_inputs import normalized as deribit_normalized
from test_btc_derivatives_api import _live_envelope
from test_command_palette_browser_contract import fixture_api
from test_workbench_browser_contract import BASE_URL, capture_workbench

from app.services.btc_derivatives.service import BtcDerivativesService


@pytest.mark.parametrize("width,height", [(2560, 1440), (1280, 800)])
@pytest.mark.parametrize("fallback", [False, True])
def test_oi_rows_render_from_rest_sections_and_recover_after_refresh(width, height, fallback):
    envelope = _live_envelope()
    at = envelope.data_timestamp
    millis = int(at.timestamp() * 1000)
    raw = deribit_inputs()
    raw["future_book"]["result"] = [raw["future_book"]["result"][0]]
    raw["future_book"]["result"][0].update(
        creation_timestamp=millis,
        mark_price="65000",
        open_interest="6100000000",
        funding_8h="0.0001",
    )
    raw["future_book"]["usOut"] = millis * 1000
    raw["btc_index"]["usOut"] = millis * 1000
    raw["btc_index"]["result"]["index_price"] = "65000"
    # Exercise actual USD ownership, rather than an unverified legacy USDT conversion.
    envelope.perps = deribit_normalized(raw, received={"future_book": at, "btc_index": at})
    current = (
        BtcDerivativesService()
        .build_dashboard(
            live_snapshot=envelope,
        )
        .model_dump(mode="json")
    )
    assert all("auxRenderers" not in row for row in current["chart_layout"]["sections"])
    assert current["futures"]["rows"][0]["open_interest_usd"] == "6100000000"
    if fallback:
        current["chart_layout"] = None
    missing = deepcopy(current)
    missing["futures"]["rows"][0]["open_interest_usd"] = None
    missing["futures"]["rows"][0]["funding_rate"] = None
    native_only = deepcopy(missing)
    missing["futures"]["rows"][0]["native_open_interest"] = None
    state = {"payload": current, "refreshes": 0}

    def route_api(route):
        url = route.request.url
        if "/btc-derivatives/dashboard/refresh" in url:
            state["refreshes"] += 1
            state["payload"] = current
            route.fulfill(json={"status": "success"})
        elif "/btc-derivatives/dashboard" in url:
            route.fulfill(json=state["payload"])
        else:
            fixture_api(route)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/api/v1/**", route_api)
        response = page.goto(BASE_URL + "/btc-derivatives-page")
        assert response.status == 200
        page.locator("[data-futures-details] > summary").click()
        rows = page.locator('[data-chart-section="futures"] .btc-table tbody tr')
        expect(rows).to_have_count(1)
        oi = rows.first.locator("td").nth(2)
        expect(oi).to_have_text("$6,100,000,000")
        expect(rows.first.locator('[data-futures-field="oi_change_pct"]')).to_have_count(0)
        expect(rows.first.locator("[data-funding-value]")).to_have_text("0.01%")
        state["payload"] = native_only
        page.reload()
        page.locator("[data-futures-details] > summary").click()
        expect(oi).to_have_text("6,100,000,000 USD")
        expect(oi).to_have_attribute("data-futures-field", "native_open_interest")
        state["payload"] = missing
        page.reload()
        page.locator("[data-futures-details] > summary").click()
        expect(oi).to_have_text("—")
        expect(rows.first.locator('[data-futures-field="funding_rate"]')).to_have_text("—")
        # The collector publishes corrected data; a visible page only reads it.
        state["payload"] = deepcopy(current)
        state["payload"]["generated_at"] = datetime.now(UTC).isoformat()
        wake_reader(page)
        expect(oi).to_have_text("$6,100,000,000")
        assert state["refreshes"] == 0
        assert not errors
        capture_workbench(page, f"futures-oi-{width}-fallback-{fallback}")
        browser.close()
