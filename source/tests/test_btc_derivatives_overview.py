"""The overview distinguishes direction, risk and availability, including LKG."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.btc_derivatives.live_service import BtcDerivativesLiveService
from app.services.btc_derivatives.market_state_engine import build_market_state
from app.services.btc_derivatives.overview import build_derivatives_overview


def analysis(**overrides):
    values = {
        "price_oi_state": "flat",
        "funding_state": "neutral",
        "iv_state": "iv_neutral",
        "skew_state": "skew_neutral",
        "wall_movement": {"call_wall": "stable", "put_wall": "stable"},
        "max_pain_movement": "stable",
        "data_quality_status": "live",
        "hedge_cost_state": "cheap",
    }
    values.update(overrides)
    return build_market_state(**values)


@pytest.mark.parametrize(
    "price,skew,expected",
    [
        ("price_up_oi_up", "call_skew_high", "bullish"),
        ("price_down_oi_up", "put_skew_high", "bearish"),
        ("price_up_oi_up", "put_skew_high", "mixed"),
        ("price_down_oi_up", "call_skew_high", "mixed"),
        ("flat", "skew_neutral", "neutral"),
        ("price_up_oi_down", "skew_neutral", "neutral"),
        ("price_down_oi_down", "skew_neutral", "neutral"),
    ],
)
def test_direction_uses_existing_structural_codes(price, skew, expected):
    result = analysis(price_oi_state=price, skew_state=skew)["overview"]
    assert result["direction"] == expected
    assert result["coverage"] == "complete"
    assert len(result["axes"]) == 4
    assert "score" not in result and "probability" not in result


@pytest.mark.parametrize("funding", ["positive_hot", "negative_hot"])
@pytest.mark.parametrize("cost", ["cheap", "expensive"])
def test_cost_iv_funding_and_unconfirmed_walls_never_vote_direction(funding, cost):
    result = analysis(
        funding_state=funding,
        hedge_cost_state=cost,
        iv_state="iv_high",
        wall_movement={"call_wall": "rising", "put_wall": "falling"},
    )["overview"]
    assert result["direction"] == "neutral"
    assert result["cautions"]


def test_partial_direction_names_missing_family_and_missing_is_not_neutral():
    result = analysis(price_oi_state="data_insufficient", skew_state="put_skew_high")
    overview = result["overview"]
    assert overview["direction"] == "bearish" and overview["coverage"] == "partial"
    assert "证据不全" in overview["label"]
    assert overview["missing"] == ["期货价仓变化待确认"]
    assert not overview["axes"][0]["available"]
    result = analysis(price_oi_state="data_insufficient", skew_state="data_insufficient")
    assert result["overview"]["direction"] == "unknown"
    assert result["overview"]["coverage"] == "unavailable"


@pytest.mark.parametrize(
    "state,expected",
    [
        ("TERM_DIVERGENCE", "mixed"),
        ("UPSIDE_DEMAND", "bullish"),
        ("DOWNSIDE_PROTECTION", "bearish"),
        ("BALANCED", "neutral"),
        ("DATA_INSUFFICIENT", "unknown"),
    ],
)
def test_expiry_consensus_overrides_selected_expiry_skew(state, expected):
    result = analysis(
        skew_state="put_skew_high",
        options_direction={"state": state},
    )["overview"]
    assert result["direction"] == expected


def test_confirmed_price_axis_can_conflict_but_single_wall_cannot():
    axis = {"status": "ok", "bias": "bearish", "confirmation": "unconfirmed"}
    result = analysis(
        price_oi_state="price_up_oi_up",
        skew_state="call_skew_high",
        options_wall_signal=axis,
    )
    assert result["overview"]["direction"] == "bullish"
    axis["confirmation"] = "confirmed"
    result = analysis(
        price_oi_state="price_up_oi_up",
        skew_state="call_skew_high",
        options_wall_signal=axis,
    )
    assert result["overview"]["direction"] == "mixed"


def test_unavailable_suppresses_old_direction_and_does_not_mutate_evidence():
    source = analysis(price_oi_state="price_up_oi_up", skew_state="call_skew_high")
    original = deepcopy(source)
    result = build_derivatives_overview(source, snapshot_state="data_insufficient")
    assert result["direction"] == "unknown" and result["coverage"] == "unavailable"
    assert all(not axis["available"] for axis in result["axes"])
    assert result["cautions"] == []
    assert source == original
    assert build_derivatives_overview({}, snapshot_state="stale")["direction"] == "unknown"


@pytest.mark.parametrize("poisoned", [False, True])
async def test_published_legacy_read_adds_overview_without_rewriting_or_building(
    monkeypatch, poisoned
):
    from contextlib import asynccontextmanager

    from app.services.btc_derivatives import live_service

    evidence = analysis(price_oi_state="price_down_oi_up", skew_state="put_skew_high")
    evidence.pop("overview")
    payload = {
        "generated_at": "2026-10-24T00:00:00Z",
        "snapshot_state": "stale",
        "joint_analysis": evidence,
        # Isolate absent overview from independent IV/cost recovery.
        "data_quality": {"option_iv": {"version": "option-iv-unit.v1", "status": "verified"}},
        "options": {
            "metrics": {
                "constant_maturity_protection_cost": {
                    "contract_version": "bounded-option-protection.v1"
                }
            }
        },
    }
    if poisoned:
        payload["joint_analysis"]["evidence_groups"] = ["invalid_legacy_shape"]
    original = deepcopy(payload)

    @asynccontextmanager
    async def session():
        yield object()

    repo = SimpleNamespace(
        get_page_snapshot_cache=AsyncMock(return_value=SimpleNamespace(payload_json=payload))
    )
    monkeypatch.setattr(live_service.db_manager, "session", session)
    monkeypatch.setattr(live_service, "MarketRepository", lambda _: repo)
    monkeypatch.setattr(live_service, "cache_status", lambda _: "stale")
    # This tests overview projection, independently of payout-evidence migration.
    monkeypatch.setattr(live_service, "project_cached_max_pain", lambda value: (value, False))
    monkeypatch.setattr(
        live_service, "project_cached_option_aggregates", lambda value: (value, False)
    )
    builder = SimpleNamespace(build_dashboard=AsyncMock())
    service = BtcDerivativesLiveService(collector=SimpleNamespace(), dashboard_builder=builder)
    dashboard, state = await service._read_published_dashboard("fixture")
    if poisoned:
        assert dashboard is None and state == "missing"
        assert payload == original
        builder.build_dashboard.assert_not_called()
        return
    assert state == "stale"
    assert dashboard.joint_analysis["overview"]["direction"] == "bearish"
    original_blocks = {item["id"]: item for item in evidence["inference_blocks"]}
    current_blocks = {item["id"]: item for item in dashboard.joint_analysis["inference_blocks"]}
    for name in original_blocks.keys() - {"hedge_cost"}:
        assert current_blocks[name] == original_blocks[name]
    # Uncalibrated legacy protection-cost ratings are withdrawn on the read copy.
    assert current_blocks["hedge_cost"]["tone"] == "data_insufficient"
    assert payload == original
    builder.build_dashboard.assert_not_called()
