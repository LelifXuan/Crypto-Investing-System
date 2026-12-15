"""Read-only price-condition comparisons with explicit knowledge semantics."""

import asyncio
import re
from datetime import datetime, timedelta, timezone

from app.db.models.eventing import EventStore
from app.repositories.research_temporal import known_price_attempts, known_price_row
from app.schemas.research import ResearchSeries
from app.schemas.research_observations import (
    ResearchConditionContext,
    ResearchConditionFrame,
    ResearchHistoricalConditions,
)
from app.schemas.research_price import ResearchPriceAnalysis
from app.services.research_price import analyze_history
from app.services.research_snapshot_reader import publication, utc
from app.services.research_structure_observations import structural_retests
from app.services.research_technical import trend_systems

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
FOUR_HOURS = 14_400_000
DAY = 86_400_000


class ConditionContextError(ValueError):
    def __init__(self, code, status=422):
        super().__init__(code)
        self.status = status


def condition_frame(snapshot, history, *, closed_by_ms, basis):
    """Project an already verified archive; never change its publication clock.

    Truncation uses the current publication's exact calculation segment. It
    cannot import older pre-gap candles or right-side pivot confirmations. The
    returned source clocks remain those of the input, not a claim that this
    counterfactual projection existed at the earlier close.
    """
    original = snapshot.analysis
    if original.formula_version not in ("crypto-price-v2", "crypto-price-v3"):
        raise ValueError("research_condition_profile_unsupported")
    target = closed_by_ms // original.series.duration_ms * original.series.duration_ms
    bars = tuple(
        b
        for b in history.candles
        if original.first_open_ms <= b.ts_open <= original.last_open_ms
        and b.closed
        and b.ts_open + original.series.duration_ms <= target
    )
    if not bars or bars[-1].ts_open + original.series.duration_ms != target:
        return None
    if original.gaps or original.quality != "closed_candles":
        return None
    if basis == "published_input":
        if target != original.event_time_ms or len(bars) != original.closed_bars:
            return None
        analysis = original
    else:
        analysis = ResearchPriceAnalysis.model_validate(
            analyze_history(
                history.model_copy(update={"candles": bars}),
                now=original.calculated_at,
                formula_version=original.formula_version,
            )
        )
    return ResearchConditionFrame(
        basis=basis,
        source_snapshot_id=snapshot.snapshot_id,
        source_input_hash=original.input_hash,
        source_published_at=snapshot.published_at,
        source_available_at=original.available_at,
        series=analysis.series,
        event_time_ms=analysis.event_time_ms,
        input_hash=analysis.input_hash,
        price_formula_version=analysis.formula_version,
        closed_bars=analysis.closed_bars,
        close=analysis.close,
        **(
            {"ema_6": analysis.ema["6"].value}
            if analysis.formula_version == "crypto-price-v3"
            else {"ema_30": analysis.ema["30"].value}
        ),
        atr_14=analysis.atr_14,
        natr_14=analysis.natr_14,
        quote_volume_ratio_20=analysis.quote_volume_ratio_20,
        trend_systems=trend_systems(analysis),
        key_levels=analysis.key_levels,
        retests=structural_retests(analysis, bars),
    )


async def _known_snapshot(session, series, closed_at_ms, as_of):
    """Follow actual transitions, preserving A -> B -> A and failure state."""
    attempts = await known_price_attempts(session, series, closed_at_ms=closed_at_ms, as_of=as_of)
    degraded = False
    for attempt in attempts:
        payload = attempt.payload
        if (
            attempt.source != series.key
            or re.fullmatch(r"research-attempt:[0-9a-f]{32}", attempt.event_id) is None
            or attempt.schema_version != 1
            or not isinstance(payload, dict)
            or utc(attempt.ts_event) > as_of
            or utc(attempt.ts_event) != utc(attempt.ts_ingest)
        ):
            return None, "invalid_publication", None
        try:
            checked = datetime.fromisoformat(payload["checked_at"])
            if checked.tzinfo is None or not utc(attempt.ts_ingest) >= checked >= EPOCH:
                raise ValueError("research_historical_attempt_clock_invalid")
        except (ValueError, TypeError, KeyError):
            return None, "invalid_publication", None
        if payload.get("status") == "source_unavailable":
            degraded = True
            continue
        identity = payload.get("snapshot_id")
        if payload.get("status") != "ready" or not isinstance(identity, str):
            return None, "invalid_publication", None
        row = await session.get(EventStore, identity)
        if row is None:
            return None, "invalid_publication", None
        try:
            snapshot = publication(row, series=series)
            if max(snapshot.analysis.available_at, snapshot.published_at) > checked:
                raise ValueError("research_historical_attempt_future_reference")
            if snapshot.analysis.event_time_ms != closed_at_ms or utc(
                row.ts_event
            ) != EPOCH + timedelta(milliseconds=closed_at_ms):
                return None, "missing_publication", attempt.event_id
        except (ValueError, TypeError):
            return None, "invalid_publication", attempt.event_id
        return snapshot, "source_unavailable" if degraded else "ready", attempt.event_id
    if attempts:
        return None, "source_unavailable" if degraded else "invalid_publication", None
    row = await known_price_row(session, series, closed_at_ms=closed_at_ms, as_of=as_of)
    if row is None:
        return None, "missing_publication", None
    try:
        snapshot = publication(row, series=series)
        if (
            snapshot.analysis.event_time_ms != closed_at_ms
            or max(snapshot.published_at, snapshot.analysis.available_at) > as_of
        ):
            raise ValueError("research_historical_publication_clock_invalid")
    except (ValueError, TypeError):
        return None, "invalid_publication", None
    return snapshot, "publication_only", None


