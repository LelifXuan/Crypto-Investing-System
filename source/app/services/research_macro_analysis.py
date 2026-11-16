"""Read-only official/forecast/price composition with distinct knowledge frames."""

import asyncio
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.db.models.eventing import EventStore
from app.repositories.research_repository import _record, fact_identity
from app.schemas.research import ResearchHistory, ResearchSeries
from app.schemas.research_macro_analysis import (
    MacroAnalysisFrame,
    MacroMeasureComparison,
    MacroReleaseAnalysis,
    ResearchMacroAnalysis,
)
from app.schemas.research_macro_import import SPECS
from app.schemas.research_macro_release_context import MacroPriceReaction
from app.services.research_macro_expectations import MacroExpectationService
from app.services.research_macro_native_forecasts import known_native_forecasts
from app.services.research_macro_pairing import curated_candidates, pair_measure
from app.services.research_macro_reactions import closed_bar_reaction
from app.services.research_macro_release_heads import known_release_head


class MacroAnalysisError(ValueError):
    def __init__(self, code, status=422):
        super().__init__(code)
        self.status = status


def compact_pair(pair):
    return MacroMeasureComparison(
        metric=pair.metric,
        status=pair.status,
        actual_fact_id=pair.actual.record.fact_id if pair.actual else None,
        forecast_id=pair.selected.forecast_id if pair.selected else None,
        alternative_forecast_ids=tuple(dict.fromkeys(c.forecast_id for c in pair.alternatives)),
        pre_release_basis=pair.pre_release_basis,
        system_knowledge=pair.system_knowledge,
        difference_pp=pair.difference_pp,
        classification=pair.classification,
        vintage_disagreement=pair.vintage_disagreement,
    )


def classify_pairs(head, pairs):
    if head is not None and head.status == "stale":
        return "stale"
    signs = {p.classification for p in pairs if p.status == "paired"}
    if "above" in signs and "below" in signs:
        return "mixed_components"
    if "above" in signs:
        return "above_selected_forecasts"
    if "below" in signs:
        return "below_selected_forecasts"
    if signs == {"in_line"}:
        return "in_line"
    if head is not None and head.measures:
        return "actual_only"
    if any(p.selected for p in pairs):
        return "forecast_only"
    return "unavailable"


