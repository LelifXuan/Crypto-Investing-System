"""Append-only complete withdrawal windows with independent source LKG and cadence."""

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.db.models.eventing import EventStore
from app.integrations.eth_withdrawal_public import ETHWithdrawalClient, WithdrawalSourceError
from app.repositories.research_archive_lock import ResearchArchiveError
from app.repositories.research_repository import ResearchRepository, _record, _utc, fact_identity
from app.schemas.research import ResearchHistory
from app.schemas.research_eth_withdrawals import (
    ETHWithdrawalView,
    WithdrawalAttempt,
    WithdrawalVerification,
)
from app.services.research_eth_withdrawal_archive import WithdrawalCapture, reparse_withdrawals
from app.services.research_eth_withdrawal_projection import withdrawal_fact

SOURCE = "publicnode_blockscout:eth_withdrawals"
logger = logging.getLogger("uvicorn.error")


def target_window(cutoff):
    point = cutoff - timedelta(minutes=20)
    return point.replace(hour=(point.hour // 4) * 4, minute=0, second=0, microsecond=0)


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
        raise ValueError("eth_withdrawal_attempt_scope_invalid")
    parsed = WithdrawalAttempt.model_validate(row.payload)
    if parsed.checked_at != _utc(row.ts_ingest) or parsed.checked_at != _utc(row.ts_event):
        raise ValueError("eth_withdrawal_attempt_stored_clock_invalid")
    return parsed


class ETHWithdrawalService:
    def __init__(self, database, documents, *, client_factory=ETHWithdrawalClient, clock=None):
        self.database, self.documents = database, documents
        self.client_factory = client_factory
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.lock = asyncio.Lock()

    def _enqueue(self, jobs):
        identity = {}

        async def run():
            result = await self.sync(
                progress=lambda phase, percent: jobs.report(
                    identity["id"], phase=phase, progress=percent
                )
            )
            if result["status"] != "ready":
                raise WithdrawalSourceError(result["error_code"])
            return {"cache_key": SOURCE, "attempt_id": result["attempt_id"]}

        receipt = jobs.enqueue(scope="research_eth_withdrawals", dedupe_key=SOURCE, operation=run)
        identity["id"] = receipt.job_id
        return receipt

    async def _failed(self, capture, code, input_document):
        async with self.database.writer_session() as session:
            at = self.clock()
            payload = WithdrawalAttempt(
                status="source_unavailable",
                checked_at=at,
                error_code=code,
                archive_document_hashes=capture.hashes,
                input_document=input_document,
                packet_count=capture.packet_count,
                archived_packet_count=capture.archived_packet_count,
                received_bytes=capture.received_bytes,
            )
            identity = await ResearchRepository(session).append_source_attempt(
                SOURCE, payload.model_dump(mode="json"), at=at
            )
        logger.warning("research eth withdrawals unavailable code=%s attempt=%s", code, identity)
        return {"status": "source_unavailable", "error_code": code, "attempt_id": identity}

    async def sync(self, *, progress=None):
        async with self.lock:
            capture = WithdrawalCapture(self.documents)
            input_document, normalization_task = None, None
            try:
                if progress:
                    progress("fetching", 5)
                client = self.client_factory(clock=self.clock, observer=capture.observe)
                client.progress = progress
                result = await client.fetch()
                observed = ResearchHistory.aware_utc(client.observed_at)
                await capture.finish()
                fact, normalized = await asyncio.to_thread(withdrawal_fact, result, observed)
                normalization_task = asyncio.create_task(
                    asyncio.to_thread(self.documents.put, normalized)
                )
                input_document = await asyncio.shield(normalization_task)
                if input_document != fact.metadata["input_document"]:
                    raise ValueError("eth_withdrawal_input_digest_mismatch")
                candidate = WithdrawalAttempt(
                    status="ready",
                    checked_at=self.clock(),
                    observed_at=observed,
                    archive_document_hashes=capture.hashes,
                    input_document=input_document,
                    fact_ids=["pending-local-validation"],
                    packet_count=capture.packet_count,
                    archived_packet_count=capture.archived_packet_count,
                    received_bytes=capture.received_bytes,
                )
                if progress:
                    progress("verifying", 92)
                replay = await reparse_withdrawals(candidate, self.documents)
                expected = await asyncio.to_thread(withdrawal_fact, replay, observed)
                if expected != (fact, normalized):
                    raise ValueError("eth_withdrawal_capture_values_mismatch")
                if progress:
                    progress("persisting", 96)
                async with self.database.writer_session() as session:
                    at = self.clock()
                    repo = ResearchRepository(session)
                    record = await repo.append_fact(fact, recorded_at=at)
                    payload = candidate.model_copy(
                        update={"checked_at": at, "fact_ids": (record.fact_id,)}
                    )
                    identity = await repo.append_source_attempt(
                        SOURCE, payload.model_dump(mode="json"), at=at
                    )
                logger.info(
                    "research eth withdrawals published records=1 originals=%s packs=%s attempt=%s",
                    capture.packet_count,
                    len(capture.hashes),
                    identity,
                )
                return {"status": "ready", "attempt_id": identity}
            except asyncio.CancelledError:
                # Finish a disk operation already admitted before recording cancellation.
                try:
                    await asyncio.wait_for(capture.finish(), timeout=15)
                    if normalization_task:
                        input_document = await asyncio.wait_for(
                            asyncio.shield(normalization_task), timeout=15
                        )
                except (ValueError, OSError, TimeoutError):
                    logger.warning("research eth withdrawal cancellation archive incomplete")
                await self._failed(capture, "eth_withdrawal_cancelled", input_document)
                raise
            except (ValueError, TypeError, KeyError, AttributeError, OSError) as error:
                code = (
                    str(error)
                    if isinstance(error, (WithdrawalSourceError, ResearchArchiveError))
                    else "eth_withdrawal_source_or_archive_unavailable"
                )
                try:
                    await capture.finish()
                except (ValueError, OSError) as archive_error:
                    if isinstance(archive_error, ResearchArchiveError):
                        code = str(archive_error)
                return await self._failed(capture, code, input_document)

    async def _record(self, session, row, cutoff):
        capture = attempt(row, cutoff)
        if capture.status != "ready":
            raise ValueError("eth_withdrawal_attempt_not_successful")
        result = await reparse_withdrawals(capture, self.documents)
        expected, normalized = await asyncio.to_thread(withdrawal_fact, result, capture.observed_at)
        if normalized != await asyncio.to_thread(self.documents.get, capture.input_document):
            raise ValueError("eth_withdrawal_normalized_input_mismatch")
        stored = await session.get(EventStore, capture.fact_ids[0])
        if (
            stored is None
            or stored.event_type != "research.evidence.v1"
            or stored.source != "publicnode_blockscout"
        ):
            raise ValueError("eth_withdrawal_fact_missing")
        record = _record(stored)
        if (
            _utc(stored.ts_event) != expected.event_time
            or record.fact.available_at > capture.observed_at
            or record.fact_id != fact_identity(expected)
            or expected.model_dump(exclude={"available_at"})
            != record.fact.model_dump(exclude={"available_at"})
            or max(record.fact.available_at, record.recorded_at, record.fact.event_time)
            > capture.checked_at
        ):
            raise ValueError("eth_withdrawal_fact_values_or_clock_invalid")
        return capture, record

    async def view(self, asset, jobs, *, as_of=None, allow_refresh=True):
        now = ResearchHistory.aware_utc(self.clock())
        cutoff = ResearchHistory.aware_utc(as_of) if as_of else now
        if cutoff > now:
            raise ValueError("eth_withdrawal_cutoff_not_known")
        target = target_window(cutoff)
        if asset != "ETH":
            return ETHWithdrawalView(
                asset=asset, as_of=cutoff, target_window_end=target, status="not_applicable"
            )
        record, checked, published, identity, error = None, None, None, None, None
        async with self.database.session_factory() as session:
            latest = await session.scalar(
                query(cutoff).order_by(EventStore.ts_ingest.desc(), EventStore.event_id).limit(1)
            )
            if latest:
                checked = _utc(latest.ts_ingest)
                try:
                    error = attempt(latest, cutoff).error_code
                except (ValueError, TypeError, KeyError):
                    error = "eth_withdrawal_latest_attempt_invalid"
            rows = await session.scalars(
                query(cutoff)
                .where(EventStore.payload["status"].as_string() == "ready")
                .order_by(EventStore.ts_ingest.desc(), EventStore.event_id)
                .limit(8)
            )
            for row in rows:
                try:
                    parsed, record = await self._record(session, row, cutoff)
                    published, identity = parsed.checked_at, row.event_id
                    break
                except (ValueError, TypeError, KeyError, AttributeError, OSError):
                    if latest and latest.event_id == row.event_id:
                        error = "eth_withdrawal_latest_publication_invalid"
        current = bool(record and record.fact.event_time >= target and not error)
        # A new finalized window or a failed/lagging capture can retry after 15m.
        due = not current and (not checked or cutoff - checked >= timedelta(minutes=15))
        job = self._enqueue(jobs) if as_of is None and allow_refresh and due else None
        status = (
            ("ready" if current else "stale_revalidating" if job else "stale")
            if record
            else "building"
            if job
            else "source_unavailable"
        )
        return ETHWithdrawalView(
            asset=asset,
            as_of=cutoff,
            target_window_end=target,
            status=status,
            records=[record] if record else [],
            checked_at=checked,
            published_at=published,
            publication_attempt_id=identity,
            refresh_job_id=job.job_id if job else None,
            error_code=error
            or ("eth_withdrawal_finalized_window_pending" if record and not current else None),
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
            capture, _ = await self._record(session, row, self.clock())
        return WithdrawalVerification(
            attempt_id=identity,
            matched=True,
            parsed_facts=1,
            referenced_documents=len(capture.archive_document_hashes) + 1,
            original_responses=capture.packet_count,
        )
