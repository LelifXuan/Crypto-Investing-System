"""Exact, scoped 24h inputs replace neither missing prices nor all-market OI."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope, NormalizedPerpSnapshot
from app.schemas.btc_price_oi import PerpPriceOiWindow
from app.services.btc_derivatives.price_oi_pairing import (
    DAY_MS,
    HOUR_MS,
    public_price_oi_window,
    select_price_oi_window,
)
from app.services.btc_derivatives.sources.adapters import AdapterResult, PublicProviderAdapter
from app.services.btc_derivatives.sources.cache import LiveSourceCache
from app.services.btc_derivatives.sources.collector import LiveCollector
from app.services.btc_derivatives.sources.registry import PROVIDER_REGISTRY

END = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
AS_OF = END + timedelta(minutes=10)


def payloads(provider="bybit"):
    end = int(END.timestamp()) * 1000
    oi = [
        {
            "timestamp": str(end - DAY_MS),
            "openInterest": "200",
            "singleOpenInterest": "100",
            "sumOpenInterest": "100",
            "sumOpenInterestValue": "10000",
            "symbol": "BTCUSDT",
        },
        {
            "timestamp": str(end),
            "openInterest": "220",
            "singleOpenInterest": "110",
            "sumOpenInterest": "110",
            "sumOpenInterestValue": "13200",
            "symbol": "BTCUSDT",
        },
    ]
    marks = [
        [str(t - HOUR_MS), "100", "120", "90", close, "0", t - 1]
        for t, close in [(end - DAY_MS, "100"), (end, "120"), (end + HOUR_MS, "999")]
    ]
    if provider == "binance_futures":
        return oi, marks

    def wrap(rows):
        return {"retCode": 0, "result": {"symbol": "BTCUSDT", "category": "linear", "list": rows}}

    return wrap(oi), wrap(marks)


def window(provider="bybit"):
    return public_price_oi_window(provider, *payloads(provider), as_of=AS_OF)


@pytest.mark.parametrize("provider", ["bybit", "binance_futures"])
def test_native_oi_and_closed_mark_use_exact_same_24h_window(provider):
    result = window(provider)
    assert result.price_change_pct == Decimal("0.2")
    assert result.oi_change_pct == Decimal("0.1")  # Not USD notional's 32% increase.
    assert result.start_at == END - timedelta(days=1) and result.end_at == END
    assert result.price_end == Decimal("120")  # The forming 999 close is not used.
    assert result.oi_unit == "BTC" and result.price_currency == "USDT"
    assert PerpPriceOiWindow.model_validate_json(result.model_dump_json()) == result
    assert result.decision_use == "descriptive_named_contract_only"


def test_old_envelopes_remain_compatible_and_source_field_does_not_switch_mid_pair():
    assert LiveSnapshotEnvelope(snapshot_state="data_insufficient").price_oi_windows == []
    oi, marks = payloads()
    del oi["result"]["list"][0]["singleOpenInterest"]
    result = public_price_oi_window("bybit", oi, marks, as_of=AS_OF)
    assert result.oi_field == "openInterest" and result.oi_change_pct == Decimal("0.1")


@pytest.mark.parametrize("bad", [None, True, 12.3, "NaN", "Infinity", "garbage", "1e1000000"])
def test_invalid_or_lossy_values_cannot_fill_a_pair(bad):
    oi, marks = payloads()
    marks["result"]["list"][1][4] = bad
    assert public_price_oi_window("bybit", oi, marks, as_of=AS_OF) is None


@pytest.mark.parametrize(
    "damage",
    [
        "oi_missing",
        "price_missing",
        "wrong_symbol",
        "wrong_category",
        "failed_source",
        "shifted_day",
        "conflict",
        "future_only",
    ],
)
def test_scope_gaps_and_inconsistent_inputs_do_not_become_neutral_or_zero(damage):
    oi, marks = payloads()
    if damage == "oi_missing":
        oi["result"]["list"].pop(0)
    if damage == "price_missing":
        marks["result"]["list"].pop(0)
    if damage == "wrong_symbol":
        marks["result"]["symbol"] = "ETHUSDT"
    if damage == "wrong_category":
        oi["result"]["category"] = "inverse"
    if damage == "failed_source":
        oi["retCode"] = 10001
    if damage == "shifted_day":
        oi["result"]["list"][0]["timestamp"] = str(int(END.timestamp()) * 1000 - DAY_MS + HOUR_MS)
    if damage == "conflict":
        oi["result"]["list"].append({**oi["result"]["list"][0], "singleOpenInterest": "101"})
    if damage == "future_only":
        for row in oi["result"]["list"]:
            row["timestamp"] = str(int(row["timestamp"]) + 2 * DAY_MS)
    assert public_price_oi_window("bybit", oi, marks, as_of=AS_OF) is None


def test_reordering_equal_duplicates_and_unrelated_usd_values_do_not_change_the_pair():
    oi, marks = payloads()
    expected = public_price_oi_window("bybit", oi, marks, as_of=AS_OF)
    oi["result"]["list"] += deepcopy(oi["result"]["list"])
    oi["result"]["list"].reverse()
    marks["result"]["list"].reverse()
    for row in oi["result"]["list"]:
        row["sumOpenInterestValue"] = "99999999999999"
    assert public_price_oi_window("bybit", oi, marks, as_of=AS_OF) == expected


def test_zero_ending_quantity_is_real_but_zero_baseline_cannot_produce_a_rate():
    oi, marks = payloads()
    oi["result"]["list"][1]["singleOpenInterest"] = "0"
    assert public_price_oi_window("bybit", oi, marks, as_of=AS_OF).oi_change_pct == Decimal("-1")
    oi["result"]["list"][0]["singleOpenInterest"] = "0"
    assert public_price_oi_window("bybit", oi, marks, as_of=AS_OF) is None


def test_old_or_stale_pairs_never_borrow_another_window_or_claim_freshness():
    assert public_price_oi_window("bybit", *payloads(), as_of=END + timedelta(hours=3)) is None
    stale = window().model_copy(update={"availability": "stale"})
    assert select_price_oi_window([stale], as_of=AS_OF).availability == "stale"
    assert (
        select_price_oi_window([stale, window("binance_futures")], as_of=AS_OF).provider
        == "binance_futures"
    )
    assert (
        select_price_oi_window([window("binance_futures"), window()], as_of=AS_OF).provider
        == "bybit"
    )
    assert select_price_oi_window([stale], as_of=END + timedelta(days=2)) is None


def test_named_contract_readout_does_not_change_existing_direction_metrics_or_charts():
    from test_btc_derivatives_api import _live_envelope

    from app.services.btc_derivatives.service import BtcDerivativesService

    envelope = _live_envelope()
    service = BtcDerivativesService()
    before = service.build_dashboard(live_snapshot=envelope)
    pair = window().model_dump(exclude={"price_change_pct", "oi_change_pct"})
    pair.update(
        start_at=envelope.data_timestamp - timedelta(days=1),
        end_at=envelope.data_timestamp,
        price_start="60000",
        price_end="61000",
    )
    envelope.price_oi_windows = [PerpPriceOiWindow.model_validate(pair)]
    after = service.build_dashboard(live_snapshot=envelope)
    assert before.futures.price_oi is None
    assert after.futures.price_oi == envelope.price_oi_windows[0]
    # This 24h named-contract observation cannot silently vote in a 30m consumer.
    before_dict = before.model_dump(exclude={"futures": {"price_oi"}})
    after_dict = after.model_dump(exclude={"futures": {"price_oi"}})
    assert before_dict == after_dict


async def test_collector_archives_fresh_pair_and_preserves_stale_values_on_source_failure(
    tmp_path, monkeypatch
):
    from app.core.config import settings

    monkeypatch.setattr(settings, "btc_derivatives_live_enabled", True)
    archive = SimpleNamespace(
        root=tmp_path / "archive", migrate_legacy=Mock(), append=Mock(), maintain=Mock()
    )
    collector = LiveCollector(cache=LiveSourceCache(tmp_path / "cache"), archive=archive)
    perp = NormalizedPerpSnapshot(
        provider="bybit", instrument="BTCUSDT", mark_price="120", collected_at=AS_OF
    )
    result = AdapterResult(
        provider="bybit",
        perps=[perp],
        price_oi_windows=[window()],
        endpoint_success=5,
        endpoint_total=5,
    )
    collector.adapters = {"bybit": SimpleNamespace(collect=AsyncMock(return_value=result))}
    first = await collector.collect()
    assert first.price_oi_windows[0].availability == "ready"
    result.price_oi_windows = []
    result.endpoint_success = 3
    result.errors = ["paired_oi_1h: source_unavailable"]
    second = await collector.collect()
    assert second.price_oi_windows[0].availability == "stale"
    assert second.price_oi_windows[0].oi_end == first.price_oi_windows[0].oi_end
    assert second.perps == first.perps
    assert (
        len(
            [
                call
                for call in archive.append.call_args_list
                if call.kwargs["data_type"] == "price_oi_window_1h"
            ]
        )
        == 1
    )


async def test_http_200_provider_error_is_not_a_healthy_cached_pair(tmp_path):
    cache = LiveSourceCache(tmp_path)
    http = SimpleNamespace(
        request=AsyncMock(return_value=({"retCode": 10006, "retMsg": "rate limit"}, 1, 200))
    )
    adapter = PublicProviderAdapter(PROVIDER_REGISTRY["bybit"], http, cache)
    endpoint = next(e for e in adapter.spec.endpoints if e.name == "paired_oi_1h")
    payload, _, error, _ = await adapter._fetch(endpoint, force=True)
    assert payload is None and error == "price_oi_provider_response_unavailable"
    assert cache.read_raw("bybit", endpoint.name, 900) is None
