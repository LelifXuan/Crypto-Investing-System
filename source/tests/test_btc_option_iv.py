"""Native IV units survive normalization, caches and derived-history projection."""

from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from test_btc_derivatives_skew_fallback import dashboard

from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope
from app.services.btc_derivatives.cached_iv_projection import project_cached_iv
from app.services.btc_derivatives.option_iv import (
    IV_VERSION,
    LEGACY_IV_REASON,
    current_iv,
    iv_coverage,
    quarantine_option_iv,
    verified_iv_history,
)
from app.services.btc_derivatives.service import BtcDerivativesService
from app.services.btc_derivatives.skew_contract import SKEW_VERSION
from app.services.btc_derivatives.sources.normalizer import (
    normalize_bybit_options,
    normalize_deribit_option,
    normalize_okx_options,
)

# The November option chain must be observed before its fixed expiry.
OPTION_SNAPSHOT_AT = datetime(2026, 10, 30, tzinfo=timezone.utc)


def quote(provider="deribit", value="2.5"):
    now = OPTION_SNAPSHOT_AT
    expires = datetime(2026, 11, 27, 8, tzinfo=timezone.utc)
    if provider == "deribit":
        return normalize_deribit_option(
            {
                "instrument_name": "BTC-27NOV26-80000-C",
                "mark_iv": value,
                "mark_price": "0.01",
                "underlying_price": "80000",
                "underlying_index": "BTC-27NOV26",
                "open_interest": "10",
            },
            collected_at=now,
            index_price=Decimal(80000),
            index_at=now,
        )
    if provider == "okx":
        return normalize_okx_options(
            [{"instId": "BTC-USD-261127-80000-C", "expTime": int(expires.timestamp() * 1000)}],
            [
                {
                    "instId": "BTC-USD-261127-80000-C",
                    "idxPx": "80000",
                    "bidPx": "0.01",
                    "askPx": "0.02",
                }
            ],
            [{"instId": "BTC-USD-261127-80000-C", "markVol": value, "fwdPx": "80000"}],
            collected_at=now,
            index_price=Decimal(80000),
            index_at=now,
        )[0]
    return normalize_bybit_options(
        [
            {
                "symbol": "BTC-27NOV26-80000-C-USDT",
                "baseCoin": "BTC",
                "quoteCoin": "USDT",
                "settleCoin": "USDT",
                "deliveryTime": int(expires.timestamp() * 1000),
            }
        ],
        [
            {
                "symbol": "BTC-27NOV26-80000-C-USDT",
                "markIv": value,
                "markPrice": "800",
                "underlyingPrice": "80000",
                "indexPrice": "80000",
            }
        ],
        collected_at=now,
        metadata_at=now,
    )[0]


def set_quote_prices(row, bid, ask, mark, at):
    """Build coherent native and converted legs for tests unrelated to FX."""
    from app.services.btc_derivatives.option_money import amount, midpoint
    from app.services.btc_derivatives.option_price_contract import inverse_expiry

    row.bid, row.ask, row.mark_price = amount(bid), amount(ask), amount(mark)
    row.index_price = Decimal(80000)
    factor = row.index_price if row.premium_currency == "BTC" else Decimal(1)
    row.native_bid = row.bid / factor if row.bid is not None else None
    row.native_ask = row.ask / factor if row.ask is not None else None
    row.native_mark = row.mark_price / factor if row.mark_price is not None else None
    row.mid = midpoint(row.bid, row.ask, row.mark_price)
    row.collected_at = row.observed_at = row.provider_timestamp = at
    row.valuation_at = row.native_quote_at = row.price_reference_at = at
    row.expires_at = inverse_expiry(row.expiry)
    expiry = row.expires_at.strftime("%d%b%y").upper()
    if row.provider == "deribit":
        row.underlying_index = f"BTC-{expiry}"


