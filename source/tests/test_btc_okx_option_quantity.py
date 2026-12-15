"""OI arrives through its own endpoint, with independently checked BTC units."""

from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope
from app.services.btc_derivatives.cached_option_quantity import project_cached_option_quantity
from app.services.btc_derivatives.option_quantity import (
    QUANTITY_VERSION,
    catalogue_gap,
    current_quantity,
    quantity_coverage,
    quarantine_okx_quantity,
    verified_quantity_history,
)
from app.services.btc_derivatives.service import BtcDerivativesService
from app.services.btc_derivatives.snapshot_clock import chart_clock
from app.services.btc_derivatives.sources.adapters import AdapterResult, PublicProviderAdapter
from app.services.btc_derivatives.sources.registry import PROVIDER_REGISTRY

NOW = datetime(2026, 10, 30, 2, tzinfo=timezone.utc)
SYMBOL = "BTC-USD-261127-80000-P"


def ms(value):
    return str(int(value.timestamp() * 1000))


def inputs():
    metadata = {
        "instId": SYMBOL,
        "instType": "OPTION",
        "instFamily": "BTC-USD",
        "ctType": "inverse",
        "ctVal": "1",
        "ctMult": "0.01",
        "ctValCcy": "BTC",
        "settleCcy": "BTC",
        "state": "live",
        "stk": "80000",
        "optType": "P",
        "expTime": ms(datetime(2026, 11, 27, 8, tzinfo=timezone.utc)),
    }
    ticker = {
        "instId": SYMBOL,
        "instType": "OPTION",
        "bidPx": "0.01",
        "askPx": "0.0102",
        "ts": ms(NOW - timedelta(seconds=20)),
        "vol24h": "200",
        "volCcy24h": "2",
        "oi": "999999",
    }
    summary = {
        "instId": SYMBOL,
        "markVol": "0.5",
        "deltaBS": "-0.25",
        "fwdPx": "81000",
        "ts": ms(NOW - timedelta(seconds=10)),
    }
    oi = {
        "instId": SYMBOL,
        "instType": "OPTION",
        "oi": "50",
        "oiCcy": "0.5",
        "oiUsd": "40000",
        "ts": ms(NOW),
    }
    raw = {
        name: {"code": "0", "data": [item]}
        for name, item in (
            ("option_instruments", metadata),
            ("option_tickers", ticker),
            ("option_summary", summary),
            ("option_open_interest", oi),
            ("index_usd", {"instId": "BTC-USD", "idxPx": "80000", "ts": ticker["ts"]}),
        )
    }
    receipts = {
        "option_instruments": NOW - timedelta(hours=1),
        "option_tickers": NOW - timedelta(seconds=18),
        "option_summary": NOW - timedelta(seconds=8),
        "option_open_interest": NOW + timedelta(seconds=2),
        "index_usd": NOW - timedelta(seconds=18),
    }
    return raw, receipts


def normalize(raw=None, receipts=None):
    initial, clocks = inputs()
    result = AdapterResult(provider="okx")
    PublicProviderAdapter(PROVIDER_REGISTRY["okx"], None, None)._normalize(
        initial if raw is None else raw,
        result,
        received_at=clocks if receipts is None else receipts,
    )
    return result.options


def dashboard(rows=None):
    return BtcDerivativesService().build_dashboard(
        live_snapshot=LiveSnapshotEnvelope(
            snapshot_state="live",
            options=rows or normalize(),
            data_timestamp=NOW,
            primary_option_provider="okx",
        ),
        expiry_mode="fixed",
        expiry="2026-11-27",
    )


def test_fixed_btc_family_endpoint_reuses_existing_collector_and_ttl():
    endpoint = next(
        e for e in PROVIDER_REGISTRY["okx"].endpoints if e.name == "option_open_interest"
    )
    assert endpoint.path == "/api/v5/public/open-interest"
    assert endpoint.params == {"instType": "OPTION", "instFamily": "BTC-USD"}
    assert endpoint.ttl_seconds == 120 and endpoint.capability == "options"


def test_native_contracts_convert_to_btc_without_using_ticker_oi_or_usd_amount():
    row = normalize()[0]
    assert row.open_interest == Decimal("0.5") and row.volume_24h == Decimal("2")
    assert row.quantity.open_interest_contracts == 50 and row.quantity.volume_contracts == 200
    assert row.quantity.contract_multiplier == Decimal("0.01")
    assert row.quantity.open_interest_source == "option_open_interest.oiCcy"
    assert current_quantity(row) and quantity_coverage([row])["available_count"] == 1
    assert row.model_dump(mode="json")["open_interest"] == "0.5"
    assert row.model_dump(mode="json")["quantity"]["contract_multiplier"] == "0.01"


