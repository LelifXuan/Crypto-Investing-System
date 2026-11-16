"""Publish scoped liquidity facts and independent availability; reads never fetch."""

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from app.db.models.eventing import EventStore
from app.integrations.okx_liquidity import OKXLiquidityClient, unique_json
from app.integrations.okx_research import ResearchSourceError
from app.repositories.research_archive_lock import ResearchArchiveError
from app.repositories.research_liquidity import (
    captured_record,
    liquidity_publication,
    liquidity_records,
)
from app.repositories.research_repository import ResearchRepository, _utc
from app.schemas.research_liquidity import (
    LiquidityMarket,
    LiquiditySourceView,
    LiquidityVerification,
    ResearchLiquidityView,
)
from app.services.research_liquidity_parser import (
    PATHS,
    SPEC_PATH,
    input_bytes,
    liquidity_fact,
    parse_instrument,
    parse_liquidity,
)
from app.services.research_liquidity_persistence import persistence

logger = logging.getLogger("uvicorn.error")
KINDS = ("book", "trades")


class ResearchLiquidityService:
    def __init__(self, database, documents, client=None, *, clock=None):
        self.database, self.documents = database, documents
        self.client = client or OKXLiquidityClient(documents)
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._limit = asyncio.Semaphore(3)
        self._locks = {}

    def refresh(self, market, jobs):
        identity = {}

        async def run():
            sources = await self.sync(
                market,
                progress=lambda phase, percent: jobs.report(
                    identity["job_id"], phase=phase, progress=percent
                ),
            )
            if not any(source["status"] == "ready" for source in sources.values()):
                raise ResearchSourceError("okx_liquidity_all_sources_unavailable")
            return {"cache_key": f"research-liquidity:{market.instrument}", "sources": sources}

        receipt = jobs.enqueue(
            scope="research_liquidity",
            dedupe_key=f"research:liquidity:{market.instrument}",
            operation=run,
        )
        identity["job_id"] = receipt.job_id
        return receipt

    async def _failure(self, market, kind, error, documents=(), input_document=None):
        code = (
            str(error)
            if isinstance(error, (ResearchSourceError, ResearchArchiveError))
            else (
                "research_archive_unavailable"
                if isinstance(error, OSError)
                else "okx_liquidity_input_invalid"
            )
        )
        at = self.clock()
        result = {
            "status": "source_unavailable",
            "error_code": code,
            "checked_at": at.isoformat(),
            "fact_count": None,
            "documents": [doc.model_dump(mode="json") for doc in documents],
            "input_document": input_document,
            "market": market.model_dump(),
            "kind": kind,
        }
        async with self.database.writer_session() as session:
            await ResearchRepository(session).append_source_attempt(
                market.source_key(kind), result, at=at
            )
        logger.warning(
            "research liquidity unavailable instrument=%s kind=%s code=%s",
            market.instrument,
            kind,
            code,
        )
        return result

    async def sync(self, market, *, progress=None):
        lock = self._locks.setdefault(market.instrument, asyncio.Lock())
        async with lock, self._limit:
            if progress:
                progress("fetching", 10)
            try:
                specification, document = await self.client.specification(market)
            except (ResearchSourceError, ValueError, TypeError, KeyError, OSError) as exc:
                return {
                    kind: await self._failure(
                        market, kind, exc, getattr(exc, "liquidity_documents", ())
                    )
                    for kind in KINDS
                }
            results = {}
            for kind in KINDS:
                if progress:
                    progress("fetching", 30 if kind == "book" else 65)
                captured = None
                digest = None
                try:
                    captured = await self.client.collect(market, kind, specification, document)
                    data = captured.data
                    if data.kind != kind or data.instrument.market != market:
                        raise ValueError("liquidity_collected_market_mismatch")
                    digest = await asyncio.to_thread(self.documents.put, input_bytes(data))
                    fact = liquidity_fact(data, received_at=captured.available_at)
                    if digest != fact.metadata["input_document"]:
                        raise ValueError("liquidity_input_hash_mismatch")
                    at = self.clock()
                    if progress:
                        progress("persisting", 50 if kind == "book" else 85)
                    async with self.database.writer_session() as session:
                        repo = ResearchRepository(session)
                        record = await repo.append_fact(fact, recorded_at=at)
                        result = {
                            "status": "ready",
                            "checked_at": at.isoformat(),
                            "error_code": None,
                            "fact_count": 1,
                            "fact_ids": [record.fact_id],
                            "market": market.model_dump(),
                            "kind": kind,
                            "input_document": digest,
                            "parser_version": "okx-liquidity-v1",
                            "available_at": captured.available_at.isoformat(),
                            "documents": [
                                doc.model_dump(mode="json") for doc in captured.documents
                            ],
                        }
                        await repo.append_source_attempt(market.source_key(kind), result, at=at)
                    logger.info(
                        "research liquidity published instrument=%s kind=%s fact=%s",
                        market.instrument,
                        kind,
                        record.fact_id,
                    )
                    results[kind] = result
                except (ResearchSourceError, ValueError, TypeError, KeyError, OSError) as exc:
                    results[kind] = await self._failure(
                        market,
                        kind,
                        exc,
                        captured.documents if captured else getattr(exc, "liquidity_documents", ()),
                        digest,
                    )
            return results

    async def view(self, market, jobs, *, allow_refresh=True, as_of=None):
        now = self.clock()
        cutoff = as_of or now
        if cutoff.tzinfo is None or cutoff > now:
            raise ValueError("liquidity_cutoff_not_yet_known")
        views = []
        attempts = []
        recent = ()
        async with self.database.session_factory() as session:
            for kind in KINDS:
                record, attempt = await liquidity_publication(session, market, kind, as_of=cutoff)
                checked = datetime.fromisoformat(attempt["checked_at"]) if attempt else None
                failure = bool(attempt and attempt["status"] == "source_unavailable")
                ttl = timedelta(seconds=90 if kind == "book" else 300)
                stale = not record or cutoff - record.fact.event_time > ttl or failure
                views.append(
                    LiquiditySourceView(
                        kind=kind,
                        record=record,
                        status="stale"
                        if record and stale
                        else "ready"
                        if record
                        else "source_unavailable",
                        checked_at=checked,
                        error_code=attempt.get("error_code") if failure else None,
                        attempt_id=attempt["attempt_id"] if attempt else None,
                    )
                )
                attempts.append(attempt)
            recent = await liquidity_records(session, market, "book", as_of=cutoff, recent=True)
        job = None
        due = any(
            not attempt
            or cutoff - datetime.fromisoformat(attempt["checked_at"]) >= timedelta(seconds=60)
            for attempt in attempts
        )
        if allow_refresh and as_of is None and due:
            job = self.refresh(market, jobs)
            views = [
                view.model_copy(
                    update={"status": "stale_revalidating" if view.record else "building"}
                )
                for view in views
            ]
        sampled = await asyncio.to_thread(
            persistence, self.documents, market, views[0].record, recent, as_of=cutoff
        )
        return ResearchLiquidityView(
            asset=market.asset,
            product=market.product,
            instrument_id=market.instrument,
            as_of=cutoff,
            sources=views,
            persistence=sampled,
            refresh_job_id=job.job_id if job else None,
        )

    async def verify(self, attempt_id):
        async with self.database.session_factory() as session:
            row = await session.get(EventStore, attempt_id)
            if (
                row is None
                or row.event_type != "research.source_attempt.v1"
                or not row.source.startswith("okx-liquidity:")
                or _utc(row.ts_ingest) > self.clock()
            ):
                return None
            receipt = row.payload
            market = LiquidityMarket.model_validate(receipt["market"])
            kind = receipt["kind"]
            record = await captured_record(session, row, market, kind, self.clock())
        if receipt.get("status") != "ready" or len(receipt.get("documents", [])) != 2:
            raise ValueError("liquidity_attempt_not_replayable")
        documents = receipt["documents"]
        expected = [
            (SPEC_PATH, {"instType": market.product, "instId": market.instrument}),
            (
                PATHS[kind],
                {
                    "instId": market.instrument,
                    **({"sz": "400"} if kind == "book" else {"limit": "500"}),
                },
            ),
        ]
        payloads = []
        for doc, (path, parameters) in zip(documents, expected, strict=True):
            if doc["source_url"] != "https://www.okx.com" + path or doc["parameters"] != parameters:
                raise ValueError("liquidity_archive_request_mismatch")
            payload = unique_json(await asyncio.to_thread(self.documents.get, doc["body_sha256"]))
            if payload.get("code") != "0":
                raise ValueError("liquidity_archive_response_invalid")
            payloads.append(payload["data"])
        spec = parse_instrument(market, payloads[0])
        parsed = parse_liquidity(
            spec,
            kind,
            payloads[1],
            received_at=datetime.fromisoformat(documents[-1]["received_at"]),
            available_at=datetime.fromisoformat(receipt["available_at"]),
        )
        stored = await asyncio.to_thread(self.documents.get, receipt["input_document"])
        expected_fact = liquidity_fact(
            parsed, received_at=datetime.fromisoformat(receipt["available_at"])
        )
        matched = input_bytes(parsed) == stored and expected_fact.model_dump(
            exclude={"available_at"}
        ) == record.fact.model_dump(exclude={"available_at"})
        return LiquidityVerification(
            attempt_id=attempt_id,
            matched=matched,
            input_document=receipt["input_document"],
            referenced_documents=3,
        )
