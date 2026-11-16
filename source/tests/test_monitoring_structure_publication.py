"""Overview and structure page consume the same publication, not two verdicts."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.services.cache_registry import CACHE_SOURCE_VERSION, structure_bundle_cache_key
from app.services.monitoring_dashboard import MonitoringDashboardService
from app.services.page_snapshot_cache import monitoring_dashboard_cache_key
from app.services.structure.snapshot_service import read_published_structure_cache
from app.services.terminal_summary_engine import StructureSummaryAdapter

IID = "btc-usdt-perp"


def publication(version="wedge-new", *, timeframe="1d"):
    return {
        "snapshot": {
            "instrument_id": IID,
            "timeframe": timeframe,
            "snapshot_version": version,
            "generated_at": "2026-10-20T00:00:00Z",
            "overall": {
                "regime": "unknown",
                "overall_bias": "neutral",
                "overall_score": -0.06,
                "text_decision": {"permission": "observe_only", "message": "等待边界确认"},
            },
            "classic_patterns": {
                "version": "classic-pattern-region-v2",
                "primary": {
                    "pattern_type": "rising_wedge",
                    "display_name": "上升楔形",
                    "display_role": "primary",
                    "renderable": True,
                    "status": "forming",
                    "explanation": {
                        "status_text": "形态形成中",
                        "evidence": ["两线同时上升但下轨更陡", "尚未跌破下轨，作为候选观察"],
                    },
                },
                "candidates": [],
            },
        }
    }


class Repository:
    def __init__(self, rows):
        self.rows = rows
        self.requests = []

    async def get_page_snapshot_cache(self, key):
        self.requests.append(key)
        if key not in self.rows:
            return None
        now = datetime.now(UTC)
        return SimpleNamespace(
            payload_json=deepcopy(self.rows[key]),
            snapshot_at=now,
            data_ts=datetime(2026, 10, 20, tzinfo=UTC),
            source_updated_at=now,
            expires_at=now + timedelta(days=1),
            source_version=CACHE_SOURCE_VERSION,
            status="ready",
            cache_state="fresh",
            cost_ms=1,
        )


def key(timeframe="1d", limit=220):
    return structure_bundle_cache_key(IID, timeframe, True, limit)


@pytest.mark.asyncio
async def test_page_and_overview_select_same_primary_without_promoting_direction():
    repo = Repository({key(): publication()})
    page_cache = await read_published_structure_cache(repo, IID, "1d", candles_limit=220)
    payload = await MonitoringDashboardService(repo)._load_cached_structure_payload(IID, "1d")
    module = StructureSummaryAdapter().summarize(payload)
    primary = page_cache.payload_json["snapshot"]["classic_patterns"]["primary"]
    assert module.state == f"{primary['display_name']} · {primary['explanation']['status_text']}"
    assert "尚未跌破下轨" in module.reason
    assert module.impact == "neutral"
    assert module.score == 47
    assert module.confidence == 0.4
    assert payload["overall"]["text_decision"]["permission"] == "observe_only"
    assert module.evidence[0].raw_values["publication"]["snapshot_version"] == "wedge-new"


@pytest.mark.asyncio
@pytest.mark.parametrize("timeframe,default_limit", [("1d", 180), ("1w", 120)])
async def test_page_and_overview_share_default_window_fallback(timeframe, default_limit):
    repo = Repository({key(timeframe, default_limit): publication(timeframe=timeframe)})
    page = await read_published_structure_cache(repo, IID, timeframe, candles_limit=220)
    overview = await MonitoringDashboardService(repo)._load_cached_structure_payload(IID, timeframe)
    assert (
        overview["publication"]["snapshot_version"]
        == page.payload_json["snapshot"]["snapshot_version"]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [("instrument_id", "eth-usdt-perp"), ("timeframe", "4h")])
async def test_wrong_scope_cannot_reenter_through_legacy_fallback(field, value):
    row = publication()
    row["snapshot"][field] = value
    repo = Repository({key(): row})
    assert await read_published_structure_cache(repo, IID, "1d", candles_limit=220) is None
    assert await MonitoringDashboardService(repo)._load_cached_structure_payload(IID, "1d") == {}


@pytest.mark.asyncio
async def test_empty_requested_snapshot_does_not_mask_default_publication():
    repo = Repository({key(): {"snapshot": {}}, key(limit=180): publication()})
    result = await read_published_structure_cache(repo, IID, "1d", candles_limit=220)
    assert result.payload_json["snapshot"]["snapshot_version"] == "wedge-new"


@pytest.mark.asyncio
async def test_zero_fused_score_is_real_and_is_not_replaced_by_legacy_score():
    row = publication()
    row["snapshot"]["overall"].update(overall_score=0, score=-0.8)
    payload = await MonitoringDashboardService(
        Repository({key(): row})
    )._load_cached_structure_payload(IID, "1d")
    assert StructureSummaryAdapter().summarize(payload).score == 50


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["hidden", "secondary", "unsupported"])
async def test_unselected_or_unsupported_pattern_cannot_become_overview_primary(change):
    row = publication()
    patterns = row["snapshot"]["classic_patterns"]
    if change == "hidden":
        patterns["primary"]["renderable"] = False
    elif change == "secondary":
        patterns["primary"]["display_role"] = "secondary"
    else:
        patterns["version"] = "unknown-contract"
    payload = await MonitoringDashboardService(
        Repository({key(): row})
    )._load_cached_structure_payload(IID, "1d")
    module = StructureSummaryAdapter().summarize(payload)
    assert module.state == "结构方向待确认"
    assert module.impact == "neutral"


def monitoring_payload():
    return {
        "macro_overview": {
            "regime_key": "risk_on",
            "regime_label_cn": "中性偏暖",
            "regime_summary": "宏观背景",
            "policy_score": 50,
            "inflation_score": 50,
            "growth_score": 50,
            "liquidity_score": 50,
            "total_score": 50,
        },
        "structure": {"regime": "unknown", "reason": "旧双顶", "bias": "neutral", "score": -0.06},
    }


@pytest.mark.asyncio
async def test_new_publication_replaces_embedded_summary_without_changing_monitoring_clock():
    repo = Repository(
        {monitoring_dashboard_cache_key(IID, "1d"): monitoring_payload(), key(): publication()}
    )
    service = MonitoringDashboardService(repo)
    first = await service.get_bundle(IID, "1d", allow_refresh=False)
    module = first.terminal_summary["module_scores"]["structure"]
    assert module["state"] == "上升楔形 · 形态形成中"
    assert "旧双顶" not in module["reason"]
    revised = publication("box-new")
    pattern = revised["snapshot"]["classic_patterns"]["primary"]
    pattern.update(display_name="矩形区间", pattern_type="rectangle")
    pattern["explanation"]["evidence"] = ["当前价格仍在箱体内"]
    repo.rows[key()] = revised
    second = await service.get_bundle(IID, "1d", allow_refresh=False)
    assert first.data_ts == second.data_ts
    updated = second.terminal_summary["module_scores"]["structure"]
    assert updated["state"] == "矩形区间 · 形态形成中"
    assert updated["evidence"][0]["raw_values"]["publication"]["snapshot_version"] == "box-new"


@pytest.mark.asyncio
async def test_missing_publication_retains_existing_summary_instead_of_zeroing():
    old = monitoring_payload()
    old["structure"].update(regime="trend", bias="bearish", score=35)
    repo = Repository({monitoring_dashboard_cache_key(IID, "1d"): old})
    response = await MonitoringDashboardService(repo).get_bundle(IID, "1d", allow_refresh=False)
    module = response.terminal_summary["module_scores"]["structure"]
    assert module["state"] == "趋势结构"
    assert module["score"] == 35
    assert module["reason"] == "旧双顶"
