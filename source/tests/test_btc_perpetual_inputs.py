"""Actual exchange response shapes, product identity, clocks and field coverage."""

from __future__ import annotations

from copy import deepcopy
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from app.services.btc_derivatives.sources.adapters import PublicProviderAdapter
from app.services.btc_derivatives.sources.cache import LiveSourceCache
from app.services.btc_derivatives.sources.collector import LiveCollector
from app.services.btc_derivatives.sources.http import SourceHttpClient
from app.services.btc_derivatives.sources.perpetual_inputs import (
    bitget_perpetual,
    okx_perpetuals,
    perpetual_gaps,
)
from app.services.btc_derivatives.sources.registry import PROVIDER_REGISTRY

TS = 1793242928529


def bitget_payload():
    return {
        "ticker": {
            "code": "00000",
            "data": [
                {
                    "symbol": "BTCUSDT",
                    "lastPr": "90000",
                    "markPrice": "79994.8",
                    "indexPrice": "80016.302",
                    "fundingRate": "0.000048",
                    "holdingAmount": "36338.9210999999978",
                    "usdtVolume": "2864503534.85943",
                    "ts": str(TS),
                }
            ],
        },
        "open_interest": {
            "code": "00000",
            "data": {
                "openInterestList": [{"symbol": "BTCUSDT", "size": "3.123456789123456789"}],
                "ts": str(TS - 300000),
            },
        },
        "funding": {
            "code": "00000",
            "requestTime": TS,
            "data": [
                {
                    "symbol": "BTCUSDT",
                    "fundingRate": "0.002",
                    "fundingRateInterval": "8",
                    "nextUpdate": str(TS + 3600000),
                }
            ],
        },
    }


def okx_payload():
    result = {
        "swap_tickers": {"data": [{"instId": "BTC-USDT-SWAP", "last": "1", "volCcy24h": "999"}]}
    }
    for suffix, instrument in (("usdt", "BTC-USDT-SWAP"), ("usd", "BTC-USD-SWAP")):
        result[f"mark_{suffix}"] = {
            "code": "0",
            "data": [
                {
                    "instId": instrument,
                    "markPx": "80001.01",
                    "ts": str(TS),
                }
            ],
        }
        result[f"index_{suffix}"] = {
            "code": "0",
            "data": [
                {
                    "instId": instrument.removesuffix("-SWAP"),
                    "idxPx": "80000",
                    "ts": str(TS - 1000),
                }
            ],
        }
        result[f"funding_{suffix}"] = {
            "code": "0",
            "data": [
                {
                    "instId": instrument,
                    "fundingRate": "-0.0001",
                    "ts": str(TS - 83000),
                    "fundingTime": str(TS + 3600000),
                    "nextFundingTime": str(TS + 32400000),
                    "method": "current_period",
                }
            ],
        }
        key = "open_interest" if suffix == "usdt" else "open_interest_usd"
        result[key] = {
            "code": "0",
            "data": [
                {
                    "instId": instrument,
                    "oi": "123.45",
                    "oiUsd": "9876543.123456789123456789",
                    "ts": str(TS - 2000),
                }
            ],
        }
    return result


def test_bitget_same_ticker_quantity_and_true_mark_are_exact():
    row = bitget_perpetual(bitget_payload())
    assert row.mark_price == Decimal("79994.8")  # not lastPr
    assert row.index_price == Decimal("80016.302")
    assert row.open_interest_contracts == Decimal("36338.9210999999978")
    assert row.open_interest_quote == Decimal("2906924725.61027982401144")
    assert row.open_interest_usd is None and row.quote_currency == row.oi_currency == "USDT"
    assert row.funding_rate == 0.000048  # coherent ticker preferred over independent rate
    assert row.field_sources["open_interest_contracts"] == "ticker.holdingAmount"
    assert row.field_timestamps["open_interest_quote"] == row.provider_timestamp
    assert not perpetual_gaps("bitget", [row])