def test_raw_clocks_remain_independent_and_oi_cannot_retime_iv_or_model():
    row = normalize()[0]
    assert row.native_quote_at == NOW - timedelta(seconds=20)
    assert row.valuation_at == NOW - timedelta(seconds=10)
    assert row.quantity.open_interest_at == NOW and row.observed_at == NOW
    assert row.collected_at == NOW + timedelta(seconds=2)
    assert chart_clock("strike_surface", {}, options=[row], as_of=NOW) == NOW
    assert chart_clock("term_structure", {}, options=[row], as_of=NOW) == NOW - timedelta(
        seconds=10
    )


@pytest.mark.parametrize(
    "name,key", [("option_open_interest", "oiCcy"), ("option_tickers", "volCcy24h")]
)
def test_documented_contract_conversion_fills_only_missing_coin_field(name, key):
    raw, receipts = inputs()
    raw[name]["data"][0].pop(key)
    row = normalize(raw, receipts)[0]
    assert row.open_interest == Decimal("0.50") and row.volume_24h == Decimal("2.00")
    assert current_quantity(row)


@pytest.mark.parametrize("value", ["9", True, "NaN", "-1", "bad"])
def test_present_invalid_or_conflicting_coin_does_not_fall_back_to_contracts(value):
    raw, receipts = inputs()
    raw["option_open_interest"]["data"][0]["oiCcy"] = value
    row = normalize(raw, receipts)[0]
    assert row.open_interest is None and row.volume_24h == 2 and row.iv == 0.5
    assert row.bid == 800 and quantity_coverage([row])["status"] == "partial"


@pytest.mark.parametrize(
    "changes",
    [
        {"instType": "SWAP"},
        {"ts": ms(NOW + timedelta(seconds=33))},
        {"ts": ms(NOW - timedelta(seconds=121))},
        {"instId": "ETH-USD-261127-80000-P"},
    ],
)
def test_wrong_product_identity_or_clock_never_enters_oi(changes):
    raw, receipts = inputs()
    raw["option_open_interest"]["data"][0].update(changes)
    assert normalize(raw, receipts)[0].open_interest is None


@pytest.mark.parametrize(
    "changes",
    [
        {"ctType": "linear"},
        {"ctMult": ""},
        {"ctValCcy": "USD"},
        {"state": "suspend"},
        {"settleCcy": "USDT"},
        {"instFamily": "BTC-USD_UM"},
        {"stk": "81000"},
    ],
)
def test_catalogue_unit_cannot_be_guessed_from_symbol_or_stablecoin(changes):
    raw, receipts = inputs()
    raw["option_instruments"]["data"][0].update(changes)
    row = normalize(raw, receipts)[0]
    assert row.open_interest is row.volume_24h is None and row.iv == 0.5 and row.bid == 800


@pytest.mark.parametrize("age", [21601, -31])
def test_catalogue_retains_own_ttl_and_never_borrows_fetch_time(age):
    raw, receipts = inputs()
    receipts["option_instruments"] = receipts["option_open_interest"] - timedelta(seconds=age)
    assert normalize(raw, receipts)[0].open_interest is None


def test_conflicting_duplicates_do_not_use_response_order_or_clear_valid_quotes():
    raw, receipts = inputs()
    raw["option_open_interest"]["data"].append(
        {**raw["option_open_interest"]["data"][0], "oiCcy": "1"}
    )
    rows = normalize(raw, receipts)
    assert rows[0].open_interest is None and rows[0].volume_24h == 2
    raw["option_open_interest"]["data"].reverse()
    assert normalize(raw, receipts)[0].open_interest is None


def test_missing_endpoint_retains_prices_iv_volume_and_marks_source_partial():
    raw, receipts = inputs()
    raw.pop("option_open_interest")
    receipts.pop("option_open_interest")
    row = normalize(raw, receipts)[0]
    assert row.open_interest is None and row.volume_24h == 2 and row.iv == 0.5 and row.bid == 800
    assert quantity_coverage([row])["status"] == "partial" and current_quantity(row)


