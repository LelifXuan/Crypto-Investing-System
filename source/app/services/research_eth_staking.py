"""Publish coherent ETH state stocks, preserving first-known facts and source LKG."""

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.db.models.eventing import EventStore
from app.integrations.eth_staking_parser import BASE, anchor, decode, state_facts
from app.integrations.eth_staking_public import ETHStakingClient, StakingSourceError
from app.repositories.research_archive_lock import ResearchArchiveError
from app.repositories.research_repository import ResearchRepository, _record, _utc, fact_identity
from app.schemas.research import ResearchHistory
from app.schemas.research_eth_staking import (
    ETHStakingView,
    StakingAttempt,
    StakingDocument,
    StakingVerification,
)

SOURCE = "publicnode:eth_state"
logger = logging.getLogger("uvicorn.error")


def query(cutoff):
    return select(EventStore).where(
        EventStore.event_type == "research.source_attempt.v1",
        EventStore.source == SOURCE,
        EventStore.ts_ingest <= cutoff,
        EventStore.ts_event <= cutoff,
    )


def attempt(row, cutoff):
    if (
        row.source != SOURCE
        or row.event_type != "research.source_attempt.v1"
        or _utc(row.ts_ingest) > cutoff
    ):
        raise ValueError("eth_staking_attempt_scope_invalid")
    result = StakingAttempt.model_validate(row.payload)
    if result.checked_at != _utc(row.ts_ingest) or result.checked_at != _utc(row.ts_event):
        raise ValueError("eth_staking_attempt_stored_clock_invalid")
    return result


def reparse(documents, store, observed_at):
    position = 0

    def get(path, parameters=None):
        nonlocal position
        for retry in range(3):
            if position >= len(documents):
                raise ValueError("eth_staking_capture_incomplete")
            doc = documents[position]
            position += 1
            if (
                doc.source_url != BASE + path
                or doc.parameters != (parameters or {})
                or doc.truncated
            ):
                raise ValueError("eth_staking_capture_scope_or_truncation_invalid")
            raw = store.get(doc.body_sha256)
            if len(raw) > 4 * 1024 * 1024:
                raise ValueError("eth_staking_capture_oversized")
            if doc.status_code == 200:
                return decode(raw)
            if doc.status_code not in {429, 500, 502, 503, 504} or retry == 2:
                raise ValueError("eth_staking_success_retry_sequence_invalid")
        raise ValueError("eth_staking_success_missing")

    genesis = get("/eth/v1/beacon/genesis")
    header = get("/eth/v1/beacon/headers/finalized")
    point = anchor(genesis, header, received_at=observed_at)
    path = "/eth/v1/beacon/states/" + point.state_root
    pending = get(path + "/pending_partial_withdrawals")
    validators = get(path + "/validators", {"status": "withdrawal_possible"})
    if position != len(documents):
        raise ValueError("eth_staking_capture_unexpected_documents")
    return state_facts(genesis, header, pending, validators, received_at=observed_at)


