"""Protection costs must identify actual, bounded listed legs and their quotes."""

from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from test_btc_option_iv import cost_dashboard, quote, set_quote_prices

from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope
from app.services.btc_derivatives.archive import DerivativesArchive
from app.services.btc_derivatives.cached_protection_projection import project_cached_protection
from app.services.btc_derivatives.models import OptionQuote
from app.services.btc_derivatives.options_metrics import standardized_protection_costs
from app.services.btc_derivatives.protection_contract import (
    COST_FIELDS,
    PROTECTION_VERSION,
    protection_history_stats,
    verified_protection_history,
)
from app.services.btc_derivatives.service import BtcDerivativesService
from app.services.btc_derivatives.sources.cache import LiveSourceCache

AS_OF = date(2026, 10, 30)


def q(side="call", delta=0.25, **overrides):
    row = OptionQuote(
        "2026-11-27",
        85000 if side == "call" else 75000,
        side,
        delta=delta,
        iv=0.5,
        provider="deribit",
        bid=990,
        ask=1010,
        mark=1000,
        open_interest=100,
        volume_24h=20,
    )
    return replace(row, **overrides)


def costs(rows, spot=80000):
    return standardized_protection_costs(rows, spot_price=spot, as_of=AS_OF)


@pytest.mark.parametrize(
    "delta", [0, 0.01, 0.099, 0.401, 0.99, -0.25, True, float("nan"), float("inf")]
)
def test_unusable_native_call_delta_never_becomes_an_estimated_25d_leg(monkeypatch, delta):
    def forbidden(*args, **kwargs):
        raise AssertionError("Native Delta must not be replaced")

    monkeypatch.setattr("app.services.btc_derivatives.options_metrics.model_delta", forbidden)
    result = costs([q(delta=delta), q("put", -0.25)])
    assert result[COST_FIELDS[0]] is None and result[COST_FIELDS[1]] == 0.0125
    assert "call" not in result["selection"]


@pytest.mark.parametrize("delta", [0, -0.01, -0.099, -0.401, -1.1, 0.25, False])
def test_put_delta_requires_its_own_sign_and_band(delta):
    result = costs([q(), q("put", delta)])
    assert result[COST_FIELDS[0]] == 0.0125 and result[COST_FIELDS[1]] is None


def test_missing_native_delta_can_use_model_without_misreporting_coverage():
    result = costs([q(), q("put", None), q(delta=1, strike=100000)])
    assert result[COST_FIELDS[1]] is not None and result["delta_source"] == "mixed"
    assert result["selection"]["call"]["delta_source"] == "provider"
    assert result["selection"]["put"]["delta_source"] == "model_estimate"
    assert "short_call" not in result["selection"]


@pytest.mark.parametrize("value", [None, True, 0, -0.1, float("nan"), float("inf")])
def test_invalid_iv_does_not_create_a_protection_observation(value):
    assert costs([q(iv=value)])[COST_FIELDS[0]] is None


@pytest.mark.parametrize(
    "overrides", [{"provider": "okx"}, {"provider": None}, {"expiry": "2026-12-25"}]
)
def test_mixed_scope_cannot_define_one_cost(overrides):
    result = costs([q(), q("put", -0.25, **overrides)])
    assert all(result[field] is None for field in COST_FIELDS)


@pytest.mark.parametrize("spot", [None, 0, -1, True, float("inf")])
def test_missing_or_invalid_denominator_never_produces_zero_cost(spot):
    assert all(costs([q()], spot)[field] is None for field in COST_FIELDS)


def test_no_overflow_or_negative_premium_is_promoted_to_a_cost():
    assert costs([q(bid=-1, ask=-1, mark=-1)])[COST_FIELDS[0]] is None
    assert costs([q(bid=1e308, ask=1e308, mark=1e308)], 1e-320)[COST_FIELDS[0]] is None
    zero = costs([q(bid=None, ask=None, mark=0)])
    assert zero[COST_FIELDS[0]] == 0 and zero["selection"]["call"]["price_source"] == "mark"


def test_actual_premium_and_delta_are_kept_without_fabricating_an_exact_25d_strike():
    result = costs([q(delta=0.22)])
    leg = result["selection"]["call"]
    assert leg["delta"] == 0.22 and leg["target_delta"] == 0.25
    assert Decimal(leg["strike"]) == 85000 and Decimal(leg["premium"]) == 1000
    assert result["contract_version"] == PROTECTION_VERSION


