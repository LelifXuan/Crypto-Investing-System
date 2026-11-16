"""Read-only comparison anchored to the actual head replacement transaction."""

import asyncio
from datetime import datetime, timezone
from decimal import localcontext

from app.repositories.research_repository import ResearchRepository
from app.schemas.research_changes import ResearchPriceChanges
from app.schemas.research_price import ResearchPriceAnalysis
from app.services.research_price import EMA_PROFILES, analyze_history


class ResearchChangesError(ValueError):
    def __init__(self, code, status=503):
        super().__init__(code)
        self.status = status


def _verified_bars(snapshot, history):
    if history.series != snapshot.analysis.series:
        raise ValueError("research_changes_series_mismatch")
    analysis = snapshot.analysis
    rebuilt = analyze_history(
        history, now=analysis.calculated_at, formula_version=analysis.formula_version
    )
    if ResearchPriceAnalysis.model_validate(rebuilt) != analysis:
        raise ValueError("research_changes_input_mismatch")
    return {
        bar.ts_open: bar
        for bar in history.candles
        if bar.closed and analysis.first_open_ms <= bar.ts_open <= analysis.last_open_ms
    }


def compare_publications(
    attempt_id, at, current, previous, current_history=None, previous_history=None
):
    a, b = previous.analysis if previous else None, current.analysis
    data = dict(
        attempt_id=attempt_id,
        observed_at=at,
        series=b.series,
        from_snapshot_id=previous.snapshot_id if previous else None,
        to_snapshot_id=current.snapshot_id,
        from_published_at=previous.published_at if previous else None,
        to_published_at=current.published_at,
        from_close_ms=a.event_time_ms if a else None,
        to_close_ms=b.event_time_ms,
        before_close=a.close if a else None,
        after_close=b.close,
        trend_before=a.trend if a else None,
        trend_after=b.trend,
        formula_before=a.formula_version if a else None,
        formula_after=b.formula_version,
    )
    if previous is None:
        return ResearchPriceChanges(**data, kind="initial", notes=("no_prior_head",))
    if a.series != b.series:
        raise ValueError("research_changes_series_mismatch")
    data["reused_publication"] = current.published_at < previous.published_at
    if a.formula_version != b.formula_version:
        return ResearchPriceChanges(
            **data, kind="formula_change", notes=("formula_not_comparable",)
        )
    if b.formula_version not in EMA_PROFILES:
        return ResearchPriceChanges(
            **data, kind="unsupported_formula", notes=("parser_not_available",)
        )
    before, after = (
        _verified_bars(previous, previous_history),
        _verified_bars(current, current_history),
    )
    common = before.keys() & after.keys()
    revised = sum(before[key] != after[key] for key in common)
    new = sum(key > a.last_open_ms for key in after)
    older = sum(key < a.first_open_ms for key in after)
    removed = len(before.keys() - after.keys())
    expected = max(0, (b.event_time_ms - a.event_time_ms) // b.series.duration_ms)
    kind = (
        "unchanged"
        if current.snapshot_id == previous.snapshot_id
        else "older_market_time"
        if b.event_time_ms < a.event_time_ms
        else "no_overlap"
        if not common
        else "new_closed_bars"
        if new
        else "history_revision"
        if revised
        else "history_extension"
        if older
        else "window_changed"
    )
    notes = []
    if revised:
        notes.append("overlapping_input_revised")
    if new != expected:
        notes.append("forward_intervals_missing")
    if a.gaps or b.gaps:
        notes.append("history_contains_gaps")
    if data["reused_publication"]:
        notes.append("earlier_publication_reactivated")
    levels = []
    for role in ["support", "resistance"]:
        old = next((v for v in a.key_levels if v.role == role), None)
        now = next((v for v in b.key_levels if v.role == role), None)

        def identity(v):
            return (v.price, v.anchor_open_ms, v.confirmed_at_ms, v.formula) if v else None

        level_kind = (
            "unchanged"
            if old == now
            else "anchor_added"
            if old is None
            else "anchor_removed"
            if now is None
            else "anchor_replaced"
            if identity(old) != identity(now)
            else "close_side_changed"
        )
        levels.append(dict(role=role, before=old, after=now, kind=level_kind))
    # Descriptive close-to-close change, not execution return or PnL. Decimal
    # division is rounded to 50 significant digits in this comparison version.
    with localcontext() as context:
        context.prec = 50
        delta = b.close - a.close
        percent = delta / a.close * 100
    return ResearchPriceChanges(
        **data,
        kind=kind,
        overlap_bars=len(common),
        revised_overlap_bars=revised,
        new_closed_bars=new,
        expected_new_intervals=expected,
        added_older_bars=older,
        removed_bars=removed,
        close_change=delta,
        percent_change=percent,
        levels=levels,
        notes=notes,
    )


async def published_changes(publications, attempt_id):
    async with publications.database.session_factory() as session:
        attempt = await ResearchRepository(session).source_attempt_by_id(
            attempt_id, as_of=datetime.now(timezone.utc)
        )
    if (
        not attempt
        or attempt["payload"].get("comparison_contract") != "price-head-transition-v1"
        or attempt["payload"].get("status") != "ready"
    ):
        raise ResearchChangesError("research_changes_not_recorded", 404)
    payload = attempt["payload"]
    at = attempt["recorded_at"]
    current = await publications.snapshot(payload.get("snapshot_id", ""), as_of=at)
    previous_id = payload.get("previous_snapshot_id")
    previous = await publications.snapshot(previous_id, as_of=at) if previous_id else None
    if current is None or previous_id and previous is None:
        raise ResearchChangesError("research_changes_snapshot_missing")
    for snapshot in [current, previous]:
        if snapshot and (
            snapshot.analysis.series.key != attempt["source"]
            or max(snapshot.published_at, snapshot.analysis.available_at) > at
        ):
            raise ResearchChangesError("research_changes_identity_or_clock_invalid")
    try:
        histories = (None, None)
        if (
            previous
            and previous.analysis.formula_version == current.analysis.formula_version
            and current.analysis.formula_version in EMA_PROFILES
        ):
            histories = await asyncio.gather(
                publications.history(current), publications.history(previous)
            )
        return await asyncio.to_thread(
            compare_publications, attempt_id, at, current, previous, *histories
        )
    except (ValueError, OSError) as exc:
        raise ResearchChangesError("research_changes_archive_unreadable") from exc