@pytest.mark.parametrize(
    "provider,value,expected",
    [
        ("deribit", "2.5", 0.025),
        ("deribit", "0.5", 0.005),
        ("deribit", "3", 0.03),
        ("deribit", "3.01", 0.0301),
        ("deribit", "10000", 100),
        ("okx", "0.5", 0.5),
        ("okx", "3.5", 3.5),
        ("okx", "3", 3),
        ("bybit", "0.5", 0.5),
        ("bybit", "3.5", 3.5),
        ("bybit", "3", 3),
    ],
)
def test_provider_units_do_not_depend_on_magnitude(provider, value, expected):
    row = quote(provider, value)
    assert row.iv == expected and current_iv(row)
    assert row.native_iv == Decimal(value) and row.iv_contract_version == IV_VERSION
    assert row.iv_source_unit == ("percent" if provider == "deribit" else "fraction")
    assert row.model_dump(mode="json")["native_iv"] == value


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "bad",
        True,
        False,
        "NaN",
        "Infinity",
        "-Infinity",
        "0",
        "-1",
        "1e-9999",
        "1e9999",
        "1e9999999",
    ],
)
@pytest.mark.parametrize("provider", ["deribit", "okx", "bybit"])
def test_nonusable_iv_stays_missing(provider, value):
    row = quote(provider, value)
    assert row.iv is None and "iv" in row.missing_fields
    assert current_iv(row) and iv_coverage([row])["status"] == "missing"


def test_native_iv_is_exact_and_does_not_lose_digits_in_json():
    value = "0.12345678901234567890123456789"
    row = quote("bybit", value)
    assert row.native_iv == Decimal(value)
    assert row.model_dump(mode="json")["native_iv"] == value


def test_okx_only_uses_documented_summary_iv_without_ticker_substitution():
    ticker = {"instId": "BTC-USD-261127-80000-C", "idxPx": "80000", "markVol": "0.5"}
    for summaries in ([], [{"instId": ticker["instId"], "markVol": "0"}]):
        row = normalize_okx_options([], [ticker], summaries)[0]
        assert row.iv is None and row.iv_source_field == "option_summary.markVol"


@pytest.mark.parametrize(
    "changes",
    [
        {"iv_source_unit": "fraction"},
        {"iv_source_field": "option_tickers.markVol"},
        {"native_iv": Decimal("250")},
        {"iv": 2.5},
        {"iv_contract_version": None},
    ],
)
def test_version_alone_does_not_validate_incoherent_inputs(changes):
    row = quote().model_copy(update=changes)
    assert not current_iv(row)
    envelope = LiveSnapshotEnvelope(snapshot_state="live", options=[row])
    quarantine_option_iv(envelope)
    assert envelope.snapshot_state == "stale" and row.iv is None
    assert row.mark_price == 800 and row.open_interest == 10
    assert LEGACY_IV_REASON in envelope.missing_reasons


def test_legacy_normalized_read_does_not_reinterpret_fraction_as_native_percent():
    row = quote().model_copy(update={"iv": 2.5, "native_iv": None, "iv_contract_version": None})
    envelope = LiveSnapshotEnvelope(snapshot_state="live", options=[row])
    quarantine_option_iv(envelope)
    assert row.iv is None  # No reverse engineering of a guessed stored number.
    notes = list(row.quality_notes)
    quarantine_option_iv(envelope)
    assert row.quality_notes == notes and row.mark_price == 800


def test_coverage_keeps_verified_missing_and_unverified_distinct():
    assert iv_coverage([quote()])["status"] == "verified"
    assert iv_coverage([quote(value=None)])["status"] == "missing"
    assert (
        iv_coverage([quote().model_copy(update={"iv_contract_version": None})])["status"]
        == "unverified"
    )
    mixed = iv_coverage(
        [quote(), quote(value=None).model_copy(update={"iv_contract_version": None})]
    )
    assert mixed["version"] == IV_VERSION and mixed["available_count"] == 1


def legacy_payload():
    result = dashboard(True).model_dump(mode="json")
    result["options"]["metrics"]["volatility_risk"] = {"state": "iv_high", "selected_atm_iv": 2.5}
    return result


def test_published_read_removes_all_iv_dependent_claims_but_keeps_prices_and_walls():
    original = legacy_payload()
    before = deepcopy(original)
    view, changed = project_cached_iv(original)
    assert changed and original == before and view["snapshot_state"] == "stale"
    assert view["options"]["walls"] == before["options"]["walls"]
    assert view["options"]["max_pain"] == before["options"]["max_pain"]
    for old_row, new_row in zip(before["options"]["chain"], view["options"]["chain"], strict=True):
        for side in ("call", "put"):
            if old_row[side]:
                assert new_row[side]["iv"] is None
                assert new_row[side]["bid"] == old_row[side]["bid"]
                assert new_row[side]["open_interest"] == old_row[side]["open_interest"]
    metrics = view["options"]["metrics"]
    assert metrics["skew_25d"]["put_call_skew"] is None
    assert metrics["volatility_risk"]["selected_atm_iv"] is None
    assert metrics["constant_maturity_protection_cost"]["put_protection_cost_pct"] is None
    assert view["joint_analysis"]["options_direction"]["state"] == "DATA_INSUFFICIENT"
    hedge = next(
        row for row in view["joint_analysis"]["inference_blocks"] if row["id"] == "hedge_cost"
    )
    assert hedge["tone"] == "data_insufficient"
    assert hedge["conclusion"] == "保护成本待确认" and not hedge["implication"]


