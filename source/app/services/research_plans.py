"""Tenant-scoped, optimistic, append-only plans with frozen point-in-time inputs."""

import asyncio
import hashlib
import json
from datetime import datetime, timezone

from sqlalchemy import select

from app.db.models.eventing import EventStore
from app.repositories.research_plans import ResearchPlanRepository
from app.repositories.research_repository import EVENT_TYPE, ResearchRepository, _record, _utc
from app.schemas.research import ResearchSeries
from app.schemas.research_plan import (
    FrozenPlanEvidence,
    FrozenSourceAvailability,
    ResearchPlanPage,
    ResearchPlanRevision,
)
from app.schemas.research_price import ResearchPriceSnapshot
from app.services.coinglass_research import metrics_for
from app.services.research_plan_reading import verify_plan_reading
from app.services.research_plan_references import PlanReferenceError, verify_level_references
from app.services.research_plan_replay import replay_plan
from app.services.research_publication import PRICE_EVENT
from app.services.research_reading_inputs import ReadingError


class ResearchPlanError(ValueError):
    def __init__(self, code: str, status: int = 409):
        super().__init__(code)
        self.status = status


class ResearchPlanService:
    def __init__(self, publications, *, clock=None):
        self.publications = publications
        self.database = publications.database
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._replay_limit = asyncio.Semaphore(3)
        self._reference_limit = asyncio.Semaphore(3)

    async def write(self, request, *, tenant_id: str, actor_id: str, plan_id: str | None = None):
        now = self.clock()
        identity = hashlib.sha256(f"{tenant_id}:{request.request_id}".encode()).hexdigest()
        revision_id = "research-plan-revision:" + identity
        payload = request.model_dump(mode="json")
        # Older request hashes predate optional references. Preserve their exact
        # canonical shape so retrying an old UUID still returns its receipt.
        if not request.evidence.level_references:
            payload["evidence"].pop("level_references", None)
        if request.evidence.reading_id is None:
            payload["evidence"].pop("reading_id", None)
        digest = hashlib.sha256(
            json.dumps(
                {"plan_id": plan_id, "request": payload},
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        references = ()
        reading = None
        if request.evidence.level_references or request.evidence.reading_id:
            async with self.database.session_factory() as session:
                existing = await ResearchPlanRepository(session, tenant_id).revision(revision_id)
            if existing:
                if existing.request_hash != digest:
                    raise ResearchPlanError("research_plan_idempotency_conflict")
                return existing
            if request.status == "active" and request.evidence.level_references:
                try:
                    async with self._reference_limit:
                        references = await verify_level_references(self.publications, request, now)
                except PlanReferenceError as exc:
                    raise ResearchPlanError(str(exc), exc.status) from exc
            if request.status == "active" and request.evidence.reading_id:
                try:
                    async with self._reference_limit:
                        reading = await verify_plan_reading(
                            self.publications, request, tenant_id=tenant_id, now=now
                        )
                except ReadingError as exc:
                    code = str(exc)
                    if not code.startswith("research_plan_"):
                        code = (
                            "research_plan_reading_archive_unavailable"
                            if exc.status == 503
                            else "research_plan_reading_not_found"
                        )
                    raise ResearchPlanError(code, 503 if exc.status == 503 else 422) from exc
        async with self.database.writer_session() as session:
            repo = ResearchPlanRepository(session, tenant_id)
            existing = await repo.revision(revision_id)
            if existing:
                if existing.request_hash != digest:
                    raise ResearchPlanError("research_plan_idempotency_conflict")
                return existing
            previous = await repo.head(plan_id) if plan_id else None
            if plan_id and previous is None:
                raise ResearchPlanError("research_plan_not_found", 404)
            if request.expected_revision_id != (previous.revision_id if previous else None):
                raise ResearchPlanError("research_plan_revision_conflict")
            if not previous and request.status != "active":
                raise ResearchPlanError("research_plan_must_start_active", 422)
            if request.status == "active" and request.terms.expires_at <= now:
                raise ResearchPlanError("research_plan_expiry_must_be_future", 422)
            if previous and (previous.request.terms.asset, previous.request.terms.product) != (
                request.terms.asset,
                request.terms.product,
            ):
                raise ResearchPlanError("research_plan_market_cannot_change", 422)
            if previous and now < previous.recorded_at:
                raise ResearchPlanError("research_plan_clock_regression")
            if previous and request.status == "closed":
                # Ending a research plan is a management fact. It must remain
                # possible during a market outage or loss of a mutable head.
                # Preserve both the original terms and evidence capture clock.
                if request.terms != previous.request.terms:
                    raise ResearchPlanError("research_plan_close_must_keep_terms", 422)
                if request.evidence != previous.request.evidence:
                    raise ResearchPlanError("research_plan_close_must_keep_evidence", 422)
                frozen = previous.frozen.model_copy(
                    update={
                        "captured_at": previous.frozen.captured_at or previous.recorded_at,
                        "warnings": tuple(
                            dict.fromkeys(
                                (*previous.frozen.warnings, "closure_reuses_frozen_evidence")
                            )
                        ),
                    }
                )
            else:
                frozen = await self._freeze(session, request, now, references, reading)
            revision = ResearchPlanRevision(
                plan_id=plan_id or "research-plan:" + identity,
                revision_id=revision_id,
                revision_number=previous.revision_number + 1 if previous else 1,
                previous_revision_id=previous.revision_id if previous else None,
                tenant_id=tenant_id,
                actor_id=actor_id,
                recorded_at=now,
                request_hash=digest,
                request=request,
                frozen=frozen,
            )
            await repo.append(revision)
            return revision

    async def _freeze(self, session, request, now, references=(), reading=None):
        prices, facts, warnings = [], [], []
        for sid in request.evidence.price_snapshot_ids:
            row = await session.get(EventStore, sid)
            if row is None or row.event_type != PRICE_EVENT:
                raise ResearchPlanError("research_plan_price_evidence_not_found", 422)
            snap = ResearchPriceSnapshot.model_validate(row.payload)
            if max(_utc(row.ts_ingest), snap.published_at, snap.analysis.available_at) > now:
                raise ResearchPlanError("research_plan_evidence_not_yet_known", 422)
            if (snap.analysis.series.asset, snap.analysis.series.product) != (
                request.terms.asset,
                request.terms.product,
            ):
                raise ResearchPlanError("research_plan_evidence_market_mismatch", 422)
            expected = (
                (int(now.timestamp() * 1000) - 90000) // snap.analysis.series.duration_ms
            ) * snap.analysis.series.duration_ms
            if snap.analysis.event_time_ms < expected:
                warnings.append(f"stale_price:{snap.analysis.series.timeframe}")
            prices.append(snap)
        if {snap.analysis.series.timeframe for snap in prices} != {"1d", "4h"}:
            raise ResearchPlanError("research_plan_daily_and_4h_required", 422)
        by_id = {p.snapshot_id: p for p in prices}
        if any(
            r.reference.snapshot_id not in by_id
            or by_id[r.reference.snapshot_id].analysis.input_hash != r.input_hash
            for r in references
        ):
            raise ResearchPlanError("research_plan_reference_input_changed", 422)
        for fid in request.evidence.fact_ids:
            row = await session.get(EventStore, fid)
            if row is None or row.event_type != EVENT_TYPE:
                raise ResearchPlanError("research_plan_fact_not_found", 422)
            record = _record(row)
            if max(record.recorded_at, record.fact.available_at, record.fact.event_time) > now:
                raise ResearchPlanError("research_plan_evidence_not_yet_known", 422)
            if record.fact.asset not in {request.terms.asset, "GLOBAL"}:
                raise ResearchPlanError("research_plan_fact_asset_mismatch", 422)
            facts.append(record)
        if not facts:
            warnings.append("no_auxiliary_facts_selected")
        expected_families = {"leverage", "onchain", "macro", "orderbook"}
        if request.terms.asset != "OKB":
            expected_families.add("etf")
        if request.terms.asset in {"ETH", "HYPE"}:
            expected_families.add("staking" if request.terms.asset == "ETH" else "supply")
        warnings.extend(
            f"not_frozen_family:{family}"
            for family in sorted(expected_families - {record.fact.family for record in facts})
        )
        keys = [snap.analysis.series.key for snap in prices]
        keys.extend(
            f"coinglass:{request.terms.asset}:{kind}" for kind in metrics_for(request.terms.asset)
        )
        if request.terms.asset in {"ETH", "HYPE"}:
            keys.append("validatorqueue" if request.terms.asset == "ETH" else "hyperliquid")
        sources = []
        repository = ResearchRepository(session)
        for key in keys:
            attempt = await repository.source_attempt_as_of(key, as_of=now, include_identity=True)
            if attempt is None:
                sources.append(FrozenSourceAvailability(source_key=key, status="not_observed"))
                continue
            try:
                state = FrozenSourceAvailability(
                    source_key=key,
                    attempt_id=attempt["attempt_id"],
                    status=attempt["status"],
                    checked_at=attempt["checked_at"],
                    error_code=attempt.get("error_code"),
                )
                if state.checked_at and state.checked_at > now:
                    raise ValueError("source_check_clock_in_future")
            except (ValueError, KeyError, TypeError):
                state = FrozenSourceAvailability(
                    source_key=key,
                    attempt_id=attempt["attempt_id"],
                    status="not_observed",
                    error_code="research_source_attempt_metadata_invalid",
                )
                warnings.append(f"invalid_source_status:{key}")
            sources.append(state)
        return FrozenPlanEvidence(
            prices=prices,
            facts=facts,
            warnings=warnings,
            captured_at=now,
            sources=sources,
            level_references=references,
            reading=reading,
        )

    async def get(self, revision_id, tenant_id):
        async with self.database.session_factory() as session:
            revision = await ResearchPlanRepository(session, tenant_id).revision(revision_id)
        if revision is None:
            raise ResearchPlanError("research_plan_revision_not_found", 404)
        return revision

    async def history(self, plan_id, tenant_id):
        async with self.database.session_factory() as session:
            records = await ResearchPlanRepository(session, tenant_id).history(plan_id)
        if not records:
            raise ResearchPlanError("research_plan_not_found", 404)
        return records

    async def list(self, *, tenant_id, asset, product, cursor=None, limit=20):
        if not 1 <= limit <= 50:
            raise ResearchPlanError("research_plan_limit_outside_1_50", 422)
        async with self.database.session_factory() as session:
            repo = ResearchPlanRepository(session, tenant_id)
            after = None
            if cursor:
                anchor = await repo.revision(cursor)
                if anchor is None:
                    raise ResearchPlanError("research_plan_cursor_invalid", 422)
                after = anchor.recorded_at, anchor.revision_id
            items = await repo.list_heads(
                asset=asset, product=product, cursor=after, limit=limit + 1
            )
        return ResearchPlanPage(
            items=items[:limit],
            next_cursor=(items[limit - 1].revision_id if len(items) > limit else None),
        )

    async def replay(self, revision_id, request, *, tenant_id):
        revision = await self.get(revision_id, tenant_id)
        now = self.clock()
        as_of = request.as_of or now
        if as_of > now or revision.recorded_at > as_of:
            raise ResearchPlanError("research_plan_replay_time_not_known", 422)
        async with self.database.session_factory() as session:
            next_revision = await ResearchPlanRepository(session, tenant_id).successor(revision)
            if request.price_snapshot_id:
                row = await session.get(EventStore, request.price_snapshot_id)
            else:
                terms = revision.request.terms
                series = ResearchSeries(asset=terms.asset, product=terms.product, timeframe="4h")
                row = await session.scalar(
                    select(EventStore)
                    .where(
                        EventStore.event_type == PRICE_EVENT,
                        EventStore.partition_key == f"research-price:{series.key}",
                        EventStore.ts_ingest <= as_of,
                    )
                    .order_by(EventStore.ts_ingest.desc(), EventStore.event_id.desc())
                    .limit(1)
                )
            if row is None or row.event_type != PRICE_EVENT:
                raise ResearchPlanError("research_plan_evaluation_snapshot_not_found", 404)
            snapshot = ResearchPriceSnapshot.model_validate(row.payload)
            if (
                max(_utc(row.ts_ingest), snapshot.published_at, snapshot.analysis.available_at)
                > as_of
            ):
                raise ResearchPlanError("research_plan_evaluation_not_known_at_as_of", 422)
        series = snapshot.analysis.series
        terms = revision.request.terms
        if (series.asset, series.product, series.timeframe) != (terms.asset, terms.product, "4h"):
            raise ResearchPlanError("research_plan_evaluation_market_mismatch", 422)
        async with self._replay_limit:
            try:
                history = await self.publications.history(snapshot)
                if history.series != series:
                    raise ValueError("archived_market_mismatch")
            except (OSError, ValueError) as exc:
                raise ResearchPlanError("research_plan_replay_archive_unavailable", 503) from exc
            return await asyncio.to_thread(
                replay_plan,
                revision,
                snapshot.snapshot_id,
                history,
                as_of,
                next_revision.recorded_at
                if next_revision and next_revision.recorded_at <= as_of
                else None,
            )
