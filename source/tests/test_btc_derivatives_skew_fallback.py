"""25D scope, signed deltas and bounded interpolation supersede stitched skew."""

from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope, NormalizedOptionQuote
from app.services.btc_derivatives.cached_skew_projection import project_cached_skew
from app.services.btc_derivatives.chart_builder import build_consolidated_dashboard_charts
from app.services.btc_derivatives.models import OptionQuote
from app.services.btc_derivatives.option_iv import IV_VERSION
from app.services.btc_derivatives.options_metrics import skew_25d
from app.services.btc_derivatives.service import BtcDerivativesService
from app.services.btc_derivatives.skew_contract import SKEW_VERSION, verified_skew_history

AS_OF = date(2026, 7, 14)


def q(side, *, expiry="2026-09-25", provider="deribit", delta=None, iv=0.5, strike=None):
    return OptionQuote(
        expiry,
        strike or (68000 if side == "call" else 60000),
        side,
        iv=iv,
        delta=delta,
        provider=provider,
        bid=900,
        ask=1000,
        mark=950,
    )


def pair():
    return [q("call", delta=0.25, iv=0.4), q("put", delta=-0.25, iv=0.5)]


def test_complete_native_pair_keeps_rr_sign_and_records_actual_anchors():
    result = skew_25d(pair(), as_of=AS_OF)
    assert result["status"] == "ok" and result["put_call_skew"] == 0.1
    assert result["risk_reversal"] == -0.1
    assert result["contract_version"] == SKEW_VERSION
    assert result["expiry"] == "2026-09-25" and result["provider"] == "deribit"
    assert result["delta_source"] == "provider" and result["provider_delta_coverage"] == 1
    assert result["evidence"]["put"][0]["delta"] == -0.25


def test_missing_call_never_borrows_from_another_expiry():
    result = skew_25d(
        [pair()[1]], 63000, as_of=AS_OF, fallback_quotes=[replace(pair()[0], expiry="2026-08-28")]
    )
    assert result["status"] == "data_insufficient"
    assert result["put_call_skew"] is None and result["fallback_sides"] == []


@pytest.mark.parametrize(
    "change", [{"expiry": "2026-08-28"}, {"provider": "okx"}, {"provider": None}]
)
def test_mixed_scope_cannot_form_a_pair(change):
    rows = pair()
    rows[1] = replace(rows[1], **change)
    assert skew_25d(rows, as_of=AS_OF)["status"] == "data_insufficient"


@pytest.mark.parametrize(
    "delta", [0, 0.01, 0.099, 0.401, 0.9, -0.25, True, float("nan"), float("inf")]
)
def test_unusable_native_call_is_not_substituted_by_a_model(delta):
    result = skew_25d([replace(pair()[0], delta=delta), pair()[1]], 63000, as_of=AS_OF)
    assert result["status"] == "data_insufficient" and result["put_call_skew"] is None


@pytest.mark.parametrize("delta", [0.25, 0, -0.01, -0.099, -0.401, -1.1])
def test_put_requires_negative_near_25d_delta(delta):
    assert (
        skew_25d([pair()[0], replace(pair()[1], delta=delta)], 63000, as_of=AS_OF)["status"]
        == "data_insufficient"
    )


def test_near_sample_and_bracket_are_bounded_on_both_sides():
    rows = [
        q("call", strike=67000, delta=0.1, iv=0.4),
        q("call", strike=69000, delta=0.4, iv=0.6),
        q("put", delta=-0.18, iv=0.7),
    ]
    result = skew_25d(rows, as_of=AS_OF)
    assert result["status"] == "ok" and result["delta_band"] == "near_25d"
    assert result["interpolated"] and result["call_iv"] == pytest.approx(0.5)
    assert len(result["evidence"]["call"]) == 2
    wide = [replace(rows[0], delta=0.001), replace(rows[1], delta=0.999), rows[2]]
    assert skew_25d(wide, as_of=AS_OF)["status"] == "data_insufficient"


def test_model_provenance_counts_only_selected_anchors():
    rows = [q("call", delta=0.25, iv=0.4), q("put", strike=55000, iv=0.52)]
    result = skew_25d(rows, 63000, as_of=AS_OF)
    assert result["status"] == "ok" and result["delta_source"] == "mixed"
    assert result["provider_delta_coverage"] == 0.5
    model = skew_25d(
        [replace(row, delta=None) for row in rows] + [q("call", strike=99000, delta=0.99)],
        63000,
        as_of=AS_OF,
    )
    assert model["status"] == "ok" and model["delta_source"] == "model_estimate"
    assert model["provider_delta_coverage"] == 0


@pytest.mark.parametrize("iv", [None, 0, -0.1, True, float("nan"), float("inf")])
def test_invalid_iv_never_produces_a_direction(iv):
    assert (
        skew_25d([replace(pair()[0], iv=iv), pair()[1]], as_of=AS_OF)["status"]
        == "data_insufficient"
    )


def test_conflicting_duplicate_contract_does_not_depend_on_row_order():
    rows = pair() + [replace(pair()[0], iv=0.9)]
    for ordered in (rows, list(reversed(rows))):
        assert skew_25d(ordered, as_of=AS_OF)["status"] == "data_insufficient"
    assert skew_25d(pair() + pair(), as_of=AS_OF)["put_call_skew"] == 0.1