def test_current_unit_contract_preserves_prices_volatility_and_read_identity():
    payload = legacy_payload()
    payload["data_quality"]["option_iv"] = iv_coverage([quote()])
    result, changed = project_cached_iv(payload)
    assert not changed and result is payload


def test_missing_status_cannot_validate_nonempty_legacy_iv_claims():
    payload = legacy_payload()
    payload["data_quality"]["option_iv"] = {"version": IV_VERSION, "status": "missing"}
    view, changed = project_cached_iv(payload)
    assert changed and view["options"]["metrics"]["volatility_risk"]["selected_atm_iv"] is None


def test_unrelated_option_metrics_do_not_trigger_iv_quarantine():
    payload = {"options": {"metrics": {"put_call_ratios": {"call_oi": 100}}}}
    view, changed = project_cached_iv(payload)
    assert not changed and view is payload


@pytest.mark.parametrize(
    "metrics",
    [
        {"volatility_risk": {"selected_atm_iv": 2.5}},
        {"skew_25d": {"risk_reversal": 0.1}},
        {"options_direction": {"state": "BALANCED"}},
    ],
)
def test_scalar_legacy_claims_are_quarantined_without_chain_rows(metrics):
    view, changed = project_cached_iv({"options": {"metrics": metrics}})
    assert changed and view["options"]["metrics"]["skew_25d"]["put_call_skew"] is None


def test_bare_legacy_option_judgment_is_removed_while_futures_direction_stays():
    from test_btc_derivatives_overview import analysis

    original = analysis(price_oi_state="price_down_oi_up", skew_state="put_skew_high")
    view, changed = project_cached_iv({"joint_analysis": original})
    assert changed and view["joint_analysis"]["options_direction"]["state"] == "DATA_INSUFFICIENT"
    before = {row["id"]: row for row in original["inference_blocks"]}
    after = {row["id"]: row for row in view["joint_analysis"]["inference_blocks"]}
    assert before["futures"]["conclusion"] == after["futures"]["conclusion"]
    assert after["options"]["tone"] == "data_insufficient"


def test_old_iv_history_cannot_be_promoted_by_new_25d_scope_contract():
    history = [
        {
            "timestamp": "2026-10-28",
            "skew_25d": 0.1,
            "skew_25d_contract_version": SKEW_VERSION,
            "put_protection_cost_pct": 0.02,
            "put_call_oi_ratio": 1.5,
        },
        {
            "timestamp": "2026-10-29",
            "skew_25d": 0.2,
            "put_protection_cost_pct": 0.03,
            "option_iv_contract_version": IV_VERSION,
            "protection_cost_contract_version": "bounded-option-protection.v1",
        },
    ]
    before = deepcopy(history)
    projected = verified_iv_history(history)
    assert history == before and projected[0]["skew_25d"] is None
    assert (
        projected[0]["put_protection_cost_pct"] is None and projected[0]["put_call_oi_ratio"] == 1.5
    )
    assert projected[1]["skew_25d"] == 0.2 and projected[1]["put_protection_cost_pct"] == 0.03


def cost_dashboard(premium, history=()):
    now = OPTION_SNAPSHOT_AT
    rows = []
    # Bracket 60D so a history comparison really has a constant-maturity basis.
    for expiry in ("2026-11-27", "2027-01-29"):
        for side, delta in (("call", 0.25), ("put", -0.25)):
            row = quote(value="50")
            row.expiry = expiry
            row.option_type = side
            row.instrument = f"BTC-{expiry}-80000-{side}"
            row.delta, row.open_interest = delta, 100
            set_quote_prices(row, premium, premium, premium, now)
            rows.append(row)
    return BtcDerivativesService().build_dashboard(
        live_snapshot=LiveSnapshotEnvelope(
            snapshot_state="live",
            options=rows,
            data_timestamp=now,
            primary_option_provider="deribit",
            key_level_history=list(history),
        ),
        expiry_mode="fixed",
        expiry="2026-11-27",
    )