@pytest.mark.parametrize("old", ["option_open_interest", "option_tickers"])
def test_quantity_fields_validate_catalogue_timing_independently(old):
    raw, receipts = inputs()
    receipts[old] = NOW - timedelta(hours=2)
    raw[old]["data"][0]["ts"] = ms(receipts[old])
    row = normalize(raw, receipts)[0]
    if old == "option_open_interest":
        assert row.open_interest is None and row.volume_24h == 2
    else:
        assert row.open_interest == Decimal("0.5") and row.volume_24h is None
    assert current_quantity(row) and row.iv == 0.5


def test_true_zero_oi_is_available_but_never_an_arbitrary_wall_or_max_pain():
    raw, receipts = inputs()
    raw["option_open_interest"]["data"][0].update(oi="0", oiCcy="0")
    row = normalize(raw, receipts)[0]
    assert row.open_interest == 0 and quantity_coverage([row])["available_count"] == 1
    result = dashboard([row])
    assert result.options.walls["put_wall_strike"] is None
    assert result.options.max_pain["strike"] is None


def test_decimal_quantities_and_clock_proof_reach_api_and_chart_units():
    result = dashboard()
    side = result.options.chain[0].put
    assert side.open_interest == Decimal("0.5") and side.quantity.open_interest_at == NOW
    assert result.options.quantity_currency == "BTC"
    chart = result.options.charts["strike_surface"]
    assert chart.axes["y_oi"].unit == "BTC"
    assert next(d for d in chart.datasets if d.label == "Put OI").data == [0.5]
    assert result.data_quality.option_quantity["version"] == QUANTITY_VERSION


def test_max_pain_payout_uses_btc_exposure_instead_of_raw_contract_count():
    raw, receipts = inputs()
    for name in ("option_instruments", "option_tickers", "option_summary", "option_open_interest"):
        item = deepcopy(raw[name]["data"][0])
        item["instId"] = "BTC-USD-261127-75000-C"
        if name == "option_instruments":
            item.update(stk="75000", optType="C")
        if name == "option_summary":
            item["deltaBS"] = "0.25"
        if name == "option_open_interest":
            item.update(oi="100", oiCcy="1")
        raw[name]["data"].append(item)
    result = dashboard(normalize(raw, receipts))
    assert result.options.max_pain["strike"] == 75000
    assert result.options.max_pain["total_payout"] == 2500  # 0.5 BTC × 5,000 USD/BTC.


@pytest.mark.asyncio
async def test_publication_records_quantity_contract_and_never_rewrites_old_archive(tmp_path):
    from app.services.btc_derivatives.archive import DerivativesArchive
    from app.services.btc_derivatives.live_service import BtcDerivativesLiveService
    from app.services.btc_derivatives.sources.cache import LiveSourceCache

    archive = DerivativesArchive(tmp_path / "archive")
    cache = LiveSourceCache(tmp_path / "cache")
    archive.append(
        provider="derived",
        underlying="BTC",
        data_type="daily_metrics",
        captured_at=NOW - timedelta(days=1),
        records=[
            {
                "timestamp": (NOW - timedelta(days=1)).isoformat(),
                "source_provider": "okx",
                "put_call_oi_ratio": 4,
                "call_wall_strike": 90000,
            }
        ],
    )
    originals = {path: path.read_bytes() for path in (tmp_path / "archive").rglob("*.gz")}
    envelope = LiveSnapshotEnvelope(
        snapshot_state="live",
        options=normalize(),
        data_timestamp=NOW,
        primary_option_provider="okx",
    )
    reader = BtcDerivativesLiveService(
        collector=SimpleNamespace(
            snapshot=AsyncMock(return_value=envelope), archive=archive, cache=cache
        )
    )
    reader._publish_dashboard = AsyncMock()
    await reader.dashboard(force=True)
    newest = max(
        archive.read_records(data_type="daily_metrics", underlying="BTC"),
        key=lambda item: item["timestamp"],
    )
    assert newest["option_quantity_contract_version"] == QUANTITY_VERSION
    assert cache.read_history()[0]["option_quantity_contract_version"] == QUANTITY_VERSION
    assert all(path.read_bytes() == content for path, content in originals.items())