def dashboard(include_call=False):
    now = datetime(2026, 7, 14, tzinfo=timezone.utc)
    rows = [replace(row, expiry="2026-08-28") for row in pair()] + [pair()[1]]
    if include_call:
        rows.append(pair()[0])
    options = [
        NormalizedOptionQuote(
            provider=row.provider,
            instrument=f"BTC-{row.expiry}-{row.strike}-{row.option_type}",
            expiry=row.expiry,
            strike=row.strike,
            option_type=row.option_type,
            iv=row.iv,
            delta=row.delta,
            bid=900,
            ask=1000,
            mark_price=950,
            underlying_price=63000,
            open_interest=100,
            volume_24h=10,
            collected_at=now,
        )
        for row in rows
    ]
    return BtcDerivativesService().build_dashboard(
        live_snapshot=LiveSnapshotEnvelope(
            snapshot_state="live",
            data_timestamp=now,
            primary_option_provider="deribit",
            options=options,
        ),
        expiry="2026-09-25",
        expiry_mode="fixed",
    )


def test_dashboard_keeps_complete_other_term_without_filling_selected_term():
    result = dashboard()
    assert result.options.metrics["skew_25d"]["status"] == "data_insufficient"
    terms = {row["expiry"]: row["skew_25d"] for row in result.options.maturity_ladder}
    assert terms["2026-08-28"]["status"] == "ok"
    assert terms["2026-09-25"]["put_call_skew"] is None
    assert result.options.metrics["options_direction"]["term_states"] == {
        "near_term": "DOWNSIDE_PROTECTION"
    }


def test_historical_projection_preserves_ratios_and_original_fact():
    points = [
        {
            "timestamp": "2026-07-13T12:00:00Z",
            "skew_25d": 0.2,
            "skew_25d_source": "cross_expiry",
            "put_call_oi_ratio": 2,
        },
        {
            "timestamp": "2026-07-14T12:00:00Z",
            "skew_25d": 0.1,
            "skew_25d_source": "provider",
            "skew_25d_contract_version": SKEW_VERSION,
            "option_iv_contract_version": IV_VERSION,
        },
    ]
    before = deepcopy(points)
    result = verified_skew_history(points)
    assert points == before and result[0]["skew_25d"] is None
    assert result[0]["put_call_oi_ratio"] == 2 and result[1]["skew_25d"] == 0.1
    charts = build_consolidated_dashboard_charts(
        price_history=[],
        futures_rows=[],
        basis_points=[],
        atm_iv_points=[],
        strike_rows=[],
        history=[],
        risk_history=points,
        spot_price=63000,
        call_wall=None,
        put_wall=None,
        max_pain=None,
    )["charts"]
    series = {
        row["label"]: row["data"] for row in charts["options_risk_premium_history"]["datasets"]
    }
    assert series["25D Skew"] == [None, 0.1] and series["Put/Call OI"] == [2, None]


def test_legacy_published_skew_is_withdrawn_while_other_readouts_remain():
    payload = dashboard().model_dump(mode="json")
    for scope in [
        payload["options"]["metrics"]["skew_25d"],
        *[row["skew_25d"] for row in payload["options"]["maturity_ladder"]],
    ]:
        scope.pop("contract_version", None)
        scope.update(status="ok", delta_source="cross_expiry", put_call_skew=0.2)
    before = deepcopy(payload)
    projected, changed = project_cached_skew(payload)
    assert changed and payload == before
    assert projected["snapshot_state"] == "stale"
    assert projected["options"]["chain"] == before["options"]["chain"]
    assert projected["options"]["walls"] == before["options"]["walls"]
    assert projected["options"]["metrics"]["skew_25d"]["put_call_skew"] is None
    assert projected["joint_analysis"]["options_direction"]["state"] == "DATA_INSUFFICIENT"
    assert projected["data_quality"]["greeks_coverage"]["effective_delta_source"] == "unavailable"


def test_current_contract_is_not_quarantined():
    payload = dashboard().model_dump(mode="json")
    result, changed = project_cached_skew(payload)
    assert not changed and result is payload


@pytest.mark.asyncio
async def test_published_read_withdraws_legacy_without_fetch_or_write(monkeypatch):
    from app.services.btc_derivatives import live_service

    payload = dashboard().model_dump(mode="json")
    for scope in [
        payload["options"]["metrics"]["skew_25d"],
        *[row["skew_25d"] for row in payload["options"]["maturity_ladder"]],
    ]:
        scope.pop("contract_version", None)
        scope.update(status="ok", delta_source="cross_expiry", put_call_skew=0.2)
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
    # Isolate the 25D contract from independently tested legacy projections.
    for name in ("oi", "funding", "history", "quote", "basis", "clock"):
        monkeypatch.setattr(live_service, f"project_cached_{name}", lambda value: (value, False))
    collector = SimpleNamespace(
        snapshot=AsyncMock(side_effect=AssertionError("GET fetched source"))
    )
    reader = live_service.BtcDerivativesLiveService(collector=collector)
    reader.enqueue_refresh = Mock()
    view = await reader.dashboard()
    assert view.cache_state == "stale" and view.options.metrics["skew_25d"]["put_call_skew"] is None
    assert view.options.walls == payload["options"]["walls"] and payload == before
    collector.snapshot.assert_not_awaited()
    reader.enqueue_refresh.assert_called_once()


def test_legacy_only_skew_chart_does_not_claim_usable_series():
    payload = dashboard().model_dump(mode="json")
    payload["options"]["charts"]["options_risk_premium_history"].update(
        status="ok", datasets=[{"label": "25D Skew", "data": [0.1]}], metadata={}
    )
    view, changed = project_cached_skew(payload)
    chart = view["options"]["charts"]["options_risk_premium_history"]
    assert changed and chart["status"] == "data_insufficient"
    assert chart["datasets"][0]["data"] == [None]