def frame_change(previous, current):
    if previous is None:
        return "not_compared"
    previous_ms = (previous.as_of - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(milliseconds=1)

    def actuals(frame):
        return {
            (e.release, m.record.fact.event_time, m.record.fact.metric): m
            for e in frame.events
            if e.actual_head
            for m in e.actual_head.measures
        }

    before, after = actuals(previous), actuals(current)
    changed = {
        k
        for k, m in after.items()
        if k not in before or m.record.fact_id != before[k].record.fact_id
    }
    # A late historical import is coverage, even when another release was
    # already known. Union-level emptiness would mislabel it a new release.
    if any(k not in before and k[1] <= previous.as_of for k in changed):
        return "coverage_changed"
    if any(k[1] > previous.as_of for k in changed):
        return "release_observation_changed"
    if changed:
        return "release_input_revised"
    if before.keys() != after.keys():
        return "coverage_changed"

    def forecasts(frame):
        return {(c.forecast_id, c.metric): c for e in frame.events for c in e.forecasts}

    old, new = forecasts(previous), forecasts(current)
    if old.keys() != new.keys():
        additions = [c for k, c in new.items() if k not in old]
        if not additions or any(c.scheduled_at <= previous.as_of for c in additions):
            return "coverage_changed"
        return "expectation_observation_changed"

    def prices(frame):
        return {
            (e.release, e.scheduled_at, r.series.timeframe): r
            for e in frame.events
            for r in e.reactions
        }

    old, new = prices(previous), prices(current)
    if any(
        k not in new or (r.status == "observed" and new[k].status != "observed")
        for k, r in old.items()
    ):
        return "coverage_changed"
    completed = False
    for key, reaction in new.items():
        prior = old.get(key)
        if reaction.status == "observed":
            if prior is not None and prior.status == "observed":
                if prior.sample_input_hash != reaction.sample_input_hash:
                    return "price_window_input_revised"
            elif (
                prior is not None
                and prior.status == "not_yet_closed"
                and reaction.after_close_ms > previous_ms
            ):
                completed = True
            else:
                return "coverage_changed"
        elif prior is None or prior.status != reaction.status:
            return "coverage_changed"
    if completed:
        return "price_window_completed"
    if (
        [
            (
                e.release,
                e.scheduled_at,
                e.actual_head.status if e.actual_head else None,
                e.classification,
            )
            for e in previous.events
        ]
        != [
            (
                e.release,
                e.scheduled_at,
                e.actual_head.status if e.actual_head else None,
                e.classification,
            )
            for e in current.events
        ]
        or previous.source_errors != current.source_errors
        or previous.scan_limited != current.scan_limited
    ):
        return "coverage_changed"
    return "same_cutoff" if previous.as_of == current.as_of else "same_evidence"


class ResearchMacroAnalysisService:
    def __init__(self, publications, *, clock=None):
        self.publications = publications
        self.database = publications.database
        self.documents = publications.documents
        self.clock = clock or (lambda: datetime.now(UTC))

    async def _ambiguous(self, head, cutoff):
        if not head.event_time or not head.reference_month:
            return False
        async with self.database.session_factory() as session:
            rows = await session.scalars(
                select(EventStore)
                .where(
                    EventStore.event_type == "research.evidence.v1",
                    EventStore.source == "bls_curated",
                    EventStore.partition_key == "research:GLOBAL:macro",
                    EventStore.ts_event == head.event_time,
                    EventStore.ts_ingest <= cutoff,
                    EventStore.payload["metric"]
                    .as_string()
                    .in_([m for m, s in SPECS.items() if s[0] == head.release]),
                    EventStore.payload["metadata"]["reference_month"].as_string()
                    != head.reference_month,
                )
                .limit(16)
            )
            for row in rows:
                try:
                    record = _record(row)
                    if (
                        row.event_id == fact_identity(record.fact)
                        and record.fact.event_time == head.event_time
                    ):
                        return True
                except (ValueError, TypeError, KeyError):
                    continue
        return False

    async def _prices(self, asset, product, cutoff, identities):
        result = {}
        errors = []
        for period, identity in identities.items():
            if identity is None:
                continue
            try:
                snapshot = await self.publications.snapshot(identity, as_of=cutoff)
            except (ValueError, TypeError, KeyError, OSError):
                # A corrupt immutable publication is a source availability
                # failure, not an invalid macro fact or caller market scope.
                # Keep other periods and the independent actual/forecast chain.
                errors.append("price_" + period + "_publication_unavailable")
                continue
            if snapshot is None:
                raise MacroAnalysisError("research_macro_price_not_known", 404)
            if (
                snapshot.analysis.series.asset,
                snapshot.analysis.series.product,
                snapshot.analysis.series.timeframe,
            ) != (asset, product, period):
                raise MacroAnalysisError("research_macro_price_scope_invalid")
            try:
                result[period] = (snapshot, await self.publications.history(snapshot))
            except (ValueError, TypeError, OSError):
                errors.append("price_" + period + "_archive_unavailable")
        return result, errors

    async def _frame(self, asset, product, cutoff, identities):
        prices, errors = await self._prices(asset, product, cutoff, identities)
        events = []
        limited = False
        imports = set()
        expectation_service = MacroExpectationService(
            self.database, self.documents, clock=self.clock
        )
        for release in ("cpi", "ppi"):
            head, curated, native = await asyncio.gather(
                known_release_head(self.database, self.documents, release, cutoff),
                expectation_service.page(release, as_of=cutoff),
                known_native_forecasts(self.database, self.documents, release, cutoff),
            )
            candidates = curated_candidates(curated) + native[0]
            if curated.unreadable_records or native[1]:
                errors.append(release + "_forecast_archive_unavailable")
            if head.issues:
                errors.append(release + "_actual_head_degraded")
            limited = (
                limited or curated.scan_limited or native[2] or "scan_limit_reached" in head.issues
            )
            targets = [(head.event_time, head.reference_month, head)]
            future = sorted(
                {
                    c.scheduled_at
                    for c in candidates
                    if c.scheduled_at > cutoff and c.scheduled_at != head.event_time
                }
            )
            if future:
                targets.append((future[0], None, None))
            if not head.measures and candidates:
                # No actual is inferred just because the calendar date passed.
                nearest = min(
                    (c.scheduled_at for c in candidates if c.scheduled_at >= cutoff),
                    default=max(c.scheduled_at for c in candidates),
                )
                targets = [(nearest, None, None)]
            for when, month, actual_head in targets:
                selected_candidates = [
                    c
                    for c in candidates
                    if c.scheduled_at == when
                    or actual_head is not None
                    and c.reference_month == month
                ]
                if month is None:
                    months = {c.reference_month for c in selected_candidates if c.reference_month}
                    month = next(iter(months)) if len(months) == 1 else None
                actuals = (
                    {m.record.fact.metric: m for m in actual_head.measures} if actual_head else {}
                )
                ambiguous = await self._ambiguous(actual_head, cutoff) if actual_head else False
                pairs = [
                    pair_measure(
                        actuals.get(metric),
                        selected_candidates,
                        metric=metric,
                        as_of=cutoff,
                        actual_stale=actual_head is not None and actual_head.status == "stale",
                        ambiguous_event=ambiguous,
                    )
                    for metric, spec in SPECS.items()
                    if spec[0] == release
                ]
                manifest = {(c.forecast_id, c.metric): c for p in pairs for c in p.alternatives}
                reactions = []
                if when is not None and actual_head is not None and actual_head.measures:
                    for period in ("4h", "1d"):
                        if period in prices:
                            snapshot, history = prices[period]
                            reactions.append(
                                await asyncio.to_thread(
                                    closed_bar_reaction, snapshot, history, when, as_of=cutoff
                                )
                            )
                        else:
                            reactions.append(
                                MacroPriceReaction(
                                    series=ResearchSeries(
                                        asset=asset, product=product, timeframe=period
                                    ),
                                    event_time=when,
                                    status="source_unavailable",
                                )
                            )
                if actual_head:
                    imports.update(m.import_id for m in actual_head.measures)
                events.append(
                    MacroReleaseAnalysis(
                        release=release,
                        reference_month=month,
                        scheduled_at=when,
                        actual_head=actual_head,
                        forecasts=tuple(manifest[k] for k in sorted(manifest)),
                        comparisons=tuple(compact_pair(p) for p in pairs),
                        reactions=tuple(reactions),
                        classification=classify_pairs(actual_head, pairs),
                    )
                )
        return MacroAnalysisFrame(
            as_of=cutoff,
            events=events,
            source_errors=sorted(set(errors)),
            scan_limited=limited,
            release_import_ids=sorted(imports),
        )

    async def read(
        self,
        *,
        asset,
        product,
        as_of,
        four_hour_snapshot_id=None,
        day_snapshot_id=None,
        previous_as_of=None,
        previous_four_hour_snapshot_id=None,
        previous_day_snapshot_id=None,
    ):
        ResearchSeries(asset=asset, product=product, timeframe="4h")
        cutoff = ResearchHistory.aware_utc(as_of)
        now = ResearchHistory.aware_utc(self.clock())
        if cutoff > now:
            raise MacroAnalysisError("research_macro_future_cutoff")
        previous_cutoff = (
            ResearchHistory.aware_utc(previous_as_of) if previous_as_of is not None else None
        )
        if previous_cutoff is not None and previous_cutoff > cutoff:
            raise MacroAnalysisError("research_macro_previous_cutoff_invalid")
        if previous_cutoff is None and (previous_four_hour_snapshot_id or previous_day_snapshot_id):
            raise MacroAnalysisError("research_macro_previous_cutoff_required")
        current = await self._frame(
            asset, product, cutoff, {"4h": four_hour_snapshot_id, "1d": day_snapshot_id}
        )
        previous = (
            await self._frame(
                asset,
                product,
                previous_cutoff,
                {"4h": previous_four_hour_snapshot_id, "1d": previous_day_snapshot_id},
            )
            if previous_cutoff is not None
            else None
        )
        return ResearchMacroAnalysis(
            asset=asset,
            product=product,
            current=current,
            previous=previous,
            change_kind=frame_change(previous, current),
        )
