"""Availability and copy follow actual protection cost, never unrelated IV."""

from contextlib import asynccontextmanager
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from test_btc_derivatives_overview import analysis
from test_btc_option_iv import cost_dashboard

from app.services.btc_derivatives.cached_cost_state import project_cached_cost_state
from app.services.btc_derivatives.cached_oi_projection import project_cached_oi
from app.services.btc_derivatives.cached_option_quantity import project_cached_option_quantity
from app.services.btc_derivatives.cached_skew_projection import project_cached_skew
from app.services.btc_derivatives.market_state_engine import withdraw_protection_evidence
from app.services.btc_derivatives.overview import build_derivatives_overview
from app.services.btc_derivatives.protection_state import COST_LABELS, cost_state


@pytest.mark.parametrize("state", ["cheap", "neutral", "expensive", "data_insufficient"])
@pytest.mark.parametrize("iv", ["iv_low", "iv_neutral", "iv_high", "data_insufficient"])
def test_cost_axis_is_independent_of_iv_and_never_casts_a_direction_vote(state, iv):
    result = analysis(hedge_cost_state=state, iv_state=iv)
    expected = "data_insufficient" if state == "data_insufficient" else "unrated"
    axis = next(item for item in result["overview"]["axes"] if item["id"] == "hedge_cost")
    assert axis["available"] == (expected != "data_insufficient")
    assert axis["conclusion"] == (COST_LABELS[expected] if axis["available"] else "保护成本待更新")
    assert result["overview"]["direction"] == "neutral"
    assert result["score"] == analysis(hedge_cost_state="data_insufficient", iv_state=iv)["score"]
    assert result["evidence_groups"]["hedge_cost"]["cost_state"] == expected
    if expected == "unrated":
        assert result["evidence_groups"]["hedge_cost"]["basis"] == [COST_LABELS[expected]]


@pytest.mark.parametrize("iv", ["iv_low", "iv_neutral", "iv_high"])
def test_legacy_iv_only_signal_does_not_validate_a_missing_cost(iv):
    reading = {"evidence_groups": {"hedge_cost": {"signals": [iv], "tone": "neutral"}}}
    assert cost_state(reading) == "data_insufficient"
    axis = build_derivatives_overview(reading, snapshot_state="live")["axes"][-1]
    assert not axis["available"]


@pytest.mark.parametrize("value", [None, True, "NaN", "Infinity", -1, "bad"])
def test_canonical_missing_or_invalid_cost_cannot_be_overridden_by_old_group(value):
    reading = analysis(hedge_cost_state="cheap")
    reading["protection_cost_regime"] = {"state": "neutral", "current_put_cost_pct": value}
    assert cost_state(reading) == "data_insufficient"


def test_native_zero_cost_remains_usable_and_snapshot_unavailable_still_suppresses_it():
    reading = {
        "protection_cost_regime": {"state": "cheap", "current_put_cost_pct": 0},
        "evidence_groups": {"hedge_cost": {"signals": ["iv_high"], "tone": "data_insufficient"}},
    }
    assert cost_state(reading) == "unrated"
    assert build_derivatives_overview(reading, snapshot_state="live")["axes"][-1]["available"]
    assert not build_derivatives_overview(reading, snapshot_state="data_insufficient")["axes"][-1][
        "available"
    ]


def test_legacy_iv_claim_without_a_cost_is_withdrawn_from_cards_and_evidence():
    reading = analysis(hedge_cost_state="expensive")
    group = reading["evidence_groups"]["hedge_cost"]
    group.pop("cost_state")
    group["signals"] = ["iv_high"]
    payload = {"joint_analysis": reading, "snapshot_state": "live"}
    before = deepcopy(payload)
    view, changed = project_cached_cost_state(payload)
    assert changed and payload == before
    target = view["joint_analysis"]["evidence_groups"]["hedge_cost"]
    assert target["tone"] == "data_insufficient" and target["conclusion"] == "保护成本待确认"
    assert not target["basis"] and not target["implication"]
    assert project_cached_cost_state(view) == (view, False)


