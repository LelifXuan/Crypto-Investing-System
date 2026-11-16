"""Native premiums, index conversion and forward valuation are distinct facts."""

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from math import erf, log, sqrt

import pytest
from test_btc_option_iv import cost_dashboard

from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope
from app.services.btc_derivatives.cached_option_price import project_cached_option_price
from app.services.btc_derivatives.models import OptionQuote
from app.services.btc_derivatives.option_price_contract import (
    OPTION_PRICE_VERSION,
    current_price,
    price_coverage,
    quarantine_option_prices,
    valuation_reference,
    verified_price_history,
)
from app.services.btc_derivatives.options_metrics import (
    chain_rows_for_expiry,
    max_pain,
    model_delta,
    option_walls,
    skew_25d,
    standardized_protection_costs,
)
from app.services.btc_derivatives.service import BtcDerivativesService
from app.services.btc_derivatives.sources.normalizer import (
    normalize_bybit_options,
    normalize_deribit_option,
    normalize_okx_options,
)
from app.services.btc_derivatives.sources.option_inputs import deribit_options, option_index

NOW = datetime(2026, 10, 30, 7, tzinfo=timezone.utc)


def raw(**updates):
    return {
        "instrument_name": "BTC-27NOV26-80000-P",
        "underlying_price": "84000",
        "underlying_index": "BTC-27NOV26",
        "mark_price": "0.12345678901234567890123456789",
        "bid_price": "0.01",
        "ask_price": "0.02",
        "mark_iv": "50",
        "open_interest": "0.12345678901234567890123456789",
        "creation_timestamp": int(NOW.timestamp() * 1000),
        **updates,
    }


def normalized(**updates):
    return normalize_deribit_option(
        raw(**updates), collected_at=NOW, index_at=NOW, index_price=Decimal(80000)
    )


def domain(**updates):
    return OptionQuote(
        "2026-11-27",
        Decimal(80000),
        "put",
        iv=0.5,
        delta=-0.25,
        provider="deribit",
        native_bid=Decimal("0.01"),
        native_ask=Decimal("0.02"),
        premium_currency="BTC",
        price_currency="USD",
        price_contract_version=OPTION_PRICE_VERSION,
        index_price=Decimal(80000),
        model_reference_price=Decimal(84000),
        expires_at=datetime(2026, 11, 27, 8, tzinfo=timezone.utc),
        observed_at=NOW,
        quote_at=NOW,
        open_interest=100,
        **updates,
    )


def test_conversion_uses_index_not_expiry_forward_and_keeps_all_decimal_digits():
    row = normalized()
    assert row.bid == Decimal(800) and row.ask == Decimal(1600)
    assert row.mid == Decimal(1200) and row.underlying_price == Decimal(84000)
    assert valuation_reference(row) == 84000 and row.index_price == 80000
    assert row.mark_price == Decimal("9876.54312098765431209876543120000")
    assert row.model_dump(mode="json")["native_mark"] == raw()["mark_price"]
    assert row.model_dump(mode="json")["open_interest"] == raw()["open_interest"]
    assert current_price(row) and price_coverage([row])["status"] == "verified"


@pytest.mark.parametrize("shift", [-61, 61])
def test_unpaired_index_withdraws_conversion_but_keeps_native_cash_iv_and_oi(shift):
    row = normalize_deribit_option(
        raw(),
        collected_at=NOW,
        index_at=NOW + timedelta(seconds=shift),
        index_price=Decimal(80000),
    )
    assert row.bid is row.mid is row.mark_price is row.index_price is None
    assert row.native_bid == Decimal("0.01") and row.iv == 0.5 and row.open_interest > 0
    assert current_price(row) and price_coverage([row])["status"] == "partial"
    result = BtcDerivativesService().build_dashboard(
        live_snapshot=LiveSnapshotEnvelope(
            snapshot_state="live",
            options=[row],
            data_timestamp=NOW,
            primary_option_provider="deribit",
        )
    )
    assert result.hedge_context["spot_price"] is None
    assert result.options.chain[0].put.iv == 0.5
    assert result.options.metrics["atm_iv_term"][0]["atm_iv"] is None
    assert (
        result.options.maturity_ladder[0]["protection_cost"]["put_protection_cost_pct"] is not None
    )