def test_10d_leg_is_distinct_and_outside_band_does_not_become_a_spread():
    result = costs([q(), q(delta=0.16, strike=100000, bid=190, ask=210)])
    assert result[COST_FIELDS[2]] is None and "short_call" not in result["selection"]
    result = costs([q(), q(delta=0.10, strike=100000, bid=190, ask=210)])
    assert result[COST_FIELDS[2]] == 0.01
    assert result["selection"]["short_call"]["delta"] == 0.1


def test_inverted_vertical_quote_is_not_clamped_to_a_free_hedge():
    result = costs([q(), q(delta=0.10, strike=100000, bid=1190, ask=1210)])
    assert result[COST_FIELDS[2]] is None
    assert result["spread_reason"] == "inverted_vertical_premium"
    assert result[COST_FIELDS[0]] == 0.0125


def test_conflicting_contract_is_order_independent_but_identical_repeat_is_harmless():
    rows = [q(), q(mark=2000, bid=1990, ask=2010), q("put", -0.25)]
    for ordered in (rows, list(reversed(rows))):
        result = costs(ordered)
        assert result[COST_FIELDS[0]] is None and result[COST_FIELDS[1]] == 0.0125
    assert costs([q(), q()])[COST_FIELDS[0]] == 0.0125


def test_put_liquidity_is_independent_of_missing_call_quotes():
    result = costs([q(bid=None, ask=None, mark=1000), q("put", -0.25)])
    assert result["liquidity_status"] == "degraded"
    assert result["put_liquidity_status"] == "usable"
    assert result["selection"]["call"]["price_source"] == "mark"


def test_premium_midpoint_retains_decimal_input_precision():
    result = costs(
        [
            q(
                bid=Decimal("0.12345678901234567890123456789"),
                ask=Decimal("0.12345678901234567890123456791"),
            )
        ]
    )
    assert Decimal(result["selection"]["call"]["premium"]) == Decimal(
        "0.12345678901234567890123456790"
    )


@pytest.mark.parametrize(
    "updates", [{"expiry": "2026-10-29"}, {"expiry": "bad"}, {"provider": None}]
)
def test_scope_must_be_known_and_unexpired(updates):
    result = costs([q(**updates)])
    assert all(result[field] is None for field in COST_FIELDS)


def test_maturity_status_and_sources_belong_to_each_metric():
    now = datetime(2026, 10, 30, tzinfo=timezone.utc)
    rows = []
    for expiry, sides in (("2026-11-27", ("call",)), ("2027-01-29", ("call", "put"))):
        for side in sides:
            row = quote(value="50")
            row.expiry, row.option_type = expiry, side
            row.instrument = f"BTC-{expiry}-80000-{side}"
            row.delta = 0.25 if side == "call" else -0.25
            set_quote_prices(row, 1600, 1600, 1600, now)
            rows.append(row)
    result = BtcDerivativesService().build_dashboard(
        live_snapshot=LiveSnapshotEnvelope(
            snapshot_state="live",
            options=rows,
            data_timestamp=now,
            primary_option_provider="deribit",
        ),
        maturity_bucket="60D",
    )
    cost = result.options.metrics["constant_maturity_protection_cost"]
    mapping = cost["interpolation_by_metric"]
    assert mapping[COST_FIELDS[0]]["status"] == "interpolated"
    assert mapping[COST_FIELDS[1]]["status"] == "single_source"
    assert cost["interpolation_status"] == "single_source"
    assert cost["sources"] == [{"expiry": "2027-01-29", "dte": 91}]
    assert mapping[COST_FIELDS[1]]["sources"][0]["selection"]["put"]["delta"] == -0.25


def test_legacy_cost_history_does_not_clear_independent_pcr_or_zero_values():
    payload = cost_dashboard(1600).model_dump(mode="json")
    chart = {
        "metadata": {"points": [{"put_protection_cost_pct": 0.2, "put_call_oi_ratio": 0}]},
        "datasets": [{"label": "Put 保护成本", "data": [0.2]}, {"label": "OI PCR", "data": [0]}],
        "status": "ok",
    }
    payload["options"]["charts"]["options_risk_premium_history"] = chart
    before = deepcopy(payload)
    view, changed = project_cached_protection(payload)
    target = view["options"]["charts"]["options_risk_premium_history"]
    assert changed and payload == before
    assert target["datasets"][0]["data"] == [None]
    assert target["datasets"][1]["data"] == [0] and target["status"] == "ok"
    assert view["options"]["metrics"]["constant_maturity_protection_cost"][COST_FIELDS[1]] == 0.02


