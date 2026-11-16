"""Archive public transfers before publication; source IO never holds writer locks."""

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.db.models.eventing import EventStore
from app.integrations.coinmetrics_parser import CoinMetricsSourceError, row_fact
from app.integrations.coinmetrics_research import (
    BASE,
    FLOW_PATH,
    REFERENCE_PATH,
    CoinMetricsClient,
    parse_window,
    strict_json,
)
from app.repositories.research_archive_lock import ResearchArchiveError
from app.repositories.research_onchain import captured_records, published_onchain, source_key
from app.repositories.research_repository import ResearchRepository, _utc
from app.schemas.research import ResearchHistory
from app.schemas.research_onchain import (
    OnchainAttempt,
    OnchainDocument,
    OnchainVerification,
    ResearchOnchainView,
)

logger = logging.getLogger("uvicorn.error")


class ResearchOnchainService:
    def __init__(self, database, documents, *, client_factory=CoinMetricsClient, clock=None):
        self.database, self.documents = database, documents
        self.client_factory = client_factory
        self.clock = clock or (lambda: datetime.now(UTC))
        self._locks = {asset: asyncio.Lock() for asset in ("BTC", "ETH")}

    def refresh(self, asset, jobs):
        source_key(asset)
        identity = {}

        async def run():
            result = await self.sync(
                asset,
                progress=lambda phase, p: jobs.report(identity["id"], phase=phase, progress=p),
            )
            if result["status"] != "ready":
                raise CoinMetricsSourceError(result["error_code"])
            return {"cache_key": source_key(asset), "attempt_id": result["attempt_id"]}

        receipt = jobs.enqueue(
            scope="research_onchain", dedupe_key=f"research:onchain:{asset}", operation=run
        )
        identity["id"] = receipt.job_id
        return receipt

    async def sync(self, asset, *, progress=None):
        source_key(asset)
        async with self._locks[asset]:
            docs, hashes = [], []

            async def observe(path, parameters, response, received_at):
                if (
                    path not in {REFERENCE_PATH, FLOW_PATH}
                    or len(docs) >= 6
                    or response.url.host != "community-api.coinmetrics.io"
                    or response.url.path != path
                    or response.url.scheme != "https"
                    or dict(response.url.params) != {k: str(v) for k, v in parameters.items()}
                ):
                    raise CoinMetricsSourceError("onchain_capture_request_invalid")
                digest = await asyncio.to_thread(self.documents.put, response.content)
                docs.append(
                    OnchainDocument(
                        source_url=BASE + path,
                        parameters=parameters,
                        received_at=received_at,
                        status_code=response.status_code,
                        body_sha256=digest,
                    )
                )

            try:
                if progress:
                    progress("fetching", 10)
                client = self.client_factory(clock=self.clock, observer=observe)
                parsed = await client.flows(asset)
                if progress:
                    progress("persisting", 70)
                for fact, raw in parsed:
                    digest = await asyncio.to_thread(self.documents.put, raw)
                    if digest != fact.metadata["input_document"]:
                        raise ValueError("onchain_input_digest_mismatch")
                    hashes.append(digest)
                at = self.clock()
                async with self.database.writer_session() as session:
                    repo = ResearchRepository(session)
                    records = [await repo.append_fact(fact, recorded_at=at) for fact, _ in parsed]
                    payload = OnchainAttempt(
                        asset=asset,
                        status="ready",
                        checked_at=at,
                        documents=docs,
                        archive_document_hashes=hashes,
                        fact_ids=[r.fact_id for r in records],
                        fact_count=len(records),
                        omitted_reports=client.omitted_reports,
                    )
                    identity = await repo.append_source_attempt(
                        source_key(asset), payload.model_dump(mode="json"), at=at
                    )
                logger.info(
                    "research onchain published asset=%s records=%s attempt=%s",
                    asset,
                    len(records),
                    identity,
                )
                return {"status": "ready", "attempt_id": identity}
            except (ValueError, TypeError, KeyError, OSError) as exc:
                code = (
                    str(exc)
                    if isinstance(exc, (CoinMetricsSourceError, ResearchArchiveError))
                    else "onchain_input_or_archive_unavailable"
                )
                at = self.clock()
                payload = OnchainAttempt(
                    asset=asset,
                    status="source_unavailable",
                    checked_at=at,
                    error_code=code,
                    documents=docs,
                    archive_document_hashes=hashes,
                )
                async with self.database.writer_session() as session:
                    identity = await ResearchRepository(session).append_source_attempt(
                        source_key(asset), payload.model_dump(mode="json"), at=at
                    )
                logger.warning("research onchain unavailable asset=%s code=%s", asset, code)
                return {"status": "source_unavailable", "error_code": code, "attempt_id": identity}

    async def view(self, asset, jobs, *, as_of=None, allow_refresh=True):
        now = ResearchHistory.aware_utc(self.clock())
        cutoff = ResearchHistory.aware_utc(as_of) if as_of else now
        if cutoff > now:
            raise ValueError("onchain_cutoff_not_known")
        if asset not in {"BTC", "ETH"}:
            return ResearchOnchainView(
                asset=asset,
                as_of=cutoff,
                status="not_applicable",
                error_code="onchain_asset_not_supported",
            )
        async with self.database.session_factory() as session:
            records, identity, published, checked, error, gaps = await published_onchain(
                session,
                asset,
                as_of=cutoff,
                verify=lambda records: asyncio.to_thread(self._verify_records, records),
            )
        stale = bool(
            error
            or not published
            or cutoff - published > timedelta(hours=6)
            or records
            and cutoff - records[0].fact.event_time > timedelta(days=4)
        )
        due = not checked or cutoff - checked >= timedelta(seconds=60 if error else 21600)
        job = self.refresh(asset, jobs) if as_of is None and allow_refresh and due else None
        status = (
            ("stale_revalidating" if stale and job else "stale" if stale else "ready")
            if records
            else "building"
            if job
            else "source_unavailable"
        )
        return ResearchOnchainView(
            asset=asset,
            as_of=cutoff,
            status=status,
            records=records,
            omitted_reports=gaps,
            checked_at=checked,
            published_at=published,
            publication_attempt_id=identity,
            error_code=error,
            refresh_job_id=job.job_id if job else None,
        )

    def _verify_records(self, records):
        for record in records:
            fact = record.fact
            raw = self.documents.get(fact.metadata["input_document"])
            data = json.loads(raw, parse_float=Decimal)
            expected, normalized = row_fact(
                data["row"],
                {"data": list(data["reference"].values())},
                asset=fact.asset,
                received_at=fact.available_at,
            )
            if normalized != raw or expected.model_dump(
                exclude={"available_at"}
            ) != fact.model_dump(exclude={"available_at"}):
                raise ValueError("onchain_normalized_fact_mismatch")

    async def verify(self, identity):
        async with self.database.session_factory() as session:
            row = await session.get(EventStore, identity)
            if (
                row is None
                or row.event_type != "research.source_attempt.v1"
                or not row.source.startswith("coinmetrics:")
                or _utc(row.ts_ingest) > self.clock()
            ):
                return None
            records, attempt = await captured_records(
                session, row, row.payload["asset"], self.clock()
            )
        await asyncio.to_thread(self._verify_records, records)
        successful = [d for d in attempt.documents if d.status_code == 200]
        references = [d for d in successful if d.source_url == BASE + REFERENCE_PATH]
        flows = [d for d in successful if d.source_url == BASE + FLOW_PATH]
        if len(references) != 1 or len(flows) != 1:
            raise ValueError("onchain_raw_capture_invalid")
        metrics = "FlowInExNtv,FlowOutExNtv"
        for doc in attempt.documents:
            await asyncio.to_thread(self.documents.get, doc.body_sha256)
            if doc.source_url == BASE + REFERENCE_PATH:
                valid = doc.parameters == {"metrics": metrics}
            elif doc.source_url == BASE + FLOW_PATH:
                params = doc.parameters
                start = datetime.fromisoformat(params["start_time"]).date()
                end = datetime.fromisoformat(params["end_time"]).date()
                valid = (
                    set(params)
                    == {"assets", "metrics", "frequency", "start_time", "end_time", "page_size"}
                    and params["assets"] == attempt.asset.lower()
                    and params["metrics"] == metrics
                    and params["frequency"] == "1d"
                    and params["page_size"] == 9
                    and (end - start).days == 7
                    and 1 <= (doc.received_at.date() - end).days <= 2
                )
            else:
                valid = False
            if not valid:
                raise ValueError("onchain_archive_request_mismatch")
        reference = strict_json(
            await asyncio.to_thread(self.documents.get, references[0].body_sha256)
        )
        flow = strict_json(await asyncio.to_thread(self.documents.get, flows[0].body_sha256))
        if flow.get("next_page_url") or len(flow["data"]) != len(records) + len(
            attempt.omitted_reports
        ):
            raise ValueError("onchain_raw_window_mismatch")
        from app.schemas.research_onchain import OnchainReportGap

        parsed, gaps = parse_window(
            flow,
            reference,
            asset=attempt.asset,
            received_at=flows[0].received_at,
            days=8,
            requested_at=datetime.fromisoformat(flows[0].parameters["end_time"]).replace(tzinfo=UTC)
            + timedelta(days=1),
        )
        if tuple(OnchainReportGap.model_validate(g) for g in gaps) != attempt.omitted_reports:
            raise ValueError("onchain_raw_gap_mismatch")
        expected = {f.source_event_id: (f, raw) for f, raw in parsed}
        matched = len(expected) == len(records)
        for record in records:
            original, raw = expected[record.fact.source_event_id]
            matched &= original.model_dump(exclude={"available_at"}) == record.fact.model_dump(
                exclude={"available_at"}
            )
            matched &= raw == await asyncio.to_thread(
                self.documents.get, record.fact.metadata["input_document"]
            )
        return OnchainVerification(
            attempt_id=identity,
            matched=matched,
            parsed_facts=len(parsed),
            referenced_documents=len(attempt.documents) + len(records),
        )
