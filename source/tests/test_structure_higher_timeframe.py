from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.schemas.market import CandleRead
from app.schemas.structure import (
    StructureSystemJudgementRead,
    StructureTabBundleRead,
    StructureTabSnapshotRead,
    StructureTargetProgressRead,
)
from app.services.structure.higher_timeframe import NEXT_TIMEFRAME, read_higher_timeframe
from app.services.structure.pivots import adaptive_pivot_parameters


def test_month_chart_and_storage_alias_use_monthly_pivot_threshold():
    assert adaptive_pivot_parameters("1M", 52) == adaptive_pivot_parameters("30d", 52) == (2, 0.7)


def publication(timeframe, *, active=False, count=40, completed=False):
    pattern = {"id": "p", "renderable": True, "status": "breakdown_confirmed"} if active else None
    swing = StructureSystemJudgementRead.model_construct(system="swing", top_reasons=["LH=2"])
    snapshot = StructureTabSnapshotRead.model_construct(
        instrument_id="xaut-usdt",
        timeframe=timeframe,
        classic_patterns={"primary": pattern},
        systems=[swing],
    )
    bars = []
    for i in range(count):
        opened = datetime(2022 + i // 12, i % 12 + 1, 1, tzinfo=UTC)
        bars.append(
            CandleRead(
                candle_id=i,
                instrument_id=snapshot.instrument_id,
                timeframe=timeframe,
                ts_open=opened,
                open=100,
                high=101,
                low=99,
                close=100,
                volume=10,
                source="OKX",
            )
        )
    return StructureTabBundleRead(
        snapshot=snapshot,
        candles=bars,
        freshness_state="fresh",
        target_progress=(
            StructureTargetProgressRead(pattern_id="p", second_target_closed_at=opened)
            if completed
            else None
        ),
    )


@pytest.mark.parametrize("timeframe,parent_timeframe", NEXT_TIMEFRAME.items())
async def test_published_parent_keeps_its_own_scope_and_geometry(timeframe, parent_timeframe):
    child = publication(timeframe, active=True, completed=True)
    parent = publication(parent_timeframe, active=True)
    service = SimpleNamespace(get_bundle=AsyncMock(return_value=parent))
    scheduler = SimpleNamespace(enqueue_hint=AsyncMock())
    result = await read_higher_timeframe(child, service, scheduler)
    service.get_bundle.assert_awaited_once_with(
        "xaut-usdt", parent_timeframe, include_geometry=True
    )
    assert result.status == "active"
    assert result.snapshot is parent.snapshot and result.candles == parent.candles
    assert result.swing_summary == "LH=2"
    scheduler.enqueue_hint.assert_not_awaited()


@pytest.mark.parametrize(
    "count,completed,status",
    [(52, False, "no_pattern"), (52, True, "no_pattern"), (1, False, "insufficient_history")],
)
async def test_monthly_no_eligible_parent_or_too_little_history(count, completed, status):
    parent = publication("30d", active=completed, count=count, completed=completed)
    result = await read_higher_timeframe(
        publication("1w"),
        SimpleNamespace(get_bundle=AsyncMock(return_value=parent)),
        None,
    )
    assert result.status == status and result.closed_bars == count
    assert result.snapshot is None and not result.candles and result.pattern is None
    if count == 52:
        assert result.last_closed_at == datetime(2026, 5, 1, tzinfo=UTC)


async def test_pending_month_tracked_without_waiting_for_provider():
    scheduler = SimpleNamespace(
        enqueue_hint=AsyncMock(
            return_value=SimpleNamespace(
                status="accepted",
                queued_keys=["monthly-task"],
            )
        )
    )
    result = await read_higher_timeframe(
        publication("1w"),
        SimpleNamespace(
            get_bundle=AsyncMock(
                return_value=StructureTabBundleRead(cache_state="missing"),
            )
        ),
        scheduler,
    )
    assert result.status == "pending" and result.refresh_task_key == "monthly-task"
    assert scheduler.enqueue_hint.await_args.args[0].timeframe == "30d"
    assert await read_higher_timeframe(publication("30d"), None, None) is None


async def test_active_four_hour_pattern_and_daily_background_coexist():
    child = publication("4h", active=True)
    parent = publication("1d", active=True)
    child.snapshot.classic_patterns["reversals"] = [{"pattern_type": "double_bottom"}]
    daily = {"pattern_type": "double_top", "status": "forming"}
    history = {"pattern_type": "double_bottom", "status": "completed"}
    parent.snapshot.classic_patterns.update(reversals=[daily], recent_reversals=[history])
    result = await read_higher_timeframe(
        child, SimpleNamespace(get_bundle=AsyncMock(return_value=parent)), None
    )
    assert result.timeframe == "1d" and result.status == "active"
    assert result.snapshot is None and result.candles == []
    assert result.instrument_id == parent.snapshot.instrument_id and result.last_closed_at
    assert result.reversal_patterns == [daily] and result.recent_reversals == [history]
    assert child.snapshot.classic_patterns["reversals"][0]["pattern_type"] == "double_bottom"
    assert not result.is_stale


async def test_parent_reversal_is_visible_on_cold_child_and_during_parent_refresh():
    parent = publication("1d")
    daily = {"pattern_type": "double_top", "stage": "awaiting_neckline"}
    parent.snapshot.classic_patterns["reversals"] = [daily]
    parent.is_stale = True
    scheduler = SimpleNamespace(
        enqueue_hint=AsyncMock(
            return_value=SimpleNamespace(status="accepted", queued_keys=["day-job"])
        )
    )
    result = await read_higher_timeframe(
        StructureTabBundleRead(),
        SimpleNamespace(get_bundle=AsyncMock(return_value=parent)),
        scheduler,
        instrument_id="xaut-usdt",
        timeframe="4h",
    )
    assert result.is_stale and result.refresh_task_key == "day-job"
    assert result.status == "active" and result.reversal_patterns == [daily]
    assert result.snapshot == parent.snapshot


async def test_parent_source_failure_keeps_selected_pattern():
    child = publication("4h", active=True)
    result = await read_higher_timeframe(
        child, SimpleNamespace(get_bundle=AsyncMock(side_effect=OSError("unavailable"))), None
    )
    assert result.status == "unavailable" and not result.reversal_patterns
    assert child.snapshot.classic_patterns["primary"]["id"] == "p"


async def test_parent_band_survives_without_parent_geometry():
    parent = publication("4h")
    band = {"neckline_band": {"low": "90", "high": "96"}, "refinement": {"timeframe": "1h"}}
    parent.snapshot.classic_patterns["reversal_observations"] = [band]
    result = await read_higher_timeframe(
        publication("1h", active=True),
        SimpleNamespace(get_bundle=AsyncMock(return_value=parent)),
        None,
    )
    assert result.snapshot is None and result.candles == []
    assert result.reversal_observations == [band]
    assert result.reversal_patterns == [] and result.status == "no_pattern"