async def _historical_conditions(
    publications, series, *, previous_close_ms, current_close_ms, formula_version
):
    # Last whole-millisecond cutoff before the new close, NOT the previous
    # candle's close and NOT a claim that a user saved a decision.
    cutoff = EPOCH + timedelta(milliseconds=current_close_ms - 1)
    result = dict(status="missing_publication", as_of=cutoff)
    async with publications.database.session_factory() as session:
        four, four_status, four_attempt = await _known_snapshot(
            session, series, previous_close_ms, cutoff
        )
        daily_series = ResearchSeries(asset=series.asset, product=series.product, timeframe="1d")
        daily, daily_status, daily_attempt = await _known_snapshot(
            session, daily_series, previous_close_ms // DAY * DAY, cutoff
        )
    result.update(four_hour_attempt_id=four_attempt, daily_attempt_id=daily_attempt)
    if four is None:
        return ResearchHistoricalConditions(**{**result, "status": four_status}), None
    if four.analysis.formula_version != formula_version or (
        daily and daily.analysis.formula_version != four.analysis.formula_version
    ):
        return ResearchHistoricalConditions(**{**result, "status": "profile_mismatch"}), None
    try:
        history = await publications.history(four)
        four_history = history
        result["four_hour"] = await asyncio.to_thread(
            condition_frame, four, history, closed_by_ms=previous_close_ms, basis="published_input"
        )
        if daily:
            history = await publications.history(daily)
            result["daily"] = await asyncio.to_thread(
                condition_frame,
                daily,
                history,
                closed_by_ms=previous_close_ms,
                basis="published_input",
            )
    except (ValueError, OSError, TypeError):
        return ResearchHistoricalConditions(**{**result, "status": "archive_unavailable"}), None
    if result.get("four_hour") is None:
        status = "archive_unavailable"
    elif "source_unavailable" in (four_status, daily_status):
        status = "source_unavailable"
    elif daily_status == "invalid_publication":
        status = "invalid_publication"
    elif result.get("daily") is None:
        status = "incomplete_daily"
    elif "publication_only" in (four_status, daily_status):
        status = "publication_only"
    else:
        status = "ready"
    return ResearchHistoricalConditions(**{**result, "status": status}), four_history


def _input_relation(current_history, old_history, current_frame, old_frame):
    """Distinguish real OHLCV corrections from rolling windows or decimal text."""
    if not all((current_frame, old_frame, old_history)):
        return "unavailable", 0
    duration = current_frame.series.duration_ms

    def rows(history, frame):
        start = frame.event_time_ms - frame.closed_bars * duration
        return {b.ts_open: b for b in history.candles if start <= b.ts_open < frame.event_time_ms}

    current, old = rows(current_history, current_frame), rows(old_history, old_frame)
    common = current.keys() & old.keys()
    if not common:
        return "unavailable", 0
    if any(current[key] != old[key] for key in common):
        return "overlap_revised", len(common)
    if current_frame.input_hash == old_frame.input_hash:
        return "same_input", len(common)
    if current.keys() == old.keys():
        return "equivalent_values", len(common)
    return "window_changed", len(common)


async def build_condition_context(
    publications, snapshot, history, price, *, as_of, day_snapshot_id
):
    end = snapshot.analysis.event_time_ms
    start = price.from_close_ms if price.status == "paired" else None
    result = dict(
        snapshot_id=snapshot.snapshot_id,
        input_hash=snapshot.analysis.input_hash,
        day_snapshot_id=day_snapshot_id,
        as_of=as_of,
        from_close_ms=start,
        to_close_ms=end,
        historical=ResearchHistoricalConditions(
            status="not_evaluated", as_of=EPOCH + timedelta(milliseconds=end - 1)
        ),
    )
    if snapshot.analysis.formula_version not in ("crypto-price-v2", "crypto-price-v3"):
        return ResearchConditionContext(**result, status="unsupported_profile")
    if start is None:
        return ResearchConditionContext(**result, status="insufficient_history")
    if snapshot.analysis.gaps or snapshot.analysis.quality != "closed_candles":
        return ResearchConditionContext(**result, status="history_gapped")
    result["previous_four_hour"] = await asyncio.to_thread(
        condition_frame, snapshot, history, closed_by_ms=start, basis="truncated_current_history"
    )
    status = "four_hour_only"
    if day_snapshot_id:
        day = await publications.snapshot(day_snapshot_id, as_of=as_of)
        if day and (
            day.analysis.series.asset,
            day.analysis.series.product,
            day.analysis.series.timeframe,
        ) != (snapshot.analysis.series.asset, snapshot.analysis.series.product, "1d"):
            raise ConditionContextError("research_condition_daily_market_mismatch")
        status = "daily_archive_unavailable"
        if day and day.analysis.formula_version == snapshot.analysis.formula_version:
            try:
                day_history = await publications.history(day)
                result["previous_daily"] = await asyncio.to_thread(
                    condition_frame,
                    day,
                    day_history,
                    closed_by_ms=start,
                    basis="truncated_current_history",
                )
            except (ValueError, OSError, TypeError):
                result["previous_daily"] = None
            if result["previous_daily"]:
                status = "ready"
    result["historical"], old_history = await _historical_conditions(
        publications,
        snapshot.analysis.series,
        previous_close_ms=start,
        current_close_ms=end,
        formula_version=snapshot.analysis.formula_version,
    )
    result["previous_input_relation"], result["comparable_bars"] = _input_relation(
        history, old_history, result["previous_four_hour"], result["historical"].four_hour
    )
    return ResearchConditionContext(**result, status=status)
