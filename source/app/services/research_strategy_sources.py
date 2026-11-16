"""Reconstruct frozen source geometry without fetching, scheduling or writing."""

import asyncio
from decimal import localcontext

from app.db.models.eventing import EventStore
from app.repositories.research_repository import _utc
from app.schemas.research import ResearchHistory
from app.schemas.research_momentum import _epoch_ms
from app.schemas.research_price import ResearchPriceAnalysis
from app.schemas.research_strategy_contract import StrategyFormation
from app.schemas.research_strategy_sources import StrategyPriceQualification
from app.services.research_compression import compression_frame
from app.services.research_price import analyze_history
from app.services.research_publication import PRICE_EVENT
from app.services.research_technical import trend_systems


def _rebuild(snapshot, history):
    # Preserve the existing v1/v2 price formula's original ambient precision;
    # its EMA subroutine uses its own explicit context. Do not change old facts.
    with localcontext() as context:
        context.prec = 28
        actual = ResearchPriceAnalysis.model_validate(
            analyze_history(
                history,
                now=snapshot.analysis.calculated_at,
                formula_version=snapshot.analysis.formula_version,
            )
        )
    if actual != snapshot.analysis:
        raise ValueError("strategy_price_analysis_not_reproducible")
    return actual


async def project_strategy_sources(publications, selection, filters, parameters, *, direction, now):
    """Qualify price inputs only. Other families and account/execution stay separate.

    Geometry and ATR come from archived inputs; clients select identities and
    registered thresholds, never their own market measurements. Missing full
    reference coverage is unknown, not a favorable compression percentile.
    """
    now = ResearchHistory.aware_utc(now)
    if direction not in {"long", "short"}:
        raise ValueError("strategy_direction_required")
    if selection.as_of > now:
        raise ValueError("strategy_source_cutoff_not_known")
    checks, blockers = {}, []
    trigger = primary = trigger_systems = primary_systems = frame = formation = None

    def result():
        unavailable = any(value == "unavailable" for value in checks.values())
        return StrategyPriceQualification(
            selection=selection,
            filters=filters,
            evaluated_at=now,
            status="unavailable"
            if unavailable
            else "price_blocked"
            if blockers
            else "price_qualified",
            blockers=tuple(blockers),
            checks=checks,
            formation=formation,
            trigger_price=trigger,
            primary_price=primary,
            trigger_systems=trigger_systems,
            primary_systems=primary_systems,
            compression=frame,
        )

    roots = await asyncio.gather(
        publications.snapshot(selection.snapshot_id, as_of=selection.as_of),
        publications.snapshot(selection.primary_snapshot_id, as_of=selection.as_of),
        return_exceptions=True,
    )
    if any(isinstance(value, asyncio.CancelledError) for value in roots):
        raise asyncio.CancelledError
    trigger, primary = (None if isinstance(value, BaseException) else value for value in roots)
    if any(isinstance(value, BaseException) for value in roots):
        checks["published_roots"] = "unavailable"
        blockers.append("price_root_invalid_or_unreadable")
        return result()
    if trigger is None or primary is None:
        checks["published_roots"] = "unavailable"
        blockers.append("price_root_not_known_at_cutoff")
        return result()
    expected_primary = selection.series.model_copy(update={"timeframe": "1d"})
    if trigger.analysis.series != selection.series or primary.analysis.series != expected_primary:
        checks["published_roots"] = "failed"
        blockers.append("price_root_scope_mismatch")
        return result()
    checks["published_roots"] = "pass"
    try:
        histories = await asyncio.gather(
            publications.history(trigger), publications.history(primary)
        )
        rebuilt = await asyncio.gather(
            *[
                asyncio.to_thread(_rebuild, snapshot, history)
                for snapshot, history in zip((trigger, primary), histories, strict=True)
            ]
        )
        frame = await asyncio.to_thread(
            compression_frame,
            trigger,
            histories[0],
            as_of=selection.as_of,
            window_days=selection.window_days,
        )
    except (ValueError, OSError, TypeError, KeyError):
        checks["archive_reconstruction"] = "unavailable"
        blockers.append("price_archive_unreadable_or_analysis_mismatch")
        return result()
    checks["archive_reconstruction"] = "pass"
    for role, analysis in zip(("trigger", "primary"), rebuilt, strict=True):
        expected = (
            (_epoch_ms(now) - 90000) // analysis.series.duration_ms
        ) * analysis.series.duration_ms
        fresh = (
            analysis.event_time_ms
            >= expected - filters.maximum_price_lag_bars * analysis.series.duration_ms
        )
        contiguous = analysis.quality == "closed_candles" and not analysis.gaps
        checks[f"{role}_coverage"] = "pass" if fresh and contiguous else "failed"
        if not fresh:
            blockers.append(f"{role}_price_stale")
        if not contiguous:
            blockers.append(f"{role}_price_gapped")
    trigger_systems, primary_systems = (trend_systems(value) for value in rebuilt)
    wanted = "bullish_alignment" if direction == "long" else "bearish_alignment"
    for role, systems, required in (
        ("primary", primary_systems, True),
        ("trigger", trigger_systems, filters.require_trigger_alignment),
    ):
        if not required:
            checks[f"{role}_alignment"] = "not_required"
        elif not systems.confirmed:
            missing = "unavailable" in {systems.ema_direction, systems.vegas_direction}
            checks[f"{role}_alignment"] = "unavailable" if missing else "failed"
            blockers.append(f"{role}_ema_vegas_not_confirmed")
        elif systems.combined_direction != wanted:
            checks[f"{role}_alignment"] = "failed"
            blockers.append(f"{role}_ema_vegas_direction_mismatch")
        else:
            checks[f"{role}_alignment"] = "pass"
    features = {feature.name: feature for feature in frame.features}
    volume = next(value for value in frame.volume_baselines if value.name == "quote_volume")
    compression = {}
    for name, ceiling in (
        ("range_width", filters.range_midrank_max),
        ("mean_relative_tr", filters.true_range_midrank_max),
    ):
        feature = features[name]
        compression[name] = (
            "unavailable"
            if feature.status != "ready" or feature.reference.status != "ready"
            else "pass"
            if feature.reference.midrank <= ceiling
            else "failed"
        )
    compression["quote_volume"] = (
        "unavailable"
        if volume.status != "ready"
        else "pass"
        if volume.ratio >= filters.quote_volume_equal_window_ratio_min
        else "failed"
    )
    if parameters.family == "compression_breakout":
        for name, value in compression.items():
            checks[f"compression_{name}"] = value
            if value != "pass":
                blockers.append(f"compression_{name}_{value}")
    else:
        checks["compression"] = "not_required"
    eligible = (
        "unknown"
        if "unavailable" in compression.values()
        else "eligible"
        if set(compression.values()) == {"pass"}
        else "ineligible"
    )
    if (
        frame.low is None
        or frame.high is None
        or frame.low >= frame.high
        or (trigger.analysis.atr_14 is None or trigger.analysis.atr_14 <= 0)
    ):
        checks["formation_geometry"] = "unavailable"
        blockers.append("formation_window_or_atr_missing")
        return result()
    checks["formation_geometry"] = "pass"
    async with publications.database.session_factory() as session:
        rows = [await session.get(EventStore, value.snapshot_id) for value in (trigger, primary)]
    if any(row is None or row.event_type != PRICE_EVENT for row in rows):
        checks["publication_receipts"] = "unavailable"
        blockers.append("publication_receipt_unavailable")
        return result()
    known = max(
        *[_utc(row.ts_ingest) for row in rows],
        trigger.published_at,
        primary.published_at,
        trigger.analysis.available_at,
        primary.analysis.available_at,
    )
    formation = StrategyFormation(
        series=selection.series,
        price_snapshot_id=trigger.snapshot_id,
        price_input_hash=trigger.analysis.input_hash,
        history_document=trigger.history_document,
        lower=frame.low,
        upper=frame.high,
        atr=trigger.analysis.atr_14,
        formation_close_ms=trigger.analysis.event_time_ms,
        price_published_at=trigger.published_at,
        source_known_at=known,
        compression_eligibility=eligible,
        cohort="published_inputs",
    )
    return result()
