"""Read one larger chart's own published pattern and exact candle window."""

import logging

from sqlalchemy.exc import SQLAlchemyError

from app.core.timeframes import normalize_timeframe_for_cache
from app.schemas.market import PrecomputeHintRequest
from app.schemas.structure import StructureHigherTimeframeRead
from app.services.closed_candles import candle_close_at, utc
from app.services.structure.classic import MIN_CLASSIC_CANDLES

logger = logging.getLogger(__name__)

NEXT_TIMEFRAME = {"1h": "4h", "4h": "1d", "1d": "1w", "1w": "30d"}


def active_primary(bundle):
    snapshot = bundle.snapshot
    pattern = ((snapshot.classic_patterns or {}).get("primary") if snapshot else None) or {}
    if (
        not pattern
        or not pattern.get("renderable")
        or pattern.get("status")
        in {
            "invalidated",
            "expired",
            "completed",
        }
    ):
        return None
    progress = bundle.target_progress
    if (
        progress
        and progress.pattern_id == pattern.get("id")
        and (progress.second_target_closed_at or progress.invalidated_closed_at)
    ):
        return None
    return pattern


async def _refresh_key(scheduler, instrument_id, timeframe):
    hint = await scheduler.enqueue_hint(
        PrecomputeHintRequest(
            current_page="market-structure",
            instrument_id=instrument_id,
            timeframe=timeframe,
            reason="structure_larger_timeframe",
            priority=4,
            candidates=["structure"],
        )
    )
    key = hint.queued_keys[0] if hint.queued_keys else None
    if key and hint.status == "deduped":
        task = await scheduler.task_status(key)
        if task.status not in {"queued", "running"}:
            key = None
    return key


async def read_higher_timeframe(bundle, service, scheduler, *, instrument_id=None, timeframe=None):
    # A chart and its parent use independently published closed candles.
    if bundle.snapshot:
        instrument_id = instrument_id or bundle.snapshot.instrument_id
        timeframe = timeframe or bundle.snapshot.timeframe
    timeframe = NEXT_TIMEFRAME.get(timeframe)
    if not instrument_id or not timeframe:
        return None
    result = StructureHigherTimeframeRead(
        instrument_id=instrument_id, timeframe=timeframe, status="unavailable"
    )
    try:
        parent = await service.get_bundle(instrument_id, timeframe, include_geometry=True)
        snapshot = parent.snapshot
        if (
            snapshot
            and snapshot.instrument_id == instrument_id
            and snapshot.timeframe == timeframe
            and parent.candles
            and all(
                c.instrument_id == instrument_id
                and normalize_timeframe_for_cache(c.timeframe) == timeframe
                for c in parent.candles
            )
        ):
            classic = snapshot.classic_patterns or {}
            pattern = active_primary(parent)
            result.reversal_patterns = classic.get("reversals") or []
            result.reversal_observations = classic.get("reversal_observations") or []
            result.recent_reversals = classic.get("recent_reversals") or []
            result.retired_pattern = parent.retired_pattern
            result.pattern = pattern
            result.status = "active" if pattern or result.reversal_patterns else "no_pattern"
            result.closed_bars = len(parent.candles)
            if result.status == "no_pattern" and result.closed_bars < MIN_CLASSIC_CANDLES:
                result.status = "insufficient_history"
            result.last_closed_at = candle_close_at(utc(parent.candles[-1].ts_open), timeframe)
            result.swing_summary = next(
                (
                    s.top_reasons[0]
                    for s in snapshot.systems
                    if s.system == "swing" and s.top_reasons
                ),
                None,
            )
            child_patterns = (bundle.snapshot.classic_patterns or {}) if bundle.snapshot else {}
            # Include the larger chart's exact plot window only when it can be displayed.
            # The side-by-side reading uses the parent pattern and its own timestamps.
            if result.status == "active" and not (
                active_primary(bundle) or child_patterns.get("reversals")
            ):
                result.snapshot, result.candles = snapshot, parent.candles
            result.target_progress = parent.target_progress if pattern else None
            result.is_stale = parent.is_stale or parent.freshness_state != "fresh"
            if not result.is_stale:
                return result
        result.refresh_task_key = await _refresh_key(scheduler, instrument_id, timeframe)
        if not result.closed_bars and result.refresh_task_key:
            result.status = "pending"
    except (SQLAlchemyError, OSError, ValueError) as exc:
        logger.warning("Larger structure unavailable for %s %s: %s", instrument_id, timeframe, exc)
    return result