@pytest.mark.parametrize("offset,paired", [(60000, True), (60001, False), (-60001, False)])
def test_bitget_actual_object_oi_fallback_needs_time_pair(offset, paired):
    payload = bitget_payload()
    del payload["ticker"]["data"][0]["holdingAmount"]
    payload["open_interest"]["data"]["ts"] = str(TS - offset)
    row = bitget_perpetual(payload)
    assert row.open_interest_contracts == Decimal("3.123456789123456789")
    assert (row.open_interest_quote is not None) is paired
    assert row.mark_price == Decimal("79994.8")
    if not paired:
        assert "oi_mark_clock_unpaired" in row.quality_notes
        assert "open_interest_quote" in row.missing_fields


def test_real_zero_oi_and_signed_zero_funding_are_not_missing():
    payload = bitget_payload()
    payload["ticker"]["data"][0].update(holdingAmount="0", fundingRate="0")
    row = bitget_perpetual(payload)
    assert row.open_interest_quote == 0 and row.funding_rate == 0
    assert perpetual_gaps("bitget", [row]) == []


@pytest.mark.parametrize("clock", [None, True, "NaN", "Infinity", "-1", "1.2", "1e999"])
def test_bad_bitget_clock_cannot_be_replaced_by_fetch_time(clock):
    payload = bitget_payload()
    payload["ticker"]["data"][0]["ts"] = clock
    row = bitget_perpetual(payload)
    assert row.mark_price is None and row.index_price is None
    assert row.open_interest_usd is None
    assert "mark_price" not in row.field_timestamps


def test_bitget_incorrect_identity_and_conflicting_duplicates_fail_closed():
    payload = bitget_payload()
    payload["ticker"]["data"][0]["symbol"] = "ETHUSDT"
    assert bitget_perpetual(payload).mark_price is None
    payload = bitget_payload()
    other = deepcopy(payload["ticker"]["data"][0])
    other["markPrice"] = "3"
    payload["ticker"]["data"].append(other)
    assert bitget_perpetual(payload).mark_price is None


def test_okx_both_settlement_products_have_independent_fields_and_clocks():
    rows = okx_perpetuals(okx_payload())
    assert {row.instrument for row in rows} == {"BTC-USDT-SWAP", "BTC-USD-SWAP"}
    assert perpetual_gaps("okx", rows) == []
    for row in rows:
        assert row.mark_price == Decimal("80001.01")
        assert row.index_price == Decimal("80000")
        assert row.open_interest_usd == Decimal("9876543.123456789123456789")
        assert row.funding_rate == -0.0001
        assert row.volume_24h_usd is None  # base coin volCcy24h is not USD
        assert (row.provider_timestamp - row.field_timestamps["funding_rate"]).total_seconds() == 83


def test_okx_missing_coin_margined_endpoint_cannot_borrow_usdt_data():
    payload = okx_payload()
    payload.pop("open_interest_usd")
    rows = okx_perpetuals(payload)
    assert rows[0].open_interest_usd is not None
    assert rows[1].open_interest_usd is None
    assert "BTC-USD-SWAP.open_interest_usd" in perpetual_gaps("okx", rows)


def test_okx_unpaired_index_and_missing_mark_never_use_last_trade():
    payload = okx_payload()
    payload["index_usdt"]["data"][0]["ts"] = str(TS - 60001)
    assert okx_perpetuals(payload)[0].index_price is None
    payload.pop("mark_usdt")
    assert okx_perpetuals(payload)[0].mark_price is None


@pytest.mark.parametrize(
    "provider,bad",
    [
        ("okx", {"code": "50011", "data": []}),
        ("okx", {"code": "0", "data": {}}),
        ("bitget", {"code": "40034", "data": []}),
        ("bitget", {"code": "00000", "data": []}),
    ],
)
async def test_http_200_business_error_or_bad_shape_is_not_cached(tmp_path, provider, bad):
    spec = PROVIDER_REGISTRY[provider]
    endpoint = next(item for item in spec.endpoints if item.name == "open_interest")
    http = SourceHttpClient()
    http.request = AsyncMock(return_value=(bad, 1, 200))
    cache = LiveSourceCache(tmp_path)
    adapter = PublicProviderAdapter(spec, http, cache)
    assert (await adapter._fetch(endpoint, force=True))[2] == "provider_response_unavailable"
    assert cache.read_raw(provider, endpoint.name, 60) is None


