"""Read canonical divergence evolution; no head substitution, jobs, network or writes."""

import asyncio
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import SQLAlchemyError

from app.schemas.research import ResearchHistory
from app.schemas.research_divergence import ResearchDivergenceContext
from app.schemas.research_divergence_evolution import (
    DivergencePreviousSelection,
    ResearchDivergenceEvolution,
)
from app.schemas.research_weekly_contacts import ResearchWeeklyContacts
from app.services.research_divergence import divergence_frame
from app.services.research_divergence_changes import compare_divergences, comparison_frame
from app.services.research_divergence_reader import (
    ResearchDivergenceError,
    ResearchDivergenceService,
)
from app.services.research_horizons import DAY
from app.services.research_temporal import _known_snapshot
from app.services.research_weekly_contacts import weekly_contacts

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


class ResearchDivergenceEvolutionService:
    def __init__(self, publications, *, clock=None):
        self.publications = publications
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._reads = asyncio.Semaphore(3)

    async def read(
        self,
        *,
        asset,
        product,
        as_of,
        four_hour_snapshot_id,
        day_snapshot_id=None,
        limit=12,
        expiry_bars=12,
        _verified_current: ResearchDivergenceContext | None = None,
    ):
        if (
            type(limit) is not int
            or not 1 <= limit <= 24
            or type(expiry_bars) is not int
            or not 1 <= expiry_bars <= 120
        ):
            raise ResearchDivergenceError("research_divergence_evolution_parameters_outside_limits")
        as_of = ResearchHistory.aware_utc(as_of)
        if as_of > self.clock():
            raise ResearchDivergenceError("research_divergence_evolution_cutoff_not_known")
        # Only the internal reference service supplies its already verified v1
        # projection. REST and capture verification always rebuild it normally.
        if _verified_current is None:
            current = await ResearchDivergenceService(self.publications, clock=self.clock).read(
                asset=asset,
                product=product,
                as_of=as_of,
                four_hour_snapshot_id=four_hour_snapshot_id,
                day_snapshot_id=day_snapshot_id,
                limit=limit,
                expiry_bars=expiry_bars,
            )
        else:
            current = ResearchDivergenceContext.model_validate(
                _verified_current.model_dump(mode="python")
            )
            if (
                (current.asset, current.product, current.as_of) != (asset, product, as_of)
                or current.four_hour.snapshot_id != four_hour_snapshot_id
                or current.day_snapshot_id != day_snapshot_id
                or any(
                    (frame.limit, frame.expiry_bars) != (limit, expiry_bars)
                    for frame in (current.four_hour, current.daily)
                    if frame is not None
                )
            ):
                raise ResearchDivergenceError("research_divergence_evolution_current_mismatch")
        errors, snapshots, attempts = [], {current.four_hour.snapshot_id}, set()
        four = await self.publications.snapshot(four_hour_snapshot_id, as_of=as_of)
        if four is None:
            raise ResearchDivergenceError("research_divergence_price_not_known", 404)
        if four.analysis.formula_version not in {"crypto-price-v2", "crypto-price-v3"}:
            raise ResearchDivergenceError("research_divergence_evolution_profile_unsupported")
        day = (
            await self.publications.snapshot(day_snapshot_id, as_of=as_of)
            if day_snapshot_id
            else None
        )
        if _verified_current is not None:
            for frame, snapshot in ((current.four_hour, four), (current.daily, day)):
                if frame is not None and (
                    snapshot is None
                    or frame.input_hash != snapshot.analysis.input_hash
                    or frame.series != snapshot.analysis.series
                    or frame.first_open_ms != snapshot.analysis.first_open_ms
                    or frame.event_time_ms != snapshot.analysis.event_time_ms
                    or frame.history_document != snapshot.history_document
                    or frame.source_available_at != snapshot.analysis.available_at
                    or frame.source_published_at != snapshot.published_at
                ):
                    raise ResearchDivergenceError("research_divergence_evolution_current_mismatch")
        if day:
            snapshots.add(day.snapshot_id)

        async def known(series, close_ms, cutoff):
            async with self._reads, self.publications.database.session_factory() as session:
                value, status, attempt = await _known_snapshot(session, series, close_ms, cutoff)
            if value:
                snapshots.add(value.snapshot_id)
            if attempt:
                attempts.add(attempt)
            return value, status, attempt

        async def week(frame, snapshot, history, daily, cutoff, slot, requested):
            fields = dict(
                as_of=cutoff,
                snapshot_id=frame.snapshot_id,
                input_hash=frame.input_hash,
                series=frame.series,
                first_open_ms=frame.first_open_ms,
                event_time_ms=frame.event_time_ms,
            )
            if daily is None:
                return ResearchWeeklyContacts(
                    **fields,
                    status="not_known" if requested else "not_requested",
                )
            try:
                daily_history = await self.publications.history(daily) if daily else None
                return await asyncio.to_thread(
                    weekly_contacts,
                    frame,
                    snapshot,
                    history,
                    daily,
                    daily_history,
                    as_of=cutoff,
                )
            except (ValueError, TypeError, OSError, SQLAlchemyError):
                errors.append(f"research_divergence_evolution_{slot}_weekly_unavailable")
                if daily:
                    fields.update(
                        source_snapshot_id=daily.snapshot_id,
                        source_input_hash=daily.analysis.input_hash,
                        source_history_document=daily.history_document,
                        source_series=daily.analysis.series,
                        source_available_at=daily.analysis.available_at,
                        source_published_at=daily.published_at,
                    )
                return ResearchWeeklyContacts(**fields, status="unreadable")

        async def study(frame, snapshot, daily, cutoff, slot, *, requested=True):
            history = await self.publications.history(snapshot)
            weekly = await week(frame, snapshot, history, daily, cutoff, slot, requested)
            value = await asyncio.to_thread(
                comparison_frame,
                frame,
                snapshot,
                history,
                as_of=cutoff,
                weekly=weekly,
            )
            return value

        current_four = await study(
            current.four_hour,
            four,
            day,
            as_of,
            "current_four_hour",
            requested=day_snapshot_id is not None,
        )
        current_day = (
            await study(current.daily, day, day, as_of, "current_daily")
            if current.daily is not None and current.daily.status == "ready"
            else None
        )

        async def prior(frame):
            series = frame.series
            target = frame.event_time_ms - series.duration_ms
            cutoff = EPOCH + timedelta(milliseconds=frame.event_time_ms - 1)
            previous, status, attempt = await known(series, target, cutoff)
            daily, daily_attempt = None, None
            if series.timeframe == "4h":
                daily, _, daily_attempt = await known(
                    series.model_copy(update={"timeframe": "1d"}),
                    target // DAY * DAY,
                    cutoff,
                )
            selection = dict(
                timeframe=series.timeframe,
                as_of=cutoff,
                closed_at_ms=target,
                status=status,
                snapshot_id=previous.snapshot_id if previous else None,
                source_attempt_id=attempt,
                daily_reference_snapshot_id=daily.snapshot_id if daily else None,
                daily_reference_attempt_id=daily_attempt,
            )
            value = None
            if previous is not None:
                try:
                    if previous.analysis.formula_version not in {
                        "crypto-price-v2",
                        "crypto-price-v3",
                    }:
                        selection["status"] = "profile_unsupported"
                    else:
                        history = await self.publications.history(previous)
                        projected = await asyncio.to_thread(
                            divergence_frame,
                            previous,
                            history,
                            limit=limit,
                            expiry_bars=expiry_bars,
                        )
                        reference = previous if series.timeframe == "1d" else daily
                        value = await study(
                            projected,
                            previous,
                            reference,
                            cutoff,
                            f"previous_{series.timeframe}",
                        )
                except (ValueError, TypeError, OSError, SQLAlchemyError):
                    selection["status"] = "archive_unavailable"
                    errors.append(
                        f"research_divergence_evolution_previous_{series.timeframe}_unavailable"
                    )
            return value, DivergencePreviousSelection(**selection)

        previous_four, selection_four = await prior(current.four_hour)
        previous_day, selection_day = await prior(current.daily) if current_day else (None, None)
        return ResearchDivergenceEvolution(
            as_of=as_of,
            asset=asset,
            product=product,
            current=current,
            weekly_four_hour=current_four.weekly,
            weekly_daily=current_day.weekly if current_day else None,
            four_hour=compare_divergences(previous_four, current_four),
            daily=compare_divergences(previous_day, current_day) if current_day else None,
            previous=(selection_four, selection_day) if selection_day else (selection_four,),
            dependency_snapshot_ids=tuple(sorted(snapshots)),
            dependency_attempt_ids=tuple(sorted(attempts)),
            errors=tuple(sorted(set(errors))),
        )