@pytest.mark.parametrize(
    "change",
    [
        {"testnet": True},
        {"error": {"code": 10000}},
        {"result": {"index_price": "80000", "index_name": "eth_usd"}},
        {"usOut": int((NOW + timedelta(minutes=5)).timestamp() * 1_000_000)},
    ],
)
def test_response_identity_or_clock_error_never_becomes_an_index(change):
    payload = {"jsonrpc": "2.0", "result": {"index_price": "80000"}, **change}
    assert option_index("deribit", {"btc_index": payload}, {"btc_index": NOW}) == (None, None)


def test_deribit_adapter_reuses_existing_index_and_original_receipts():
    inputs = {"option_book": {"result": [raw()]}, "btc_index": {"result": {"index_price": "80000"}}}
    before = deepcopy(inputs)
    row = deribit_options(inputs, {"option_book": NOW, "btc_index": NOW})[0]
    assert row.bid == 800 and row.price_reference_at == NOW
    assert inputs == before and deribit_options(inputs, {}) == []


def test_realistic_okx_ticker_without_idxpx_uses_separate_index_not_fwdpx():
    symbol = "BTC-USD-261127-80000-P"
    row = normalize_okx_options(
        [
            {
                "instId": symbol,
                "expTime": int(datetime(2026, 11, 27, 8, tzinfo=timezone.utc).timestamp() * 1000),
            }
        ],
        [{"instId": symbol, "bidPx": "0.01", "askPx": "0.02", "ts": int(NOW.timestamp() * 1000)}],
        [{"instId": symbol, "fwdPx": "84000", "markVol": "0.5", "ts": int(NOW.timestamp() * 1000)}],
        collected_at=NOW,
        index_price=Decimal(80000),
        index_at=NOW,
    )[0]
    assert row.bid == 800 and row.ask == 1600 and row.mark_price is None
    assert row.open_interest is None  # This endpoint does not carry native OI.
    assert valuation_reference(row) == 84000 and current_price(row)


@pytest.mark.parametrize("currency", ["USDT", "USDC"])
def test_bybit_native_currency_is_never_converted_or_relabeled_usd(currency):
    symbol = f"BTC-27NOV26-80000-P-{currency}"
    row = normalize_bybit_options(
        [{"symbol": symbol, "baseCoin": "BTC", "quoteCoin": currency, "settleCoin": currency}],
        [
            {
                "symbol": symbol,
                "markPrice": "1234.56789123456789",
                "indexPrice": "80000",
                "underlyingPrice": "84000",
                "markIv": "0.5",
            }
        ],
        collected_at=NOW,
        metadata_at=NOW,
    )[0]
    assert row.mark_price == row.native_mark == Decimal("1234.56789123456789")
    assert row.price_currency == currency and row.index_price == 80000 and current_price(row)


@pytest.mark.parametrize(
    "updates",
    [
        {"mark_price": Decimal(999)},
        {"mid": Decimal(999)},
        {"price_contract_version": None},
        {"price_reference_at": None},
        {"price_reference_at": NOW + timedelta(seconds=61)},
        {"price_reference_source": "option_summary.fwdPx"},
    ],
)
def test_incoherent_normalized_cache_is_projected_without_touching_original(updates):
    row = normalized().model_copy(update=updates)
    before = row.model_dump(mode="json")
    envelope = LiveSnapshotEnvelope(snapshot_state="live", options=[row.model_copy(deep=True)])
    quarantine_option_prices(envelope)
    assert row.model_dump(mode="json") == before
    projected = envelope.options[0]
    assert projected.mark_price is projected.bid is None
    assert projected.native_mark == row.native_mark and projected.iv == row.iv
    assert projected.open_interest == row.open_interest and envelope.snapshot_state == "stale"


def test_model_uses_expiry_forward_and_exact_08utc_not_page_spot_or_midnight():
    row = replace(domain(), delta=None, expiry="2026-10-30", expires_at=NOW + timedelta(hours=1))
    result = model_delta(row, spot_price=1, as_of=NOW.date())
    t = 1 / (365 * 24)
    d1 = (log(84000 / 80000) + 0.5 * 0.5**2 * t) / (0.5 * sqrt(t))
    assert result == pytest.approx(0.5 * (1 + erf(d1 / sqrt(2))) - 1)
    assert (
        model_delta(replace(row, observed_at=row.expires_at), spot_price=80000, as_of=NOW.date())
        is None
    )
    assert (
        model_delta(
            replace(row, observed_at=row.expires_at + timedelta(seconds=1)),
            spot_price=80000,
            as_of=NOW.date(),
        )
        is None
    )