def test_explicit_withdrawal_has_priority_over_a_retained_positive_cost():
    reading = analysis(hedge_cost_state="neutral")
    reading["protection_cost_regime"] = {"state": "neutral", "current_put_cost_pct": 0.02}
    withdrawn = withdraw_protection_evidence(reading)
    assert cost_state(withdrawn) == "data_insufficient"
    assert not build_derivatives_overview(withdrawn, snapshot_state="live")["axes"][-1]["available"]
    assert withdrawn["protection_cost_regime"]["current_put_cost_pct"] == 0.02


def legacy():
    payload = cost_dashboard(1600).model_dump(mode="json")
    group = payload["joint_analysis"]["evidence_groups"]["hedge_cost"]
    group.pop("cost_state", None)
    group.update(
        signals=["iv_low"], conclusion="保护成本待确认", basis=[], tone="data_insufficient"
    )
    for block in payload["joint_analysis"]["inference_blocks"]:
        if block["id"] == "hedge_cost":
            block.update(conclusion="保护成本待确认", tone="data_insufficient")
    return payload


def test_old_display_recovery_is_read_only_and_does_not_advance_snapshot_clock():
    payload = legacy()
    before = deepcopy(payload)
    view, changed = project_cached_cost_state(payload)
    assert changed and payload == before
    assert view["joint_analysis"]["evidence_groups"]["hedge_cost"]["cost_state"] == "unrated"
    assert view["futures"] == before["futures"]
    assert view["options"]["metrics"]["protection_cost_regime"]["state"] == "unrated"
    assert (
        view["data_timestamp"] == before["data_timestamp"]
        and view["generated_at"] == before["generated_at"]
    )
    assert view["snapshot_state"] == before["snapshot_state"]
    assert project_cached_cost_state(view) == (view, False)


@pytest.mark.parametrize("family", ["oi", "skew", "option_quantity"])
def test_other_input_quarantine_preserves_independent_neutral_cost(family):
    payload = cost_dashboard(1600).model_dump(mode="json")
    if family == "oi":
        payload["futures"]["metrics"].pop("oi_contract_version", None)
        payload["futures"]["rows"] = []
        view, changed = project_cached_oi(payload)
    elif family == "skew":
        payload["options"]["metrics"]["skew_25d"].pop("contract_version", None)
        view, changed = project_cached_skew(payload)
    else:
        payload["data_quality"]["primary_option_provider"] = "okx"
        payload["data_quality"]["option_quantity"] = {}
        view, changed = project_cached_option_quantity(payload)
    assert changed and cost_state(view["joint_analysis"]) == "unrated"
    assert view["joint_analysis"]["overview"]["axes"][-1]["available"]


@pytest.mark.asyncio
async def test_published_display_repair_never_fetches_writes_or_enqueues_refresh(monkeypatch):
    from app.services.btc_derivatives import live_service

    payload = legacy()
    before = deepcopy(payload)

    @asynccontextmanager
    async def session():
        yield object()

    repo = SimpleNamespace(
        get_page_snapshot_cache=AsyncMock(return_value=SimpleNamespace(payload_json=payload))
    )
    monkeypatch.setattr(live_service.db_manager, "session", session)
    monkeypatch.setattr(live_service, "MarketRepository", lambda _: repo)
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
        "option_quantity",
    ):
        monkeypatch.setattr(live_service, f"project_cached_{name}", lambda value: (value, False))
    collector = SimpleNamespace(snapshot=AsyncMock(side_effect=AssertionError("GET fetched")))
    service = live_service.BtcDerivativesLiveService(collector=collector)
    service.enqueue_refresh = Mock()
    result = await service.dashboard()
    assert payload == before and result.cache_state == "fresh"
    assert result.joint_analysis["overview"]["axes"][-1]["available"]
    assert result.joint_analysis["overview"]["axes"][-1]["conclusion"] == COST_LABELS["unrated"]
    service.enqueue_refresh.assert_not_called()
    collector.snapshot.assert_not_awaited()
