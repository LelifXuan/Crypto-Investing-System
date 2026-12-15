"""Same-source term basis and automatic partial recovery; Browser plugin absent."""

from copy import deepcopy
from datetime import timedelta

from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_btc_deribit_inputs import NOW, inputs, normalized
from test_btc_derivatives_overview_browser import install
from test_workbench_browser_contract import capture_workbench

from app.schemas.btc_derivatives import BtcDerivativesDashboardResponse
from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope
from app.services.btc_derivatives.cached_basis_projection import project_cached_basis
from app.services.btc_derivatives.live_service import _empty_dashboard
from app.services.btc_derivatives.sources.perpetual_retention import retain_perpetuals

BASIS_TITLE = (
    "Deribit BTC/USD 指数 $80,000 · 标记 2026-10-30 00:00 UTC · 指数采集 2026-10-30 00:00 UTC"
)


def reading(rows=None):
    if rows is None:
        raw = inputs()
        dated = raw["future_book"]["result"][1]
        raw["future_book"]["result"].extend(
            [
                {**dated, "instrument_name": "BTC-25DEC26", "mark_price": "81600"},
                {**dated, "instrument_name": "BTC-26MAR27", "mark_price": "84000"},
            ]
        )
        rows = normalized(raw)
    envelope = LiveSnapshotEnvelope(
        snapshot_state="live", data_timestamp=max(r.collected_at for r in rows), perps=rows
    )
    return _empty_dashboard(
        envelope, expiry_mode="fixed", maturity_bucket="60D", window=None, strike_range_pct="30"
    ).model_dump(mode="json")


def test_native_index_reaches_curve_details_and_partial_lkg_without_recombination(base_url):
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
        expect(page.locator("[data-basis-contract]")).to_have_count(3)
        details = page.locator("[data-futures-details]")
        details.locator("summary").click()
        row = details.locator("tbody tr").filter(has_text="BTC-27NOV26")
        basis = row.locator('[data-futures-field="basis_pct"]')
        expect(basis).to_have_text("0.5%")
        expect(basis).to_have_attribute(
            "title",
            BASIS_TITLE,
        )
        expect(row.locator('[data-futures-field="funding_rate"]')).to_have_count(0)
        capture_workbench(page, "deribit-native-index")
        raw = inputs()
        raw.pop("btc_index")
        raw["future_book"].pop("usOut")
        for item in raw["future_book"]["result"]:
            item.update(
                mark_price="90000",
                creation_timestamp=int((NOW + timedelta(minutes=5)).timestamp() * 1000),
            )
        old = normalized()
        fresh = normalized(raw, received={"future_book": NOW + timedelta(minutes=5)})
        kept = retain_perpetuals(fresh, old, as_of=NOW + timedelta(minutes=5), max_age_seconds=7200)
        state["next"] = reading(kept)
        wake_reader(page)
        expect(row.locator('[data-futures-field="mark_price"]')).to_have_text("$90,000")
        expect(basis).to_have_text("—")
        expect(basis).to_have_attribute("data-field-state", "unavailable")
        assert basis.get_attribute("title") is None
        assert details.evaluate("e=>e.open")
        expect(page.locator("[data-basis-contract]")).to_have_count(0)
        state["next"] = reading()
        wake_reader(page)
        expect(page.locator("[data-basis-contract]")).to_have_count(3)
        expect(basis).to_have_attribute("data-field-state", "ready")
        assert details.evaluate("e=>e.open")
        page.set_viewport_size({"width": 1280, "height": 800})
        capture_workbench(page, "deribit-native-index-1280")
        assert not errors
        browser.close()


def test_legacy_wrong_reference_is_withdrawn_and_restored_automatically(base_url):
    data = reading()
    for row in data["futures"]["rows"]:
        row.update(input_contract_version=None, basis_pct=0.9)
    before = deepcopy(data)
    projected, changed = project_cached_basis(data)
    assert changed and data == before
    state = {
        "payload": BtcDerivativesDashboardResponse.model_validate(projected).model_dump(mode="json")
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
        expect(page.locator(".btc-derivatives-page")).not_to_contain_text("90%")
        state["next"] = reading()
        wake_reader(page)
        expect(details).to_be_visible()
        details.locator("summary").click()
        row = details.locator("tbody tr").filter(has_text="BTC-27NOV26")
        expect(row.locator('[data-futures-field="basis_pct"]')).to_have_text("0.5%")
        expect(page.locator("[data-basis-contract]")).to_have_count(3)
        assert details.evaluate("e=>e.open")
        capture_workbench(page, "deribit-index-legacy-recovery")
        assert not errors
        browser.close()
