"""Independent public macro publications; forecasts never become release facts."""

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta

from app.db.models.eventing import EventStore
from app.integrations.macro_public_parser import (
    RSS,
    MacroSourceError,
    forecasts,
    latest_statement,
    policy_fact,
)
from app.integrations.macro_public_research import MacroPublicClient
from app.repositories.research_archive_lock import ResearchArchiveError
from app.repositories.research_macro import (
    append_forecast,
    attempt_query,
    forecast_identity,
    forecast_record,
    parsed_attempt,
    source_key,
)
from app.repositories.research_repository import ResearchRepository, _record, _utc, fact_identity
from app.schemas.research import ResearchHistory
from app.schemas.research_macro import (
    FORECAST_URL,
    MacroSourceAttempt,
    MacroSourceDocument,
    MacroSourceView,
    MacroVerification,
    ResearchMacroView,
)

logger = logging.getLogger("uvicorn.error")
SOURCES = ("fed_policy", "ff_forecasts")


class ResearchMacroService:
    def __init__(self, database, documents, *, client_factory=MacroPublicClient, clock=None):
        self.database, self.documents = database, documents
        self.client_factory = client_factory
        self.clock = clock or (lambda: datetime.now(UTC))
        self._locks = {source: asyncio.Lock() for source in SOURCES}

    def refresh(self, source, jobs):
        source_key(source)
        identity = {}

        async def run():
            result = await self.sync(
                source,
                progress=lambda phase, p: jobs.report(identity["id"], phase=phase, progress=p),
            )
            if result["status"] != "ready":
                raise MacroSourceError(result["error_code"])
            return {"cache_key": source_key(source), "attempt_id": result["attempt_id"]}

        receipt = jobs.enqueue(scope="research_macro", dedupe_key=source_key(source), operation=run)
        identity["id"] = receipt.job_id
        return receipt

    async def sync(self, source, *, progress=None):
        source_key(source)
        async with self._locks[source]:
            documents, hashes = [], []

            async def observe(name, url, response, received):
                if name != source or len(documents) >= 6 or str(response.url) != url:
                    raise MacroSourceError("macro_public_capture_scope_invalid")
                digest = await asyncio.to_thread(self.documents.put, response.content)
                documents.append(
                    MacroSourceDocument(
                        source_url=url,
                        received_at=received,
                        status_code=response.status_code,
                        body_sha256=digest,
                    )
                )

            try:
                if progress:
                    progress("fetching", 10)
                client = self.client_factory(clock=self.clock, observer=observe)
                parsed = await client.fetch(source)
                for value, raw in parsed:
                    digest = await asyncio.to_thread(self.documents.put, raw)
                    expected = (
                        value.metadata["input_document"]
                        if source == "fed_policy"
                        else value.input_document
                    )
                    if digest != expected:
                        raise ValueError("macro_input_digest_mismatch")
                    hashes.append(digest)
                if progress:
                    progress("persisting", 70)
                at = self.clock()
                count = None
                if source == "ff_forecasts":
                    latest = next(d for d in reversed(documents) if d.status_code == 200)
                    body = await asyncio.to_thread(self.documents.get, latest.body_sha256)
                    count = len(json.loads(body))
                async with self.database.writer_session() as session:
                    repo = ResearchRepository(session)
                    facts, quotes = [], []
                    for value, _ in parsed:
                        if source == "fed_policy":
                            facts.append(await repo.append_fact(value, recorded_at=at))
                        else:
                            quotes.append(await append_forecast(session, value, recorded_at=at))
                    payload = MacroSourceAttempt(
                        source=source,
                        checked_at=at,
                        status="ready",
                        fact_ids=[r.fact_id for r in facts],
                        forecast_ids=[r.forecast_id for r in quotes],
                        archive_document_hashes=hashes,
                        documents=documents,
                        record_count=len(parsed),
                        reported_feed_rows=count,
                    )
                    identity = await repo.append_source_attempt(
                        source_key(source), payload.model_dump(mode="json"), at=at
                    )
                logger.info(
                    "research macro published source=%s records=%s attempt=%s",
                    source,
                    len(parsed),
                    identity,
                )
                return {"status": "ready", "attempt_id": identity}
            except (ValueError, TypeError, KeyError, OSError) as error:
                code = (
                    str(error)
                    if isinstance(error, (MacroSourceError, ResearchArchiveError))
                    else "macro_public_input_or_archive_unavailable"
                )
                at = self.clock()
                payload = MacroSourceAttempt(
                    source=source,
                    checked_at=at,
                    status="source_unavailable",
                    error_code=code,
                    documents=documents,
                    archive_document_hashes=hashes,
                )
                async with self.database.writer_session() as session:
                    identity = await ResearchRepository(session).append_source_attempt(
                        source_key(source), payload.model_dump(mode="json"), at=at
                    )
                logger.warning("research macro unavailable source=%s code=%s", source, code)
                return {"status": "source_unavailable", "error_code": code, "attempt_id": identity}

    def _archived_inputs(self, attempt):
        successful, bodies = [], {}
        for document in attempt.documents:
            body = self.documents.get(document.body_sha256)
            bodies[document.body_sha256] = body
            if document.status_code == 200:
                successful.append(document)
        if attempt.source == "ff_forecasts":
            if len(successful) != 1 or any(d.source_url != FORECAST_URL for d in attempt.documents):
                raise ValueError("macro_forecast_raw_capture_invalid")
            document = successful[0]
            raw = bodies[document.body_sha256]
            if len(json.loads(raw)) != attempt.reported_feed_rows:
                raise ValueError("macro_forecast_feed_count_invalid")
            return forecasts(raw, received_at=document.received_at)
        feed = [d for d in successful if d.source_url == RSS]
        if len(feed) != 1 or len(successful) != 2:
            raise ValueError("macro_policy_raw_capture_invalid")
        feed = feed[0]
        head = latest_statement(bodies[feed.body_sha256], received_at=feed.received_at)
        if any(d.source_url not in {RSS, head["url"]} for d in attempt.documents):
            raise ValueError("macro_policy_capture_url_invalid")
        documents = [d for d in successful if d.source_url == head["url"]]
        if len(documents) != 1 or documents[0].received_at < feed.received_at:
            raise ValueError("macro_policy_document_clock_or_url_invalid")
        document = documents[0]
        return [
            policy_fact(
                bodies[document.body_sha256].decode("utf-8"),
                head,
                received_at=document.received_at,
            )
        ]

    async def _read_attempt(self, session, row, source, cutoff):
        attempt = parsed_attempt(row, source, cutoff)
        if attempt.status != "ready":
            raise ValueError("macro_attempt_not_successful")
        parsed = await asyncio.to_thread(self._archived_inputs, attempt)
        if len(parsed) != attempt.record_count:
            raise ValueError("macro_record_count_invalid")
        facts, quotes = [], []
        ids = attempt.fact_ids + attempt.forecast_ids
        for identity, digest, (expected, normalized) in zip(
            ids, attempt.archive_document_hashes, parsed, strict=True
        ):
            raw = await asyncio.to_thread(self.documents.get, digest)
            if normalized != raw:
                raise ValueError("macro_normalized_document_mismatch")
            stored = await session.get(EventStore, identity)
            if stored is None:
                raise ValueError("macro_record_reference_missing")
            if source == "fed_policy":
                record = _record(stored)
                value = record.fact
                if stored.event_type != "research.evidence.v1" or identity != fact_identity(value):
                    raise ValueError("macro_fact_identity_invalid")
                facts.append(record)
                known = max(value.available_at, value.event_time, record.recorded_at)
            else:
                record = forecast_record(stored)
                value = record.forecast
                if identity != forecast_identity(expected):
                    raise ValueError("macro_forecast_identity_mismatch")
                quotes.append(record)
                known = max(value.available_at, record.recorded_at)
            if known > attempt.checked_at or expected.model_dump(
                exclude={"available_at"}
            ) != value.model_dump(exclude={"available_at"}):
                raise ValueError("macro_record_values_or_clock_mismatch")
        return attempt, tuple(facts), tuple(quotes)

    async def _source_view(self, session, source, cutoff, jobs, allow_refresh):
        query = attempt_query(source, cutoff)
        latest = await session.scalar(
            query.order_by(EventStore.ts_ingest.desc(), EventStore.event_id).limit(1)
        )
        checked, error = None, None
        if latest:
            checked = _utc(latest.ts_ingest)
            try:
                error = parsed_attempt(latest, source, cutoff).error_code
            except (ValueError, TypeError, KeyError):
                error = "macro_latest_attempt_invalid"
        successful = await session.scalars(
            query.where(EventStore.payload["status"].as_string() == "ready")
            .order_by(EventStore.ts_ingest.desc(), EventStore.event_id)
            .limit(8)
        )
        facts, quotes, published, identity, feed_rows = (), (), None, None, None
        for row in successful:
            try:
                attempt, facts, quotes = await self._read_attempt(session, row, source, cutoff)
                published, identity, feed_rows = (
                    attempt.checked_at,
                    row.event_id,
                    attempt.reported_feed_rows,
                )
                break
            except (ValueError, TypeError, KeyError, OSError):
                if latest and latest.event_id == row.event_id:
                    error = "macro_latest_publication_invalid"
        stale = bool(error or not published or cutoff - published > timedelta(hours=6))
        due = not checked or cutoff - checked >= timedelta(seconds=3600 if error else 21600)
        job = self.refresh(source, jobs) if allow_refresh and due else None
        status = (
            ("stale_revalidating" if stale and job else "stale" if stale else "ready")
            if published
            else "building"
            if job
            else "source_unavailable"
        )
        return MacroSourceView(
            source=source,
            status=status,
            facts=facts,
            forecasts=quotes,
            reported_feed_rows=feed_rows,
            checked_at=checked,
            published_at=published,
            publication_attempt_id=identity,
            error_code=error,
            refresh_job_id=job.job_id if job else None,
        )

    async def view(self, jobs, *, as_of=None, allow_refresh=True):
        now = ResearchHistory.aware_utc(self.clock())
        cutoff = ResearchHistory.aware_utc(as_of) if as_of else now
        if cutoff > now:
            raise ValueError("macro_cutoff_not_known")
        async with self.database.session_factory() as session:
            sources = [
                await self._source_view(
                    session, source, cutoff, jobs, allow_refresh and as_of is None
                )
                for source in SOURCES
            ]
        return ResearchMacroView(as_of=cutoff, sources=sources)

    async def verify(self, identity):
        async with self.database.session_factory() as session:
            row = await session.get(EventStore, identity)
            if (
                row is None
                or row.event_type != "research.source_attempt.v1"
                or row.source not in {source_key(source) for source in SOURCES}
                or _utc(row.ts_ingest) > self.clock()
            ):
                return None
            attempt, facts, quotes = await self._read_attempt(
                session, row, row.payload["source"], self.clock()
            )
        return MacroVerification(
            attempt_id=identity,
            matched=True,
            parsed_policy_facts=len(facts),
            parsed_forecasts=len(quotes),
            referenced_documents=len(attempt.documents) + len(facts) + len(quotes),
        )