@pytest.mark.parametrize(
    "premium,state",
    [
        (None, "data_insufficient"),
        (0, "unrated"),
        (1200, "unrated"),
        (1600, "unrated"),
        (2400, "unrated"),
    ],
)
def test_observed_protection_premium_has_no_uncalibrated_rating(premium, state):
    result = cost_dashboard(premium)
    regime = result.options.metrics["protection_cost_regime"]
    assert regime["state"] == state
    assert regime["current_put_cost_pct"] == (premium / 80000 if premium is not None else None)
    if premium is None:
        hedge = next(
            item for item in result.joint_analysis["inference_blocks"] if item["id"] == "hedge_cost"
        )
        assert hedge["tone"] == "data_insufficient" and not hedge["basis"]
        assert hedge["conclusion"] == "保护成本待确认"


@pytest.mark.parametrize("iv", ["iv_high", "iv_neutral", "data_insufficient"])
def test_independent_volatility_does_not_fill_a_missing_protection_cost(iv):
    from test_btc_derivatives_overview import analysis

    result = analysis(hedge_cost_state="data_insufficient", iv_state=iv)
    hedge = result["evidence_groups"]["hedge_cost"]
    assert hedge["tone"] == "data_insufficient" and hedge["confidence"] == "low"
    assert hedge["conclusion"] == "保护成本待确认" and not hedge["basis"]
    assert result["overview"]["direction"] == "neutral"


@pytest.mark.parametrize("include_verified", [True, False])
def test_unverified_iv_history_never_enters_cost_percentile_or_changes(include_verified):
    history = [
        {
            "timestamp": (
                datetime(2026, 10, 21, tzinfo=timezone.utc) + timedelta(days=day)
            ).isoformat(),
            "put_protection_cost_pct": 0.5,
            "constant_maturity_interpolated": True,
            "source_expiry": "2026-11-27",
            "maturity_bucket": "60D",
        }
        for day in range(8)
    ]
    if include_verified:
        history.append(
            {
                **history[-1],
                "timestamp": "2026-10-29T00:00:00Z",
                "put_protection_cost_pct": 0.01,
                "source_provider": "deribit",
                "option_iv_contract_version": IV_VERSION,
                "protection_cost_contract_version": "bounded-option-protection.v1",
                "option_price_contract_version": "option-price-reference.v1",
            }
        )
    before = deepcopy(history)
    result = cost_dashboard(1600, history)
    regime = result.options.metrics["protection_cost_regime"]
    assert history == before
    assert regime["history_percentile"] == (1 if include_verified else None)
    assert regime["change_1d"] == (1 if include_verified else None)
    assert regime["change_7d"] is None


@pytest.mark.asyncio
async def test_get_projection_never_fetches_or_writes_and_enqueues_existing_refresh(monkeypatch):
    from app.services.btc_derivatives import live_service

    payload = legacy_payload()
    before = deepcopy(payload)

    @asynccontextmanager
    async def session():
        yield object()

    repository = SimpleNamespace(
        get_page_snapshot_cache=AsyncMock(return_value=SimpleNamespace(payload_json=payload))
    )
    monkeypatch.setattr(live_service.db_manager, "session", session)
    monkeypatch.setattr(live_service, "MarketRepository", lambda _: repository)
    monkeypatch.setattr(live_service, "cache_status", lambda _: "fresh")
    for name in ("oi", "funding", "history", "quote", "basis", "clock", "skew"):
        monkeypatch.setattr(live_service, f"project_cached_{name}", lambda value: (value, False))
    collector = SimpleNamespace(
        snapshot=AsyncMock(side_effect=AssertionError("GET fetched source"))
    )
    reader = live_service.BtcDerivativesLiveService(collector=collector)
    reader.enqueue_refresh = Mock()
    result = await reader.dashboard()
    assert (
        result.cache_state == "stale"
        and result.options.metrics["skew_25d"]["put_call_skew"] is None
    )
    assert payload == before and result.options.walls == before["options"]["walls"]
    collector.snapshot.assert_not_awaited()
    reader.enqueue_refresh.assert_called_once()