@pytest.mark.parametrize("iv", [1e-320, 1e308, 0, float("inf")])
def test_model_extreme_inputs_never_overflow_or_divide_by_zero(iv):
    value = model_delta(replace(domain(), iv=iv), spot_price=80000, as_of=NOW.date())
    assert value is None or -1 <= value <= 0


def test_expired_native_greeks_cannot_form_current_cost_or_direction_on_same_date():
    rows = [
        replace(domain(), expiry="2026-10-30", expires_at=NOW, option_type=side, delta=delta)
        for side, delta in (("call", 0.25), ("put", -0.25))
    ]
    assert skew_25d(rows, 80000, as_of=NOW.date())["status"] == "data_insufficient"
    assert (
        standardized_protection_costs(rows, spot_price=80000, as_of=NOW.date())["selection"] == {}
    )


def test_native_btc_protection_ratio_is_independent_of_cash_conversion():
    first = standardized_protection_costs([domain()], spot_price=80000, as_of=NOW.date())
    second = standardized_protection_costs(
        [replace(domain(), index_price=None)], spot_price=None, as_of=NOW.date()
    )
    assert first["put_protection_cost_pct"] == second["put_protection_cost_pct"] == 0.015
    assert second["selection"]["put"]["premium_currency"] == "BTC"


@pytest.mark.parametrize("oi", [None, 0])
def test_missing_or_zero_oi_never_creates_arbitrary_walls_or_max_pain(oi):
    rows = chain_rows_for_expiry([replace(domain(), open_interest=oi)], "2026-11-27")
    assert option_walls(rows)["put_wall_strike"] is None
    assert max_pain(rows)["strike"] is None


def test_legacy_projection_keeps_independent_oi_iv_and_native_rr_and_original():
    payload = cost_dashboard(1600).model_dump(mode="json")
    payload["data_quality"].pop("option_price")
    before = deepcopy(payload)
    view, changed = project_cached_option_price(payload)
    assert changed and payload == before and view["snapshot_state"] == "stale"
    assert view["options"]["chain"][0]["call"]["bid"] is None
    assert view["options"]["chain"][0]["call"]["iv"] == 0.5
    assert view["options"]["chain"][0]["call"]["open_interest"] == "100"
    assert view["options"]["metrics"]["skew_25d"]["delta_source"] == "provider"
    assert view["options"]["metrics"]["skew_25d"]["risk_reversal"] == 0
    assert view["hedge_context"]["spot_price"] is None
    assert (
        view["options"]["metrics"]["constant_maturity_protection_cost"]["put_protection_cost_pct"]
        is None
    )


def test_verified_payload_identity_and_history_projection_are_read_only():
    payload = cost_dashboard(1600).model_dump(mode="json")
    view, changed = project_cached_option_price(payload)
    assert not changed and view is payload
    points = [
        {
            "spot_price": 80000,
            "skew_25d": 0.1,
            "skew_25d_source": "model_estimate",
            "put_call_oi_ratio": 0,
        },
        {"spot_price": 80000, "skew_25d": 0.2, "skew_25d_source": "provider"},
    ]
    before = deepcopy(points)
    projected = verified_price_history(points)
    assert points == before and projected[0]["spot_price"] is None
    assert projected[0]["skew_25d"] is None and projected[0]["put_call_oi_ratio"] == 0
    assert projected[1]["skew_25d"] == 0.2


def test_legacy_forward_without_cash_cannot_be_promoted_to_page_spot():
    row = normalized().model_copy(
        update={
            "bid": None,
            "ask": None,
            "mid": None,
            "mark_price": None,
            "price_contract_version": None,
        }
    )
    envelope = LiveSnapshotEnvelope(
        snapshot_state="live", options=[row], data_timestamp=NOW, primary_option_provider="deribit"
    )
    quarantine_option_prices(envelope)
    assert row.underlying_price == 84000
    assert "option_price_reference_unverified" in row.quality_notes
    result = BtcDerivativesService().build_dashboard(live_snapshot=envelope)
    assert result.hedge_context["spot_price"] is None
    assert result.options.chain[0].put.iv == 0.5