def test_old_cost_history_is_not_validated_by_the_iv_unit_version():
    rows = [
        {
            "timestamp": "2026-10-29",
            "put_protection_cost_pct": 0.02,
            "option_iv_contract_version": "option-iv-unit.v1",
            "skew_25d": 0.1,
            "put_call_oi_ratio": 1.5,
        }
    ]
    before = deepcopy(rows)
    projected = verified_protection_history(rows)
    assert rows == before and projected[0][COST_FIELDS[1]] is None
    assert projected[0]["skew_25d"] == 0.1 and projected[0]["put_call_oi_ratio"] == 1.5
    rows[0]["protection_cost_contract_version"] = PROTECTION_VERSION
    assert verified_protection_history(rows) == rows


def legacy_payload():
    result = cost_dashboard(1600).model_dump(mode="json")
    result["options"]["metrics"]["constant_maturity_protection_cost"].pop("contract_version")
    for term in result["options"]["maturity_ladder"]:
        term["protection_cost"].pop("contract_version")
    return result


def test_legacy_cost_projection_keeps_iv_skew_prices_oi_and_direction():
    payload = legacy_payload()
    before = deepcopy(payload)
    view, changed = project_cached_protection(payload)
    assert changed and payload == before and view["snapshot_state"] == "stale"
    for field in ("chain", "walls", "max_pain"):
        assert view["options"][field] == payload["options"][field]
    assert view["options"]["metrics"]["skew_25d"] == payload["options"]["metrics"]["skew_25d"]
    assert (
        view["joint_analysis"]["options_direction"]
        == payload["joint_analysis"]["options_direction"]
    )
    assert (
        view["joint_analysis"]["overview"]["direction"]
        == payload["joint_analysis"]["overview"]["direction"]
    )
    assert view["options"]["metrics"]["constant_maturity_protection_cost"][COST_FIELDS[1]] is None
    assert view["joint_analysis"]["evidence_groups"]["hedge_cost"]["tone"] == "data_insufficient"
    assert view["options"]["maturity_ladder"][0]["protection_cost"][COST_FIELDS[1]] is None
    unchanged, again = project_cached_protection(view)
    assert not again and unchanged is view


def test_current_contract_keeps_read_identity_and_does_not_create_refresh():
    payload = cost_dashboard(1600).model_dump(mode="json")
    view, changed = project_cached_protection(payload)
    assert not changed and view is payload


@pytest.mark.asyncio
async def test_legacy_get_is_read_only_and_follows_existing_refresh(monkeypatch):
    from app.services.btc_derivatives import live_service

    original = legacy_payload()
    before = deepcopy(original)

    @asynccontextmanager
    async def session():
        yield object()

    repository = SimpleNamespace(
        get_page_snapshot_cache=AsyncMock(return_value=SimpleNamespace(payload_json=original))
    )
    monkeypatch.setattr(live_service.db_manager, "session", session)
    monkeypatch.setattr(live_service, "MarketRepository", lambda _: repository)
    monkeypatch.setattr(live_service, "cache_status", lambda _: "fresh")
    for name in ("oi", "funding", "history", "quote", "basis", "clock", "skew", "iv"):
        monkeypatch.setattr(live_service, f"project_cached_{name}", lambda value: (value, False))
    collector = SimpleNamespace(snapshot=AsyncMock(side_effect=AssertionError("GET fetched")))
    reader = live_service.BtcDerivativesLiveService(collector=collector)
    reader.enqueue_refresh = Mock()
    response = await reader.dashboard()
    assert response.cache_state == "stale" and original == before
    assert response.options.metrics["constant_maturity_protection_cost"][COST_FIELDS[1]] is None
    collector.snapshot.assert_not_awaited()
    reader.enqueue_refresh.assert_called_once()


def history_point(day, value, **updates):
    return {
        "timestamp": f"2026-10-{day:02}T00:00:00Z",
        "put_protection_cost_pct": value,
        "source_provider": "deribit",
        "maturity_bucket": "60D",
        "constant_maturity_interpolated": True,
        "option_iv_contract_version": "option-iv-unit.v1",
        "option_price_contract_version": "option-price-reference.v1",
        "protection_cost_contract_version": PROTECTION_VERSION,
        **updates,
    }


