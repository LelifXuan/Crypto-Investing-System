"""Completed WAIT, missing input and stale publications are different states."""

from copy import deepcopy

import pytest
from test_cross_page_consistency import NOW, _check
from test_monitoring_structure_publication import IID, Repository, monitoring_payload

from app.services.cross_page_consistency import (
    apply_check_to_monitoring_summary,
    compare_published_conclusions,
)
from app.services.monitoring_dashboard import MonitoringDashboardService
from app.services.page_snapshot_cache import monitoring_dashboard_cache_key


def compare(summary, strategy):
    return compare_published_conclusions(
        summary,
        strategy,
        instrument_id=IID,
        timeframe="1d",
        monitoring_snapshot_at=NOW,
        strategy_snapshot_at=NOW,
        monitoring_cache_state="fresh",
        strategy_cache_state="fresh",
    )


@pytest.mark.parametrize("lower", ["LONG", "SHORT", "WAIT"])
def test_completed_wait_is_a_canonical_judgement_not_background_loading(lower):
    summary, strategy, _ = _check(daily="WAIT", four_hour=lower)
    strategy["trade_decision"] = {
        "side": "NONE",
        "permission": "observe",
        "primary_reason": {"message": "日线处于区间，尚未形成交易方向。"},
    }
    check = compare(summary, strategy)
    assert check["status"] == "unconfirmed"
    visible = apply_check_to_monitoring_summary(summary, check, strategy)
    assert visible["headline"] == "BTC 日线暂无明确交易方向。"
    assert visible["pending_strategy"] is False
    assert visible["trade_decision"] is None
    assert visible["bias"] == "中性"
    assert visible["confidence"] == 64
    assert (
        visible["strategy_implication"] == strategy["trade_decision"]["primary_reason"]["message"]
    )
    assert visible["decision_brief"]["source_alignment"]["consistency"] == "canonical"
    assert visible["technical_bias"] == "偏多"


@pytest.mark.parametrize(
    "freshness", ["stale", "usable_stale", "expired", "missing", "unknown", ""]
)
def test_wait_with_unusable_input_stays_pending_without_a_neutral_score(freshness):
    summary, strategy, _ = _check(daily="WAIT")
    strategy["timeframe_stack"][0]["freshness"] = freshness
    check = compare(summary, strategy)
    assert check["status"] in {"stale_sources", "unavailable"}
    visible = apply_check_to_monitoring_summary(summary, check, strategy)
    assert visible["pending_strategy"] is True
    assert visible["confidence"] is None
    assert visible["bias"] == "unknown"
    assert visible["trade_decision"] is None
    assert visible["strategy_implication"] is None


@pytest.mark.parametrize("scope", ["publication", "node"])
def test_another_instrument_cannot_become_the_canonical_direction(scope):
    summary, strategy, _ = _check()
    if scope == "publication":
        strategy["instrument_id"] = "eth-usdt-perp"
    else:
        strategy["timeframe_stack"][0]["instrument_id"] = "eth-usdt-perp"
    check = compare(summary, strategy)
    assert check["status"] == "unavailable"
    visible = apply_check_to_monitoring_summary(summary, check, strategy)
    assert visible["pending_strategy"] is True
    assert visible["trade_decision"] is None


@pytest.mark.parametrize("freshness", ["missing", "stale", "usable_stale", ""])
def test_old_four_hour_opposition_is_not_a_current_horizon_conflict(freshness):
    summary, strategy, _ = _check(daily="LONG", four_hour="SHORT")
    strategy["timeframe_stack"][1]["freshness"] = freshness
    check = compare(summary, strategy)
    assert check["status"] == "aligned"
    assert apply_check_to_monitoring_summary(summary, check, strategy)["main_conflict"] is None


@pytest.mark.parametrize("status", [None, "unknown", "error", "queued"])
def test_unrecognized_check_status_never_grants_canonical_permission(status):
    summary, strategy, check = _check()
    check["status"] = status
    result = apply_check_to_monitoring_summary(summary, check, strategy)
    assert result["trade_decision"] is None
    assert result["pending_strategy"] is True


@pytest.mark.parametrize("value", [None, "nan", "inf", "-inf", "bad"])
def test_missing_or_nonfinite_canonical_confidence_is_not_filled_with_fifty(value):
    summary, strategy, check = _check()
    check["strategy_confidence"] = value
    assert apply_check_to_monitoring_summary(summary, check, strategy)["confidence"] is None


@pytest.mark.asyncio
async def test_validation_cache_tracks_check_state_and_explanation_for_same_snapshot():
    service = MonitoringDashboardService(Repository({}))
    base = {
        "instrument_id": IID,
        "timeframe": "1d",
        "macro_overview": None,
        "technical_observations": [],
        "source_status": {},
        "data_ts": NOW,
        "terminal_summary": {"bias": "unknown", "cross_page_check": {"status": "unavailable"}},
    }
    first = await service._validate_monitoring_dashboard(IID, "1d", base, "fresh")
    revised = deepcopy(base)
    revised["terminal_summary"]["cross_page_check"].update(status="stale_sources", message="旧输入")
    second = await service._validate_monitoring_dashboard(IID, "1d", revised, "fresh")
    assert first.terminal_summary["cross_page_check"]["status"] == "unavailable"
    assert second.terminal_summary["cross_page_check"]["status"] == "stale_sources"
    assert second.terminal_summary["cross_page_check"]["message"] == "旧输入"


@pytest.mark.asyncio
async def test_monitoring_rereads_a_completed_wait_publication_without_changing_its_cache_clock(
    monkeypatch,
):
    repo = Repository({monitoring_dashboard_cache_key(IID, "1d"): monitoring_payload()})
    service = MonitoringDashboardService(repo)
    first = await service.get_bundle(IID, "1d", allow_refresh=False)
    assert first.terminal_summary["pending_strategy"]
    _, strategy, _ = _check(daily="WAIT")
    now_row = await repo.get_page_snapshot_cache(monitoring_dashboard_cache_key(IID, "1d"))
    now_row.payload_json = strategy

    async def published(*args):
        return now_row

    monkeypatch.setattr(service, "_load_cached_unified_row", published)
    final = await service.get_bundle(IID, "1d", allow_refresh=False)
    assert first.data_ts == final.data_ts
    assert not final.terminal_summary["pending_strategy"]
    assert "暂无明确交易方向" in final.terminal_summary["headline"]
