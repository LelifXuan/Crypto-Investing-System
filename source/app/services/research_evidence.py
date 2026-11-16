from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from app.core.db import DatabaseManager
from app.db.models.eventing import EventStore
from app.integrations.okx_research import ResearchSourceError
from app.integrations.research_public import ResearchPublicClient
from app.repositories.research_archive_lock import ResearchArchiveError
from app.repositories.research_documents import ResearchDocumentStore
from app.repositories.research_repository import ResearchRepository, _utc
from app.schemas.research import EvidenceFact, EvidenceRecord, ResearchEvidenceView, ResearchHistory
from app.schemas.research_public import PublicSourceAttempt
from app.services.refresh_jobs import RefreshJobService
from app.services.research_public_archive import (
    PublicEvidenceCapture,
    encoded_facts,
    verify_public_attempt,
)
from app.services.research_supply_schedule import published_schedule

logger = logging.getLogger("uvicorn.error")
PUBLIC_SOURCES = {"ETH": "validatorqueue", "HYPE": "hyperliquid"}
PUBLIC_TTLS = {"ETH": timedelta(hours=6), "HYPE": timedelta(minutes=15)}


class ResearchEvidenceService:
    def __init__(
        self,
        database: DatabaseManager,
        documents: ResearchDocumentStore | None = None,
        *,
        clock=None,
    ):
        self.database = database
        self.documents = documents
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    async def append(self, facts: list[EvidenceFact]) -> list[EvidenceRecord]:
        # All external retrieval and parsing happens before acquiring this
        # gate. It covers inserts + flush + commit/rollback, not just methods.
        recorded_at = self.clock()
        async with self.database.writer_session() as session:
            repository = ResearchRepository(session)
            return [await repository.append_fact(fact, recorded_at=recorded_at) for fact in facts]

    async def as_of(self, *, asset: str, family: str, as_of: datetime) -> list[EvidenceRecord]:
        async with self.database.session_factory() as session:
            return await ResearchRepository(session).facts_as_of(
                asset=asset, family=family, as_of=as_of
            )

    async def view(
        self, asset: str, jobs: RefreshJobService, *, allow_refresh: bool = True, as_of=None
    ) -> ResearchEvidenceView:
        actual_now = ResearchHistory.aware_utc(self.clock())
        now = ResearchHistory.aware_utc(as_of) if as_of is not None else actual_now
        if now > actual_now:
            raise ValueError("research_public_cutoff_not_known")
        if asset not in {"BTC", "ETH", "HYPE", "OKB"}:
            raise ValueError("unsupported_research_asset")
        source = {"ETH": "validatorqueue", "HYPE": "hyperliquid"}.get(asset)
        family = {"ETH": "staking", "HYPE": "supply"}.get(asset, "onchain")
        if source is None:
            return ResearchEvidenceView(
                asset=asset,
                family=family,
                source=None,
                status="source_unavailable",
                source_error_code="research_source_not_configured",
            )
        metrics = (
            ("validator_queue_eth",)
            if asset == "ETH"
            else ("assistance_fund_burned_stock", "assistance_buyback_gross")
        )
        async with self.database.session_factory() as session:
            repository = ResearchRepository(session)
            records = await repository.latest_metrics(
                asset=asset, source=source, metrics=metrics, as_of=now
            )
            attempt = await repository.source_attempt_as_of(
                source, as_of=now, include_identity=True
            )
            schedule = await published_schedule(session, as_of=now) if asset == "HYPE" else None
        checked = datetime.fromisoformat(attempt["checked_at"]) if attempt else None
        failed = bool(attempt and attempt.get("status") == "source_unavailable")
        ttl = PUBLIC_TTLS[asset]
        stale = not checked or now - checked >= ttl or failed
        backoff = failed and checked and now - checked < timedelta(seconds=60)
        job = None
        if (not records or stale) and not backoff and allow_refresh and as_of is None:
            job = self.refresh(jobs, asset=asset)
        status = "ready"
        if not records:
            status = "building" if job else "source_unavailable"
        elif stale:
            status = "stale_revalidating" if job else "stale"
        return ResearchEvidenceView(
            asset=asset,
            family=family,
            source=source,
            status=status,
            records=records,
            checked_at=checked,
            source_error_code=attempt.get("error_code") if failed else None,
            refresh_job_id=job.job_id if job else None,
            source_attempt_id=attempt["attempt_id"] if attempt else None,
            supply_schedule=schedule,
        )

    def refresh(self, jobs: RefreshJobService, *, asset: str):
        if asset not in PUBLIC_SOURCES:
            raise ValueError("unsupported_public_research_asset")
        return jobs.enqueue(
            scope="research_public",
            dedupe_key=f"research:public:{PUBLIC_SOURCES[asset]}",
            operation=lambda: self.sync_public(asset=asset),
        )

    async def source_attempt(self, attempt_id: str):
        async with self.database.session_factory() as session:
            row = await session.get(EventStore, attempt_id)
            if (
                row is None
                or row.event_type != "research.source_attempt.v1"
                or row.source not in PUBLIC_SOURCES.values()
                or _utc(row.ts_ingest) > self.clock()
            ):
                return None
            payload = row.payload
            return PublicSourceAttempt(
                attempt_id=row.event_id,
                source=row.source,
                recorded_at=_utc(row.ts_ingest),
                **{
                    key: value
                    for key, value in payload.items()
                    if key in PublicSourceAttempt.model_fields
                    and key not in {"attempt_id", "source", "recorded_at"}
                },
            )

    async def verify_attempt(self, attempt):
        if self.documents is None:
            raise ValueError("research_public_archive_not_configured")
        return await asyncio.to_thread(verify_public_attempt, attempt, self.documents)

    async def sync_public(
        self, client: ResearchPublicClient | None = None, *, asset: str | None = None
    ) -> dict:
        if asset is not None and asset not in PUBLIC_SOURCES:
            raise ValueError("unsupported_public_research_asset")
        client = client or ResearchPublicClient()
        now = self.clock()

        async def sync_one(target_asset, source):
            parameters = (
                {"days": 90}
                if target_asset == "ETH"
                else {
                    "start_ms": int((now - timedelta(days=1)).timestamp() * 1000),
                    "end_ms": int(now.timestamp() * 1000),
                }
            )
            capture = PublicEvidenceCapture(source, self.documents, parameters)
            input_document = None
            try:
                if self.documents is None:
                    raise ResearchSourceError("research_public_archive_not_configured")
                facts = await (
                    client.staking_queue(**parameters, observer=capture.observe)
                    if target_asset == "ETH"
                    else client.assistance_fund(**parameters, observer=capture.observe)
                )
                allowed_metrics = (
                    {"validator_queue_eth"}
                    if target_asset == "ETH"
                    else {"assistance_fund_burned_stock", "assistance_buyback_gross"}
                )
                if (
                    not facts
                    or any(
                        f.asset != target_asset
                        or f.source != source
                        or f.metric not in allowed_metrics
                        or f.family != ("staking" if target_asset == "ETH" else "supply")
                        for f in facts
                    )
                    or len(capture.documents) != (1 if target_asset == "ETH" else 3)
                ):
                    raise ResearchSourceError("research_public_fact_scope_invalid")
                input_document = await asyncio.to_thread(self.documents.put, encoded_facts(facts))
                at = self.clock()
                async with self.database.writer_session() as session:
                    repository = ResearchRepository(session)
                    ids = [
                        (await repository.append_fact(fact, recorded_at=at)).fact_id
                        for fact in facts
                    ]
                    result = {
                        "status": "ready",
                        "fact_count": len(facts),
                        "checked_at": at.isoformat(),
                        "error_code": None,
                        **capture.metadata(),
                        "input_document": input_document,
                        "fact_ids": ids,
                    }
                    await repository.append_source_attempt(source, result, at=at)
                logger.info("research source %s published %d observations", source, len(facts))
                return source, result
            except (ResearchSourceError, ValueError, KeyError, TypeError, OSError) as exc:
                # Availability is a separate append-only event; a failed read
                # does not overwrite or delete any last-known-good observation.
                at = self.clock()
                result = {
                    "status": "source_unavailable",
                    "fact_count": None,
                    "checked_at": at.isoformat(),
                    "error_code": str(exc)
                    if isinstance(exc, ResearchArchiveError)
                    else "research_public_archive_unavailable"
                    if isinstance(exc, OSError)
                    else str(exc)[:200],
                    **capture.metadata(),
                    "input_document": input_document,
                }
                async with self.database.writer_session() as session:
                    await ResearchRepository(session).append_source_attempt(source, result, at=at)
                logger.warning("research source %s unavailable: %s", source, result["error_code"])
                return source, result

        # Network/parse outside the writer; independent families survive each
        # other's failure. Source freshness and decision use remain separate.
        targets = {asset: PUBLIC_SOURCES[asset]} if asset else PUBLIC_SOURCES
        results = await asyncio.gather(*(sync_one(a, source) for a, source in targets.items()))
        return dict(results)
