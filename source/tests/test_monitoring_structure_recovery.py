"""A fresh overview must recover missing dependencies without a reference-page visit."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from closed_reference_fixture import closed_reference_payload
from test_monitoring_structure_publication import (
    IID,
    Repository,
    key,
    monitoring_payload,
    publication,
)

from app.schemas.market import CandleRead
from app.services.cache_registry import analysis_cache_key
from app.services.monitoring_dashboard import MonitoringDashboardService
from app.services.page_snapshot_cache import monitoring_dashboard_cache_key
from app.services.precompute import PrecomputeService, precompute_service
from app.services.structure.snapshot_service import StructureSnapshotService
from app.services.terminal_summary_engine import StructureSummaryAdapter, TerminalSummaryEngine


@pytest.mark.asyncio
async def test_fresh_overview_queues_deduped_structure_then_reads_publication(monkeypatch):
    queue = PrecomputeService()
    monkeypatch.setattr(precompute_service, "enqueue_hint", queue.enqueue_hint)
    payload = monitoring_payload()
    payload.pop("structure")
    repo = Repository({monitoring_dashboard_cache_key(IID, "1d"): payload})
    service = MonitoringDashboardService(repo)
    monkeypatch.setattr(service, "_technical_observations_need_backfill", lambda *_: False)
    first = await service.get_bundle(IID, "1d", allow_refresh=True)
    assert first.refresh_enqueued
    assert first.refresh_task_key == key()
    missing = first.terminal_summary["module_scores"]["structure"]
    assert missing["score"] is None
    assert missing["impact"] == "unknown"
    again = await service.get_bundle(IID, "1d", allow_refresh=True)
    assert again.refresh_task_key == first.refresh_task_key
    assert (await queue.status()).queue_depth == 1
    task = await queue.task_status(key())
    assert task.status == "queued"
    assert task.task_type == "structure"
    repo.rows[key()] = publication()
    final = await service.get_bundle(IID, "1d", allow_refresh=True)
    assert not final.refresh_enqueued
    assert final.terminal_summary["module_scores"]["structure"]["state"] == "上升楔形 · 形态形成中"
    assert final.data_ts == first.data_ts


@pytest.mark.asyncio
async def test_stale_structure_is_displayed_while_a_targeted_job_is_tracked(monkeypatch):
    class StaleRepository(Repository):
        async def get_page_snapshot_cache(self, cache_key):
            row = await super().get_page_snapshot_cache(cache_key)
            if row is not None and cache_key.startswith("structure_bundle:"):
                row.expires_at = datetime.now(UTC) - timedelta(days=1)
                row.cache_state = "stale"
            return row

    queue = PrecomputeService()
    monkeypatch.setattr(precompute_service, "enqueue_hint", queue.enqueue_hint)
    repo = StaleRepository(
        {monitoring_dashboard_cache_key(IID, "1d"): monitoring_payload(), key(): publication()}
    )
    service = MonitoringDashboardService(repo)
    monkeypatch.setattr(service, "_technical_observations_need_backfill", lambda *_: False)
    result = await service.get_bundle(IID, "1d", allow_refresh=True)
    assert result.refresh_task_key == key()
    assert result.terminal_summary["module_scores"]["structure"]["state"] == "上升楔形 · 形态形成中"


@pytest.mark.asyncio
async def test_read_only_does_not_enqueue_and_proxy_is_not_a_market_vote(monkeypatch):
    async def forbidden(*args, **kwargs):
        pytest.fail("read-only consumer must not enqueue")

    monkeypatch.setattr(precompute_service, "enqueue_hint", forbidden)
    await MonitoringDashboardService(Repository({})).get_bundle(IID, "1d", allow_refresh=False)
    proxy = StructureSummaryAdapter().summarize({"is_proxy": True, "bias": "bearish"})
    assert proxy.impact == "unknown"
    assert proxy.to_dict()["score"] is None
    real = SimpleNamespace(score=80, impact="bullish", confidence=1)
    assert (
        TerminalSummaryEngine()._weighted_score({"structure": proxy, "technical_trend": real}) == 80
    )


@pytest.mark.asyncio
async def test_current_closed_default_window_is_read_without_recalculation():
    now = datetime.now(UTC)
    end = now.replace(hour=0, minute=0, second=0, microsecond=0)
    rows = [
        CandleRead(
            candle_id=i,
            instrument_id=IID,
            timeframe="1d",
            ts_open=end - timedelta(days=240 - i),
            open=Decimal(1000 + i),
            close=Decimal(1000 + i),
            high=Decimal(1002 + i),
            low=Decimal(998 + i),
            volume=Decimal(10),
            source="synthetic:monitoring-recovery",
        )
        for i in range(240)
    ]
    payload = closed_reference_payload(rows, IID, "1d", as_of=now)
    modern_key = analysis_cache_key(IID, "1d", 500)
    repo = Repository({modern_key: payload})
    service = MonitoringDashboardService(repo)
    result = await service._load_cached_analysis_timeframes(IID)
    assert result["1d"]["score"] > 50
    assert result["1d"]["bias"] in {"bullish", "mild_bullish"}
    # A malformed modern publication cannot hide a valid legacy LKG.
    broken = deepcopy(payload)
    broken["candles"][-1]["close"] = "1"
    repo.rows[modern_key] = broken
    repo.rows[analysis_cache_key(IID, "1d", 240)] = {
        "module_scores": {"technical_trend": {"impact": "bearish", "score": 35}}
    }
    assert (await service._load_cached_analysis_timeframes(IID))["1d"]["score"] == 35
    repo.rows.pop(analysis_cache_key(IID, "1d", 240))
    assert "1d" not in await service._load_cached_analysis_timeframes(IID)


@pytest.mark.asyncio
async def test_publication_clock_does_not_expire_daily_or_weekly_output():
    writes = []

    class Writer:
        async def upsert_page_snapshot_cache(self, **kwargs):
            writes.append(kwargs)

    old = datetime.now(UTC) - timedelta(days=7)
    bundle = SimpleNamespace(
        snapshot=SimpleNamespace(generated_at=old),
        candles=[SimpleNamespace(ts_open=old)],
        model_dump=lambda **kwargs: {"snapshot": {"generated_at": old.isoformat()}},
    )
    before = datetime.now(UTC)
    await StructureSnapshotService(Writer())._persist_bundle(
        IID, "1w", bundle, include_geometry=True, candles_limit=220
    )
    assert writes
    for row in writes:
        assert row["snapshot_at"] >= before
        assert row["expires_at"] > datetime.now(UTC)
        assert row["data_ts"] == old
        assert row["source_updated_at"] == old
        assert row["payload_json"]["snapshot"]["generated_at"] == old.isoformat()


def test_expired_primary_is_not_represented_as_a_current_confirmed_break():
    snapshot = publication()["snapshot"]
    snapshot["overall"]["text_decision"].update(
        resolved_state="pattern_expired", message="旧边界已过期", next_trigger="等待新的边界"
    )
    display = MonitoringDashboardService._published_structure_display(snapshot)
    assert display["state"] == "形态边界已失效"
    assert display["reason"] == "旧边界已过期"