async def test_all_endpoints_http_success_with_missing_fields_is_partial(tmp_path):
    cache = LiveSourceCache(tmp_path / "live")
    http = SourceHttpClient()
    payloads = bitget_payload()
    del payloads["ticker"]["data"][0]["holdingAmount"]

    async def request(spec, endpoint, **kwargs):
        return payloads[endpoint.name], 1, 200

    http.request = request
    adapter = PublicProviderAdapter(PROVIDER_REGISTRY["bitget"], http, cache)
    result = await adapter.collect(force=True)
    assert result.endpoint_success == result.endpoint_total == 3
    status = next(
        s
        for s in LiveCollector(cache=cache, http=http).statuses([result])
        if s.provider == "bitget"
    )
    assert status.status == "partial"
    assert "BTCUSDT.open_interest_quote" in status.missing_fields


def test_okx_registry_targets_only_the_two_existing_btc_products():
    endpoints = PROVIDER_REGISTRY["okx"].endpoints
    for prefix in ("mark", "index", "funding"):
        found = [e for e in endpoints if e.name.startswith(f"{prefix}_")]
        assert len(found) == 2
        assert {e.params["instId"] for e in found} == (
            {"BTC-USDT", "BTC-USD"} if prefix == "index" else {"BTC-USDT-SWAP", "BTC-USD-SWAP"}
        )
    assert {e.params["uly"] for e in endpoints if e.name.startswith("open_interest")} == {
        "BTC-USDT",
        "BTC-USD",
    }


async def test_all_empty_successful_responses_do_not_publish_live_snapshot(tmp_path, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "btc_derivatives_live_enabled", True)
    cache = LiveSourceCache(tmp_path / "live")
    http = SourceHttpClient()
    http.request = AsyncMock(return_value=({"code": "0", "data": []}, 1, 200))
    collector = LiveCollector(cache=cache, http=http)
    collector.adapters = {"okx": PublicProviderAdapter(PROVIDER_REGISTRY["okx"], http, cache)}
    snapshot = await collector.collect(force=True)
    assert snapshot.snapshot_state == "data_insufficient"
    assert snapshot.data_timestamp is None
    assert cache.read_snapshot(60) is None
    assert next(s for s in snapshot.source_status if s.provider == "okx").status == "partial"


@pytest.mark.parametrize("provider", ["okx", "bitget"])
def test_dashboard_does_not_replace_missing_contract_index_with_option_median(provider):
    from test_btc_derivatives_api import _live_envelope

    from app.schemas.btc_derivatives_sources import NormalizedPerpSnapshot
    from app.services.btc_derivatives.service import BtcDerivativesService

    envelope = _live_envelope()
    envelope.perps = [
        NormalizedPerpSnapshot(
            provider=provider,
            instrument="BTC-USDT-SWAP" if provider == "okx" else "BTCUSDT",
            mark_price="60000",
            index_price=None,
            collected_at=envelope.data_timestamp,
        )
    ]
    dashboard = BtcDerivativesService().build_dashboard(live_snapshot=envelope)
    assert dashboard.futures.rows[0].mark_price == Decimal("60000")
    assert dashboard.futures.rows[0].basis_pct is None


def test_source_field_clocks_and_exact_amount_survive_api_serialization():
    from test_btc_derivatives_api import _live_envelope

    from app.services.btc_derivatives.service import BtcDerivativesService

    envelope = _live_envelope()
    envelope.perps = okx_perpetuals(okx_payload())
    dashboard = BtcDerivativesService().build_dashboard(live_snapshot=envelope)
    row = next(
        row
        for row in dashboard.model_dump(mode="json")["futures"]["rows"]
        if row["instrument"] == "BTC-USDT-SWAP"
    )
    assert row["open_interest_usd"] == "9876543.123456789123456789"
    assert row["field_sources"]["funding_rate"] == "funding_usdt.fundingRate"
    assert row["field_timestamps"]["funding_rate"] != row["field_timestamps"]["mark_price"]