class ETHStakingService:
    def __init__(self, database, documents, *, client_factory=ETHStakingClient, clock=None):
        self.database, self.documents = database, documents
        self.client_factory = client_factory
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.lock = asyncio.Lock()

    def refresh(self, jobs):
        identity = {}

        async def run():
            result = await self.sync(
                progress=lambda phase, percent: jobs.report(
                    identity["id"], phase=phase, progress=percent
                )
            )
            if result["status"] != "ready":
                raise StakingSourceError(result["error_code"])
            return {"cache_key": SOURCE, "attempt_id": result["attempt_id"]}

        receipt = jobs.enqueue(scope="research_eth_staking", dedupe_key=SOURCE, operation=run)
        identity["id"] = receipt.job_id
        return receipt

    async def sync(self, *, progress=None):
        async with self.lock:
            docs, hashes = [], []

            async def observe(url, parameters, raw, status, received, truncated):
                if len(docs) >= 12:
                    raise StakingSourceError("eth_staking_capture_limit_exceeded")
                document = StakingDocument(
                    source_url=url,
                    parameters=parameters,
                    received_at=received,
                    status_code=status,
                    body_sha256="0" * 64,
                    truncated=truncated,
                )
                digest = await asyncio.to_thread(self.documents.put, raw)
                docs.append(document.model_copy(update={"body_sha256": digest}))

            try:
                if progress:
                    progress("fetching", 10)
                client = self.client_factory(clock=self.clock, observer=observe)
                parsed = await client.fetch()
                if len(parsed) != 2:
                    raise ValueError("eth_staking_source_metric_count_invalid")
                for fact, normalized in parsed:
                    digest = await asyncio.to_thread(self.documents.put, normalized)
                    if digest != fact.metadata["input_document"]:
                        raise ValueError("eth_staking_input_digest_mismatch")
                    hashes.append(digest)
                observed = client.observed_at
                # Check the captured request graph and all values before publishing.
                independently = await asyncio.to_thread(reparse, docs, self.documents, observed)
                if independently != parsed:
                    raise ValueError("eth_staking_capture_values_mismatch")
                if progress:
                    progress("persisting", 70)
                at = self.clock()
                async with self.database.writer_session() as session:
                    repo = ResearchRepository(session)
                    records = [await repo.append_fact(f, recorded_at=at) for f, _ in parsed]
                    payload = StakingAttempt(
                        status="ready",
                        checked_at=at,
                        observed_at=observed,
                        documents=docs,
                        archive_document_hashes=hashes,
                        fact_ids=[r.fact_id for r in records],
                    )
                    identity = await repo.append_source_attempt(
                        SOURCE, payload.model_dump(mode="json"), at=at
                    )
                logger.info("research eth staking published records=2 attempt=%s", identity)
                return {"status": "ready", "attempt_id": identity}
            except (ValueError, TypeError, KeyError, AttributeError, OSError) as exc:
                code = (
                    str(exc)
                    if isinstance(exc, (StakingSourceError, ResearchArchiveError))
                    else "eth_staking_source_or_archive_unavailable"
                )
                at = self.clock()
                payload = StakingAttempt(
                    status="source_unavailable",
                    checked_at=at,
                    error_code=code,
                    documents=docs,
                    archive_document_hashes=hashes,
                )
                async with self.database.writer_session() as session:
                    identity = await ResearchRepository(session).append_source_attempt(
                        SOURCE, payload.model_dump(mode="json"), at=at
                    )
                logger.warning("research eth staking unavailable code=%s", code)
                return {"status": "source_unavailable", "error_code": code, "attempt_id": identity}

    async def _records(self, session, row, cutoff):
        capture = attempt(row, cutoff)
        if capture.status != "ready":
            raise ValueError("eth_staking_attempt_not_successful")
        parsed = await asyncio.to_thread(
            reparse, capture.documents, self.documents, capture.observed_at
        )
        records = []
        for identity, digest, (expected, normalized) in zip(
            capture.fact_ids, capture.archive_document_hashes, parsed, strict=True
        ):
            if normalized != await asyncio.to_thread(self.documents.get, digest):
                raise ValueError("eth_staking_normalized_document_mismatch")
            stored = await session.get(EventStore, identity)
            if (
                stored is None
                or stored.event_type != "research.evidence.v1"
                or stored.source != "publicnode"
            ):
                raise ValueError("eth_staking_fact_missing")
            record = _record(stored)
            if (
                _utc(stored.ts_event) != expected.event_time
                or record.fact.available_at > capture.observed_at
                or identity != fact_identity(expected)
                or expected.model_dump(exclude={"available_at"})
                != record.fact.model_dump(exclude={"available_at"})
                or max(record.fact.available_at, record.recorded_at, record.fact.event_time)
                > capture.checked_at
            ):
                raise ValueError("eth_staking_fact_values_or_clock_invalid")
            records.append(record)
        return capture, tuple(records)

    async def view(self, asset, jobs, *, as_of=None, allow_refresh=True):
        now = ResearchHistory.aware_utc(self.clock())
        cutoff = ResearchHistory.aware_utc(as_of) if as_of else now
        if cutoff > now:
            raise ValueError("eth_staking_cutoff_not_known")
        if asset != "ETH":
            return ETHStakingView(asset=asset, as_of=cutoff, status="not_applicable")
        records, checked, published, identity, error = (), None, None, None, None
        async with self.database.session_factory() as session:
            latest = await session.scalar(
                query(cutoff).order_by(EventStore.ts_ingest.desc(), EventStore.event_id).limit(1)
            )
            if latest:
                checked = _utc(latest.ts_ingest)
                try:
                    error = attempt(latest, cutoff).error_code
                except (ValueError, TypeError, KeyError):
                    error = "eth_staking_latest_attempt_invalid"
            rows = await session.scalars(
                query(cutoff)
                .where(EventStore.payload["status"].as_string() == "ready")
                .order_by(EventStore.ts_ingest.desc(), EventStore.event_id)
                .limit(8)
            )
            for row in rows:
                try:
                    parsed, records = await self._records(session, row, cutoff)
                    published, identity = parsed.checked_at, row.event_id
                    break
                except (ValueError, TypeError, KeyError, AttributeError, OSError):
                    if latest and latest.event_id == row.event_id:
                        error = "eth_staking_latest_publication_invalid"
        stale = bool(
            error
            or not published
            or cutoff - published > timedelta(hours=1)
            or records
            and cutoff - records[0].fact.event_time > timedelta(hours=2)
        )
        due = not checked or cutoff - checked >= timedelta(minutes=15 if error else 60)
        job = self.refresh(jobs) if as_of is None and allow_refresh and due else None
        status = (
            ("stale_revalidating" if stale and job else "stale" if stale else "ready")
            if records
            else "building"
            if job
            else "source_unavailable"
        )
        return ETHStakingView(
            asset=asset,
            as_of=cutoff,
            status=status,
            records=records,
            checked_at=checked,
            published_at=published,
            publication_attempt_id=identity,
            error_code=error,
            refresh_job_id=job.job_id if job else None,
        )

    async def verify(self, identity):
        async with self.database.session_factory() as session:
            row = await session.get(EventStore, identity)
            if (
                row is None
                or row.source != SOURCE
                or row.event_type != "research.source_attempt.v1"
                or _utc(row.ts_ingest) > self.clock()
            ):
                return None
            capture, records = await self._records(session, row, self.clock())
        return StakingVerification(
            attempt_id=identity,
            matched=True,
            parsed_facts=len(records),
            referenced_documents=len(capture.documents) + len(capture.archive_document_hashes),
        )
