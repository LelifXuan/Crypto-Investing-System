"""BTC quotation, positional identity and original receipt across read paths."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext

import pytest

from app.schemas.btc_derivatives import FuturesRow
from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope
from app.services.btc_derivatives.cached_quote_projection import (
    project_cached_quote,
    quarantine_perpetual_snapshot,
)
from app.services.btc_derivatives.contract_oi_history import native_point, pair_contract_oi
from app.services.btc_derivatives.futures_metrics import futures_metrics
from app.services.btc_derivatives.futures_read_model import futures_read_rows, futures_snapshots
from app.services.btc_derivatives.sources.adapters import AdapterResult, PublicProviderAdapter
from app.services.btc_derivatives.sources.hyperliquid_inputs import hyperliquid_perpetual
from app.services.btc_derivatives.sources.perpetual_inputs import perpetual_gaps
from app.services.btc_derivatives.sources.perpetual_retention import (
    expire_retained_fields,
    retain_perpetuals,
)
from app.services.btc_derivatives.sources.registry import PROVIDER_REGISTRY

NOW = datetime(2026, 10, 30, 0, 0, tzinfo=timezone.utc)


def payload():
    return [
        {"collateralToken": 0, "universe": [{"name": "ETH"}, {"name": "BTC"}]},
        [
            {"markPx": "2000", "openInterest": "999"},
            {
                "markPx": "80000.123456789",
                "oraclePx": "80001.25",
                "openInterest": "12.123456789123456789",
                "dayNtlVlm": "123456789.123456789",
                "funding": "0.0000125",
            },
        ],
    ]


def normalized(raw=None, at=NOW):
    return hyperliquid_perpetual(
        payload() if raw is None else raw, received_at={"meta_and_contexts": at}
    )


def test_native_quote_is_usdt_not_collateral_or_usd_and_clock_is_received():
    raw = payload()
    before = deepcopy(raw)
    row = normalized(raw)
    assert row.input_contract_version == "hyperliquid-btc-perpetual.v1"
    assert row.quote_currency == row.oi_currency == "USDT"
    assert row.open_interest_usd is row.volume_24h_usd is row.provider_timestamp is None
    assert row.native_oi_unit == "BTC" and row.native_open_interest == Decimal(
        "12.123456789123456789"
    )
    with localcontext() as ctx:
        ctx.prec = 100
        assert row.open_interest_quote == row.native_open_interest * row.mark_price
    assert row.volume_24h_quote == Decimal("123456789.123456789")
    assert row.funding_rate == 0.0000125 and row.funding_period_minutes == 60
    assert set(row.field_clock_basis.values()) == {"received"}
    assert set(row.field_timestamps.values()) == {NOW}
    assert native_point(row).clock_basis == "received"
    assert raw == before and not perpetual_gaps("hyperliquid", [row])


@pytest.mark.parametrize("bad", [None, {}, [], [None, []], [{"universe": []}, {}]])
def test_invalid_shape_keeps_a_single_canonical_missing_slot(bad):
    row = normalized(bad) if bad is not None else hyperliquid_perpetual(None)
    assert row.instrument == "BTC-PERP" and row.mark_price is None
    assert row.open_interest_quote is None and native_point(row) is None


@pytest.mark.parametrize("collateral", [True, False, "0", 1, None])
def test_other_or_unverified_collateral_cannot_inherit_default_dex_identity(collateral):
    raw = payload()
    raw[0]["collateralToken"] = collateral
    assert normalized(raw).mark_price is None


def test_positional_truncation_conflicting_btc_and_delisted_assets_are_rejected():
    raw = payload()
    raw[1].pop()
    assert normalized(raw).mark_price is None
    raw = payload()
    raw[0]["universe"].append({"name": "BTC"})
    raw[1].append({**raw[1][1], "markPx": "1"})
    assert normalized(raw).native_open_interest is None
    raw[1][-1] = deepcopy(raw[1][1])
    assert normalized(raw).native_open_interest is not None  # Identical repeat is idempotent.
    for flag in [True, "false", 0]:
        raw = payload()
        raw[0]["universe"][1]["isDelisted"] = flag
        assert normalized(raw).mark_price is None


@pytest.mark.parametrize("bad", [True, "NaN", "Infinity", "1e101", "-1", 1.25])
def test_invalid_quantity_does_not_erase_valid_independent_price_or_rate(bad):
    raw = payload()
    raw[1][1]["openInterest"] = bad
    row = normalized(raw)
    assert row.native_open_interest is row.open_interest_quote is None
    assert row.mark_price == Decimal("80000.123456789") and row.funding_rate == 0.0000125


def test_missing_price_preserves_zero_quantity_without_manufacturing_money_or_basis():
    raw = payload()
    raw[1][1].update(markPx=None, openInterest="0", dayNtlVlm="0", funding="0")
    row = normalized(raw)
    assert row.native_open_interest == row.volume_24h_quote == row.funding_rate == 0
    assert row.mark_price is row.open_interest_quote is row.basis_pct is None
    assert native_point(row).value == 0


@pytest.mark.parametrize(
    "receipt", [{}, {"meta_and_contexts": None}, {"meta_and_contexts": NOW.replace(tzinfo=None)}]
)
def test_missing_original_receipt_never_uses_normalization_time(receipt):
    row = hyperliquid_perpetual(payload(), received_at=receipt, collected_at=NOW)
    assert row.mark_price is row.funding_rate is row.native_open_interest is None


def test_same_context_oracle_basis_never_borrows_option_chain_usd_price():
    row = normalized()
    output, _ = futures_read_rows(futures_snapshots([row]), as_of=NOW.date(), spot_price=1)
    assert output[0]["basis_pct"] == pytest.approx((80000.123456789 - 80001.25) / 80001.25)
    assert "oraclePx" in output[0]["field_sources"]["basis_pct"]
    assert output[0]["field_clock_basis"]["basis_pct"] == "received"
    raw = payload()
    del raw[1][1]["oraclePx"]
    row = normalized(raw)
    output, _ = futures_read_rows(futures_snapshots([row]), as_of=NOW.date(), spot_price=1)
    assert output[0]["basis_pct"] is None


def test_sampling_pairs_native_receipt_quantity_without_using_mark_valued_usdt():
    prior = normalized(at=NOW - timedelta(hours=24))
    record = prior.model_dump(mode="json") | {"archive_content_hash": "a" * 64}
    current = payload()
    current[1][1]["markPx"] = "1"
    paired = pair_contract_oi([normalized(current)], [record], as_of=NOW)[0]
    assert paired.oi_comparison.change_pct == 0
    assert paired.oi_comparison.clock_basis == "received"


@pytest.mark.parametrize("mismatch", ["quote", "source", "clock_basis"])
def test_new_sampling_contract_cannot_accept_an_ambiguous_clock_or_input_identity(mismatch):
    row = normalized()
    if mismatch == "quote":
        row.quote_currency = "USDC"
    elif mismatch == "source":
        row.field_sources["native_open_interest"] = "another_context.openInterest"
    else:
        row.field_clock_basis["native_open_interest"] = "source"
    assert native_point(row) is None


def test_retention_and_dto_preserve_field_clock_basis_and_original_receipt():
    prior = normalized(at=NOW - timedelta(minutes=5))
    current = payload()
    current[1][1].update(markPx=None, funding=None)
    kept = retain_perpetuals([normalized(current)], [prior], as_of=NOW, max_age_seconds=7200)[0]
    assert kept.collected_at == NOW
    assert kept.native_open_interest == prior.native_open_interest
    assert "native_open_interest" not in kept.retained_fields
    assert kept.field_timestamps["mark_price"] == prior.collected_at
    assert kept.field_clock_basis["mark_price"] == "received"
    assert kept.field_timestamps["native_open_interest"] == NOW
    output, _ = futures_read_rows(futures_snapshots([kept]), as_of=NOW.date())
    dto = FuturesRow.model_validate(output[0])
    assert dto.model_dump(mode="json")["field_clock_basis"]["funding_rate"] == "received"
    assert expire_retained_fields([dto], as_of=NOW + timedelta(hours=3), max_age_seconds=7200)
    assert dto.mark_price is None


def test_legacy_hyper_usd_conversion_and_cross_currency_basis_withdraw_on_read_copy():
    old = normalized()
    old.input_contract_version = None
    old.quote_currency = old.oi_currency = None
    old.open_interest_usd = Decimal("999999999")
    old.open_interest_quote = None
    before = old.model_dump(mode="json")
    envelope = LiveSnapshotEnvelope(snapshot_state="live", perps=[old], data_timestamp=NOW)
    quarantine_perpetual_snapshot(envelope)
    row = envelope.perps[0]
    assert row.open_interest_usd is row.open_interest_quote is row.basis_pct is None
    assert row.quote_currency == "USDT" and "mark_price" in row.retained_fields
    assert old.model_dump(mode="json") == before
    cached = {
        "data_timestamp": NOW.isoformat(),
        "futures": {"rows": [{**before, "exchange": "hyperliquid", "timestamp": NOW.isoformat()}]},
    }
    projected, changed = project_cached_quote(cached)
    assert changed and projected["futures"]["rows"][0]["open_interest_usd"] is None
    assert cached["futures"]["rows"][0]["open_interest_usd"] == "999999999"


def test_adapter_preserves_receipt_and_does_not_promote_http_success_to_field_coverage():
    adapter = PublicProviderAdapter(PROVIDER_REGISTRY["hyperliquid"], None, None)
    result = AdapterResult(provider="hyperliquid")
    adapter._normalize(
        {"meta_and_contexts": payload()}, result, received_at={"meta_and_contexts": NOW}
    )
    assert len(result.perps) == 1 and result.perps[0].collected_at == NOW
    bad = payload()
    bad[0]["universe"][1]["name"] = "ETH"
    adapter._normalize({"meta_and_contexts": bad}, result, received_at={"meta_and_contexts": NOW})
    assert perpetual_gaps("hyperliquid", result.perps)
    assert (
        futures_metrics(futures_snapshots([normalized()]), price_change_pct=None)[
            "aggregate_oi_usd"
        ]
        is None
    )