def test_statistics_use_exact_previous_dates_and_exclude_current_future_and_intraday_duplicates():
    rows = [
        history_point(23, 0.005),
        history_point(29, 0.01),
        history_point(30, 0.02),
        history_point(31, 1),
        history_point(29, 0.015, timestamp="2026-10-29T23:00:00Z"),
    ]
    stats = protection_history_stats(
        rows,
        0.03,
        as_of=datetime(2026, 10, 30, tzinfo=timezone.utc),
        provider="deribit",
        bucket="60D",
    )
    assert stats["change_1d"] == 1 and stats["change_7d"] == pytest.approx(5)
    assert stats["history_percentile"] == 1
    gaps = protection_history_stats(
        [history_point(22, 0.005), history_point(28, 0.01)],
        0.02,
        as_of=datetime(2026, 10, 30, tzinfo=timezone.utc),
        provider="deribit",
        bucket="60D",
    )
    assert gaps["change_1d"] is None and gaps["change_7d"] is None


@pytest.mark.parametrize(
    "updates",
    [
        {"source_provider": "okx"},
        {"maturity_bucket": "90D"},
        {"constant_maturity_interpolated": False},
        {"option_iv_contract_version": None},
        {"protection_cost_contract_version": None},
        {"timestamp": "2026-10-29"},
        {"put_protection_cost_pct": True},
    ],
)
def test_statistics_do_not_mix_scope_unknown_clocks_or_unverified_history(updates):
    stats = protection_history_stats(
        [history_point(29, 0.01, **updates)],
        0.02,
        as_of=datetime(2026, 10, 30, tzinfo=timezone.utc),
        provider="deribit",
        bucket="60D",
    )
    assert stats["history_sample_days"] == 0
    assert all(value is None for key, value in stats.items() if key != "history_sample_days")


def test_conflicting_latest_day_is_not_arbitrarily_selected_and_utc_boundary_is_respected():
    rows = [history_point(29, 0.01), history_point(29, 0.03)]
    assert (
        protection_history_stats(
            rows,
            0.02,
            as_of=datetime(2026, 10, 30, tzinfo=timezone.utc),
            provider="deribit",
            bucket="60D",
        )["change_1d"]
        is None
    )
    rows = [history_point(29, 0.01, timestamp="2026-10-30T07:30:00+08:00")]
    assert (
        protection_history_stats(
            rows,
            0.02,
            as_of=datetime(2026, 10, 30, tzinfo=timezone.utc),
            provider="deribit",
            bucket="60D",
        )["change_1d"]
        == 1
    )


@pytest.mark.asyncio
async def test_forced_publication_preserves_original_archive_and_records_one_cost_contract(
    tmp_path,
):
    from app.services.btc_derivatives.live_service import BtcDerivativesLiveService

    now = datetime(2026, 10, 30, tzinfo=timezone.utc)
    archive = DerivativesArchive(tmp_path / "archive")
    cache = LiveSourceCache(tmp_path / "cache")
    prior = history_point(29, 0.01)
    archive.append(
        provider="derived",
        underlying="BTC",
        data_type="daily_metrics",
        captured_at=now - timedelta(days=1),
        records=[prior],
    )
    original = {path: path.read_bytes() for path in (tmp_path / "archive").rglob("*.gz")}
    rows = []
    for expiry in ("2026-11-27", "2027-01-29"):
        for side, delta in (("call", 0.25), ("put", -0.25)):
            row = quote(value="50")
            row.expiry, row.option_type, row.delta = expiry, side, delta
            row.instrument = f"BTC-{expiry}-80000-{side}"
            set_quote_prices(row, 1600, 1600, 1600, now)
            rows.append(row)
    envelope = LiveSnapshotEnvelope(
        snapshot_state="live", options=rows, data_timestamp=now, primary_option_provider="deribit"
    )
    collector = SimpleNamespace(
        snapshot=AsyncMock(return_value=envelope), archive=archive, cache=cache
    )
    reader = BtcDerivativesLiveService(collector=collector)
    reader._publish_dashboard = AsyncMock()
    result = await reader.dashboard(force=True)
    records = archive.read_records(data_type="daily_metrics", underlying="BTC")
    newest = max(records, key=lambda row: row["timestamp"])
    assert newest["protection_cost_contract_version"] == PROTECTION_VERSION
    assert newest["constant_maturity_comparable"] and newest["put_protection_cost_pct"] == 0.02
    assert len(newest["interpolation_by_metric"][COST_FIELDS[1]]["sources"]) == 2
    assert result.options.metrics["protection_cost_regime"]["change_1d"] == 1
    assert all(path.read_bytes() == content for path, content in original.items())
    assert cache.read_history()[0]["protection_cost_contract_version"] == PROTECTION_VERSION
    reader._publish_dashboard.assert_awaited_once()
