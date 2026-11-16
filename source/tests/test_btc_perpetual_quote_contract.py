"""Independent quotation/OI currencies, side definitions and fixed coverage."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from test_btc_perpetual_inputs import TS, bitget_payload, okx_payload

from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope
from app.services.btc_derivatives.cached_oi_projection import quarantine_snapshot_oi
from app.services.btc_derivatives.contract_oi_history import native_point, pair_contract_oi
from app.services.btc_derivatives.futures_metrics import futures_metrics
from app.services.btc_derivatives.futures_read_model import futures_read_rows, futures_snapshots
from app.services.btc_derivatives.perpetual_contract import EXPECTED_PERPETUALS, verified_perpetual
from app.services.btc_derivatives.sources.adapters import AdapterResult, PublicProviderAdapter
from app.services.btc_derivatives.sources.bybit_inputs import bybit_perpetual
from app.services.btc_derivatives.sources.perpetual_inputs import (
    bitget_perpetual,
    okx_perpetuals,
    perpetual_gaps,
)
from app.services.btc_derivatives.sources.perpetual_retention import (
    expire_retained_fields,
    retain_perpetuals,
)
from app.services.btc_derivatives.sources.registry import PROVIDER_REGISTRY

NOW = datetime.fromtimestamp(TS // 1000, timezone.utc) + timedelta(milliseconds=TS % 1000)


def bybit_payload():
    return {
        "retCode": 0,
        "time": TS,
        "result": {
            "category": "linear",
            "list": [
                {
                    "symbol": "BTCUSDT",
                    "markPrice": "80000.01",
                    "indexPrice": "80001",
                    "singleOpenInterest": "20.123456789123456789",
                    "singleOpenInterestValue": "1600000.123456789123456789",
                    "openInterest": "40.246913578246913578",
                    "openInterestValue": "3200000.246913578246913578",
                    "fundingRate": "0",
                    "fundingIntervalHour": "8",
                    "nextFundingTime": str(TS + 3600000),
                    "turnover24h": "123456789.123456789",
                }
            ],
        },
    }


def normalized(payload=None):
    return bybit_perpetual(bybit_payload() if payload is None else payload, collected_at=NOW)


def test_bybit_uses_single_counted_original_usdt_amount_and_outer_clock():
    raw = bybit_payload()
    before = deepcopy(raw)
    row = normalized(raw)
    assert row.native_open_interest == Decimal("20.123456789123456789")
    assert row.open_interest_quote == Decimal("1600000.123456789123456789")
    assert row.volume_24h_quote == Decimal("123456789.123456789")
    assert row.open_interest_usd is None and row.volume_24h_usd is None
    assert row.quote_currency == row.oi_currency == "USDT" and verified_perpetual(row)
    assert row.field_timestamps["native_open_interest"] == NOW
    assert row.field_sources["native_open_interest"] == "linear_tickers.singleOpenInterest"
    assert native_point(row).value == row.native_open_interest
    assert row.funding_rate == 0 and not perpetual_gaps("bybit", [row])
    assert raw == before


def test_documented_double_counted_fallback_is_exact_and_is_not_an_archive_reinterpretation():
    raw = bybit_payload()
    item = raw["result"]["list"][0]
    del item["singleOpenInterest"]
    del item["singleOpenInterestValue"]
    row = normalized(raw)
    assert row.native_open_interest == normalized().native_open_interest
    assert row.open_interest_quote == normalized().open_interest_quote
    assert row.field_sources["native_open_interest"] == "linear_tickers.openInterest/2"
    old = row.model_copy(deep=True)
    old.input_contract_version = None
    old.provider_timestamp = old.collected_at = NOW - timedelta(days=1)
    old.field_timestamps["native_open_interest"] = old.provider_timestamp
    old.native_open_interest *= 2
    record = old.model_dump(mode="json") | {"archive_content_hash": "a" * 64}
    assert pair_contract_oi([row], [record], as_of=NOW)[0].oi_comparison is None


@pytest.mark.parametrize("bad", [True, "NaN", "Infinity", "-1", {}, [], "1e999"])
def test_invalid_explicit_single_measure_is_not_rescued_by_a_different_measure(bad):
    raw = bybit_payload()
    raw["result"]["list"][0]["singleOpenInterest"] = bad
    row = normalized(raw)
    assert row.native_open_interest is None and row.mark_price is not None
    assert row.open_interest_quote is not None


@pytest.mark.parametrize(
    "kind",
    ["wrong_symbol", "wrong_category", "api_error", "future_clock", "conflict", "wrong_expiry"],
)
def test_bybit_bad_product_and_packet_identity_cannot_supply_prices_or_oi(kind):
    raw = bybit_payload()
    item = raw["result"]["list"][0]
    if kind == "wrong_symbol":
        item["symbol"] = "ETHUSDT"
    if kind == "wrong_category":
        raw["result"]["category"] = "inverse"
    if kind == "api_error":
        raw["retCode"] = 10001
    if kind == "future_clock":
        raw["time"] = TS + 30001
    if kind == "conflict":
        raw["result"]["list"].append({**item, "markPrice": "1"})
    if kind == "wrong_expiry":
        item["deliveryTime"] = str(TS + 86400000)
    row = normalized(raw)
    assert row.mark_price is None and row.native_open_interest is None
    assert row.instrument == "BTCUSDT"


def test_okx_usdt_mark_does_not_relabel_or_discard_native_reported_usd_oi():
    row = okx_perpetuals(okx_payload(), collected_at=NOW)[0]
    assert row.quote_currency == "USDT" and row.oi_currency == "USD"
    assert row.open_interest_usd == Decimal("9876543.123456789123456789")
    assert row.open_interest_quote is None
    stats = futures_metrics(
        futures_snapshots(
            [row, normalized(), bitget_perpetual(bitget_payload(), collected_at=NOW)]
        ),
        price_change_pct=None,
    )
    assert stats["aggregate_oi_usd"] == row.open_interest_usd


@pytest.mark.parametrize("provider", list(EXPECTED_PERPETUALS))
def test_empty_sources_keep_every_fixed_requested_contract_as_missing(provider):
    result = AdapterResult(provider=provider)
    adapter = PublicProviderAdapter(PROVIDER_REGISTRY[provider], None, None)
    adapter._normalize({}, result, received_at={})
    assert {row.instrument for row in result.perps} == set(EXPECTED_PERPETUALS[provider])
    assert all(
        row.mark_price is None and row.open_interest_usd is None and row.open_interest_quote is None
        for row in result.perps
    )
    assert perpetual_gaps(provider, result.perps)


def test_legacy_projection_preserves_verified_native_usd_as_stale_but_withdraws_usdt_aliases():
    rows = [
        *okx_perpetuals(okx_payload(), collected_at=NOW),
        normalized(),
        bitget_perpetual(bitget_payload(), collected_at=NOW),
    ]
    for row in rows:
        row.input_contract_version = None
    source = LiveSnapshotEnvelope(snapshot_state="live", data_timestamp=NOW, perps=rows)
    before = source.model_dump(mode="json")
    result = quarantine_snapshot_oi(source.model_copy(deep=True))
    assert source.model_dump(mode="json") == before
    for row in result.perps:
        assert row.mark_price is not None and "mark_price" in row.retained_fields
        if row.provider == "okx":
            assert row.open_interest_usd is not None and "open_interest_usd" in row.retained_fields
        else:
            assert row.open_interest_quote is row.open_interest_usd is None


def test_native_qty_and_own_usd_notional_are_independent_lkg_groups():
    old = okx_perpetuals(okx_payload(), collected_at=NOW)[0]
    new = old.model_copy(deep=True)
    new.native_open_interest = new.open_interest_contracts = Decimal("999")
    new.field_timestamps["native_open_interest"] = NOW + timedelta(seconds=10)
    new.open_interest_usd = None
    retained = retain_perpetuals(
        [new], [old], as_of=NOW + timedelta(seconds=10), max_age_seconds=3600
    )[0]
    assert (
        retained.native_open_interest == 999
        and "native_open_interest" not in retained.retained_fields
    )
    assert (
        retained.open_interest_usd == old.open_interest_usd
        and "open_interest_usd" in retained.retained_fields
    )
    assert native_point(retained).value == 999
    previous = old.model_copy(deep=True)
    previous.collected_at = NOW - timedelta(days=1)
    previous.field_timestamps["native_open_interest"] = previous.collected_at
    record = previous.model_dump(mode="json") | {"archive_content_hash": "a" * 64}
    paired = pair_contract_oi([retained], [record], as_of=NOW + timedelta(seconds=10))[0]
    assert paired.oi_comparison is not None
    view, _ = futures_read_rows(futures_snapshots([paired]), as_of=NOW.date())
    assert view[0]["oi_comparison"] == paired.oi_comparison
    expire_retained_fields([paired], as_of=NOW + timedelta(seconds=10), max_age_seconds=3600)
    assert paired.oi_comparison is not None


@pytest.mark.parametrize("shift,usable", [(0, True), (1, False), (-3, False)])
async def test_only_an_in_time_independent_window_can_publish_without_current_quotes(
    tmp_path, monkeypatch, shift, usable
):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from test_btc_price_oi_pairing import window

    from app.core.config import settings
    from app.services.btc_derivatives.sources import collector as collector_module
    from app.services.btc_derivatives.sources.cache import LiveSourceCache
    from app.services.btc_derivatives.sources.collector import LiveCollector

    monkeypatch.setattr(settings, "btc_derivatives_live_enabled", True)
    pair = window()
    # Collection can precede this test by enough time to cross a UTC hour.
    # Keep future/old cases relative to the unshifted observation, not wall time.
    reference = pair.end_at + timedelta(minutes=1)

    class CollectorClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return reference.astimezone(tz) if tz else reference.replace(tzinfo=None)

    monkeypatch.setattr(collector_module, "datetime", CollectorClock)
    pair = pair.model_copy(
        update={
            "start_at": pair.start_at + timedelta(hours=shift),
            "end_at": pair.end_at + timedelta(hours=shift),
        }
    )
    result = AdapterResult(
        provider="bybit", price_oi_windows=[pair], endpoint_success=1, endpoint_total=1
    )
    cache = LiveSourceCache(tmp_path / "cache")
    collector = LiveCollector(cache=cache)
    collector.adapters = {"bybit": SimpleNamespace(collect=AsyncMock(return_value=result))}
    view = await collector.collect()
    assert view.snapshot_state == ("live" if usable else "data_insufficient")
    assert bool(view.price_oi_windows) == usable
    assert cache.snapshot_path.exists() == usable