def test_old_normalized_cache_with_fake_ticker_oi_is_quarantined_without_mutation():
    row = normalize()[0].model_copy(update={"quantity": None, "open_interest": Decimal(999)})
    original = row.model_dump(mode="json")
    envelope = LiveSnapshotEnvelope(snapshot_state="live", options=[row.model_copy(deep=True)])
    quarantine_okx_quantity(envelope)
    assert row.model_dump(mode="json") == original
    assert envelope.options[0].open_interest is envelope.options[0].volume_24h is None
    assert envelope.options[0].iv == 0.5 and envelope.options[0].bid == 800


def test_version_marker_cannot_validate_incoherent_stored_quantity():
    row = normalize()[0]
    row.quantity = row.quantity.model_copy(update={"contract_multiplier": Decimal(1)})
    assert not current_quantity(row)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["missing_oi", "zero_oi", "other_complete", "empty"])
async def test_collector_retains_independent_options_and_existing_complete_source_priority(
    tmp_path, monkeypatch, mode
):
    from test_btc_option_iv import quote

    from app.core.config import settings
    from app.services.btc_derivatives.sources.cache import LiveSourceCache
    from app.services.btc_derivatives.sources.collector import LiveCollector

    raw, receipts = inputs()
    if mode == "missing_oi":
        raw.pop("option_open_interest")
    elif mode == "zero_oi":
        raw["option_open_interest"]["data"][0].update(oi="0", oiCcy="0")
    rows = [] if mode == "empty" else normalize(raw, receipts)
    cache = LiveSourceCache(tmp_path / "cache")
    reader = LiveCollector(cache=cache)
    monkeypatch.setattr(settings, "btc_derivatives_live_enabled", True)
    reader.adapters = {
        "okx": SimpleNamespace(
            collect=AsyncMock(return_value=AdapterResult(provider="okx", options=rows))
        )
    }
    if mode == "other_complete":
        reader.adapters["deribit"] = SimpleNamespace(
            collect=AsyncMock(return_value=AdapterResult(provider="deribit", options=[quote()]))
        )
    reader.statuses = Mock(return_value=[])
    result = await reader.collect()
    if mode == "empty":
        assert result.options == [] and result.primary_option_provider is None
    else:
        assert result.options and result.primary_option_provider == (
            "deribit" if mode == "other_complete" else "okx"
        )
        assert result.options[0].iv is not None


def test_partial_history_does_not_leave_legacy_oi_plotted_without_proof_points():
    payload = dashboard().model_dump(mode="json")
    payload["data_quality"].pop("option_quantity")
    payload["options"]["charts"]["key_levels_history"] = {
        "status": "ok",
        "datasets": [{"label": "Call Wall", "data": [80000]}, {"label": "Spot", "data": [81000]}],
        "metadata": {"points": []},
    }
    view, changed = project_cached_option_quantity(payload)
    assert changed
    assert view["options"]["charts"]["key_levels_history"]["datasets"][0]["data"] == [None]
    assert view["options"]["charts"]["key_levels_history"]["datasets"][1]["data"] == [81000]


def test_old_published_oi_and_pcr_are_withdrawn_but_iv_prices_and_costs_remain():
    payload = dashboard().model_dump(mode="json")
    payload["data_quality"].pop("option_quantity")
    before = deepcopy(payload)
    view, changed = project_cached_option_quantity(payload)
    assert changed and payload == before
    side = view["options"]["chain"][0]["put"]
    assert side["open_interest"] is None and side["volume_24h"] is None
    assert side["iv"] == 0.5 and side["bid"] == "800.00"
    assert view["options"]["maturity_ladder"][0]["max_pain"] is None
    assert (
        view["options"]["maturity_ladder"][0]["protection_cost"]["put_protection_cost_pct"]
        == 0.0101
    )
    assert view["options"]["metrics"]["put_call_ratios"] == {}


def test_current_page_identity_and_legacy_history_are_projected_read_only():
    payload = dashboard().model_dump(mode="json")
    view, changed = project_cached_option_quantity(payload)
    assert not changed and view is payload
    history = [
        {
            "source_provider": "okx",
            "call_wall_strike": 80000,
            "atm_iv": 0.5,
            "put_call_oi_ratio": 0,
        },
        {"source_provider": "deribit", "call_wall_strike": 80000},
    ]
    before = deepcopy(history)
    view = verified_quantity_history(history)
    assert history == before and view[0]["call_wall_strike"] is None and view[0]["atm_iv"] == 0.5
    assert view[0]["put_call_oi_ratio"] is None and view[1]["call_wall_strike"] == 80000


