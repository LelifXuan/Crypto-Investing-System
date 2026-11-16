"""Freeze one hypothesis; replay only complete bars AFTER its real record clock."""

from decimal import Decimal

from app.schemas.research import ResearchHistory
from app.schemas.research_compression_episode import (
    CompressionEpisodeEvolution,
    ResearchCompressionEpisode,
    activation_open,
    episode_identity,
    epoch_ms,
)
from app.services.research_compression import _bars, compression_frame


def freeze_episode(formation, request, *, tenant_id, actor_id, recorded_at):
    primary = next(f for f in formation.features if f.name == "range_width")
    if primary.reference.status != "ready" or primary.reference.midrank > Decimal("0.2"):
        raise ValueError("research_compression_episode_not_eligible")
    if formation.high <= formation.low:
        raise ValueError("research_compression_episode_degenerate_box")
    activation = activation_open(recorded_at, formation.series.duration_ms)
    return ResearchCompressionEpisode(
        episode_id=episode_identity(tenant_id, request),
        tenant_id=tenant_id,
        actor_id=actor_id,
        recorded_at=recorded_at,
        request=request,
        formation=formation,
        lower=formation.low,
        upper=formation.high,
        formation_age_ms=epoch_ms(recorded_at) - formation.source_close_ms,
        activation_open_ms=activation,
        expiry_close_ms=activation + request.terms.expiry_bars * formation.series.duration_ms,
    )


def _path(episode, rows):
    side, streak, attempt = None, 0, 0
    result = []
    confirm = episode.request.terms.confirmation_closes
    duration = episode.formation.series.duration_ms
    for bar in rows:
        previous, was_confirmed = side, side is not None and streak >= confirm
        upper_touch = bar.low <= episode.upper <= bar.high
        lower_touch = bar.low <= episode.lower <= bar.high
        markers = []
        if upper_touch:
            markers.append("upper_test")
        if lower_touch:
            markers.append("lower_test")
        position = (
            "upper" if bar.close > episode.upper else "lower" if bar.close < episode.lower else None
        )
        if position is None:
            if side is not None:
                markers.append("returned_to_box")
            side, streak, state = None, 0, "inside"
        else:
            if side != position:
                if side is not None:
                    # A gap to the opposite outside is NOT proof of an
                    # intervening inside close or the order of intrabar trades.
                    markers.append("opposite_close")
                attempt += 1
                side, streak = position, 1
                markers.append("closed_breakout")
            else:
                streak += 1
            if streak == confirm:
                markers.append("outside_confirmed")
            if (
                was_confirmed
                and previous == side
                and (upper_touch if side == "upper" else lower_touch)
            ):
                markers.append("retest_held")
            state = "outside_confirmed" if streak >= confirm else "outside_candidate"
        if bar.ts_open + duration == episode.expiry_close_ms:
            markers.append("window_expired")
        result.append(
            dict(
                open_ms=bar.ts_open,
                high=bar.high,
                low=bar.low,
                close=bar.close,
                markers=tuple(markers),
                previous_side=previous,
                side=side,
                state=state,
                attempt=attempt,
                outside_closes=streak,
            )
        )
    return tuple(result)


def evolve_episode(
    episode, formation_snapshot, formation_history, current_snapshot, current_history, *, as_of
):
    as_of = ResearchHistory.aware_utc(as_of)
    # Rebuild even a well-typed stored fact: an altered metric can remain
    # structurally valid. Frozen observations never trust a browser's prices.
    verified = compression_frame(
        formation_snapshot,
        formation_history,
        as_of=episode.request.as_of,
        window_days=episode.request.terms.window_days,
    )
    if verified != episode.formation:
        raise ValueError("research_compression_episode_formation_changed")
    if current_snapshot.analysis.series != episode.formation.series:
        raise ValueError("research_compression_episode_scope_mismatch")
    old = _bars(formation_snapshot, formation_history, episode.request.as_of)
    current = _bars(current_snapshot, current_history, as_of)
    a = current_snapshot.analysis
    duration = a.series.duration_ms
    required = min(epoch_ms(as_of) // duration * duration, episode.expiry_close_ms)
    old_by_time, new_by_time = {b.ts_open: b for b in old}, {b.ts_open: b for b in current}
    overlap = sorted(old_by_time.keys() & new_by_time.keys())
    revised = sum(old_by_time[t] != new_by_time[t] for t in overlap)
    base = dict(
        episode=episode,
        as_of=as_of,
        current_snapshot_id=current_snapshot.snapshot_id,
        current_input_hash=a.input_hash,
        current_history_document=current_snapshot.history_document,
        current_source_close_ms=a.event_time_ms,
        current_source_available_at=a.available_at,
        current_source_published_at=current_snapshot.published_at,
        time_status="expired" if epoch_ms(as_of) >= episode.expiry_close_ms else "active",
        required_through_close_ms=required,
        overlap_bars=len(overlap),
        revised_bars=revised,
        basis_changed=a.first_open_ms != episode.formation.canonical_first_open_ms,
    )
    if revised:
        return CompressionEpisodeEvolution(
            **base, status="input_revised", errors=("overlapping_ohlcv_revised",)
        )
    # The n forming bars AND their preceding close must still be present. A
    # rolling start may change without moving the frozen hypothesis, but a
    # missing formation/monitoring interval cannot be silently spliced.
    n = episode.formation.required_bars
    forming_start = episode.formation.end_close_ms - (n + 1) * duration
    if any(
        t not in new_by_time for t in range(forming_start, episode.formation.end_close_ms, duration)
    ):
        return CompressionEpisodeEvolution(
            **base, status="coverage_missing", errors=("formation_window_unavailable",)
        )
    if required <= episode.activation_open_ms:
        return CompressionEpisodeEvolution(**base, status="awaiting_prices")
    available = min(required, a.event_time_ms)
    stamps = range(episode.activation_open_ms, available, duration)
    if available <= episode.activation_open_ms or any(t not in new_by_time for t in stamps):
        return CompressionEpisodeEvolution(
            **base, status="coverage_missing", errors=("monitoring_interval_unavailable",)
        )
    observations = _path(episode, [new_by_time[t] for t in stamps])
    return CompressionEpisodeEvolution(
        **base,
        status="ready" if available == required else "partial_coverage",
        observations=observations,
        observed_state=observations[-1]["state"],
        observed_through_close_ms=available,
        errors=() if available == required else ("latest_closed_price_missing",),
    )