def test_catalogue_gap_is_bounded_to_active_inverse_btc_and_old_cache():
    raw, receipts = inputs()
    assert not catalogue_gap(raw, receipts, as_of=NOW)
    raw["option_instruments"]["data"] = []
    assert catalogue_gap(raw, receipts, as_of=NOW)
    for age in (0, 59, 21601):
        assert not catalogue_gap(
            raw, {**receipts, "option_instruments": NOW - timedelta(seconds=age)}, as_of=NOW
        )
    raw["option_tickers"]["data"][0]["instId"] = "BTC-USD_UM-261127-80000-P"
    assert not catalogue_gap(raw, receipts, as_of=NOW)
    raw["option_tickers"]["data"][0]["instId"] = "BTC-USD-261029-80000-P"
    assert not catalogue_gap(raw, receipts, as_of=NOW)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [False, True])
async def test_new_listing_refetches_one_catalogue_and_failure_does_not_clear_prices(
    tmp_path, failure
):
    from dataclasses import replace

    from app.services.btc_derivatives.sources.cache import LiveSourceCache

    raw, receipts = inputs()
    now = datetime.now(timezone.utc)
    shift = now - NOW
    # Move the listed contract with the receipts so it is still active at collection.
    expiry = (now + timedelta(days=28)).replace(hour=8, minute=0, second=0, microsecond=0)
    active_symbol = f"BTC-USD-{expiry:%y%m%d}-80000-P"
    for payload in raw.values():
        for row in payload["data"]:
            if row["instId"] == SYMBOL:
                row["instId"] = active_symbol
            if "ts" in row:
                row["ts"] = ms(datetime.fromtimestamp(int(row["ts"]) / 1000, timezone.utc) + shift)
    raw["option_instruments"]["data"][0]["expTime"] = ms(expiry)
    receipts = {name: at + shift for name, at in receipts.items()}
    complete = deepcopy(raw["option_instruments"])
    raw["option_instruments"]["data"] = []
    spec = replace(
        PROVIDER_REGISTRY["okx"],
        endpoints=tuple(e for e in PROVIDER_REGISTRY["okx"].endpoints if e.name in raw),
    )
    adapter = PublicProviderAdapter(spec, None, LiveSourceCache(tmp_path))

    async def fetch(endpoint, **kwargs):
        if kwargs.get("invalid_cache"):
            return (
                (None, None, "network unavailable", None) if failure else (complete, 1, None, now)
            )
        return raw[endpoint.name], 0, None, receipts[endpoint.name]

    adapter._fetch = AsyncMock(side_effect=fetch)
    result = await adapter.collect()
    assert (
        sum(call.kwargs.get("invalid_cache", False) for call in adapter._fetch.call_args_list) == 1
    )
    assert result.options[0].bid == 800 and result.options[0].iv == 0.5
    assert result.options[0].open_interest == (None if failure else Decimal("0.5"))
    assert bool(result.errors) == failure


@pytest.mark.asyncio
async def test_get_migrates_only_read_copy_and_uses_existing_refresh(monkeypatch):
    from app.services.btc_derivatives import live_service

    payload = dashboard().model_dump(mode="json")
    payload["data_quality"].pop("option_quantity")
    original = deepcopy(payload)

    @asynccontextmanager
    async def session():
        yield object()

    repository = SimpleNamespace(
        get_page_snapshot_cache=AsyncMock(return_value=SimpleNamespace(payload_json=payload))
    )
    monkeypatch.setattr(live_service.db_manager, "session", session)
    monkeypatch.setattr(live_service, "MarketRepository", lambda _: repository)
    monkeypatch.setattr(live_service, "cache_status", lambda _: "fresh")
    for name in (
        "oi",
        "funding",
        "history",
        "quote",
        "basis",
        "clock",
        "skew",
        "iv",
        "protection",
        "option_currency",
        "option_price",
    ):
        monkeypatch.setattr(live_service, f"project_cached_{name}", lambda value: (value, False))
    collector = SimpleNamespace(
        snapshot=AsyncMock(side_effect=AssertionError("GET fetched source"))
    )
    reader = live_service.BtcDerivativesLiveService(collector=collector)
    reader.enqueue_refresh = Mock()
    result = await reader.dashboard()
    assert result.cache_state == "stale" and result.options.chain[0].put.open_interest is None
    assert payload == original and result.options.chain[0].put.iv == 0.5
    collector.snapshot.assert_not_awaited()
    reader.enqueue_refresh.assert_called_once()
