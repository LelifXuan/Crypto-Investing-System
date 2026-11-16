"""Retrieve outside the writer; publish immutable inputs and an atomic LKG head.

Request handlers read the head only. Refresh jobs call this service explicitly.
Research publications create no execution outbox events or trading permissions.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Callable

from app.core.db import DatabaseManager
from app.db.models.eventing import EventStore
from app.integrations.okx_research import (
    OKXResearchClient,
    OKXResearchRateLimit,
    ResearchSourceError,
)
from app.repositories.market_repository import MarketRepository
from app.repositories.research_archive_lock import ResearchArchiveError
from app.repositories.research_documents import ResearchDocumentStore
from app.repositories.research_repository import ResearchRepository
from app.schemas.research import ResearchHistory, ResearchSeries
from app.schemas.research_price import (
    ResearchPriceAnalysis,
    ResearchPriceSnapshot,
    ResearchSourceDocument,
)
from app.services.research_price import analyze_history
from app.services.research_snapshot_reader import publication, read_head

logger = logging.getLogger("uvicorn.error")
PRICE_EVENT = "research.price_snapshot.v1"


def price_cache_key(series: ResearchSeries) -> str:
    return f"research-price-v1:{series.key}"


def _utc(value: datetime) -> datetime:
    return (
        value.replace(tzinfo=timezone.utc)
        if value.tzinfo is None
        else value.astimezone(timezone.utc)
    )


class ResearchPublicationService:
    def __init__(self, database: DatabaseManager, documents: ResearchDocumentStore):
        self.database = database
        self.documents = documents
        self._semaphore = asyncio.Semaphore(3)
        self._rate_limit = OKXResearchRateLimit()
        self._series_locks: dict[str, asyncio.Lock] = {}

    async def read(self, series: ResearchSeries) -> tuple[ResearchPriceSnapshot | None, dict]:
        """No live retrieval, rebuilding, or writes on this path."""
        async with self.database.session_factory() as session:
            return await read_head(session, series, price_cache_key(series))

    async def snapshot(
        self, snapshot_id: str, *, as_of: datetime | None = None
    ) -> ResearchPriceSnapshot | None:
        async with self.database.session_factory() as session:
            row = await session.get(EventStore, snapshot_id)
            if row is None or row.event_type != PRICE_EVENT:
                return None
            snapshot = publication(row)
            if (
                as_of is not None
                and max(_utc(row.ts_ingest), snapshot.published_at, snapshot.analysis.available_at)
                > as_of
            ):
                return None
            return snapshot

    async def history(self, snapshot: ResearchPriceSnapshot) -> ResearchHistory:
        # JSON decoding, exact Decimal validation and the complete input hash
        # are CPU work too. Keep the whole verification off the event loop so
        # concurrent snapshot/status reads can still make progress.
        return await asyncio.to_thread(self._read_history, snapshot)

    def _read_history(self, snapshot: ResearchPriceSnapshot) -> ResearchHistory:
        content = self.documents.get(snapshot.history_document)

        def unique_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("research_archive_duplicate_key")
                result[key] = value
            return result

        decoded = json.loads(content, object_pairs_hook=unique_object)
        if not isinstance(decoded, dict):
            raise ValueError("research_archive_input_invalid")
        history = ResearchHistory.model_validate(
            {**decoded, "received_at": snapshot.analysis.available_at}
        )
        analysis = snapshot.analysis
        bars = [
            row
            for row in history.candles
            if analysis.first_open_ms <= row.ts_open <= analysis.last_open_ms
        ]
        if (
            history.series != analysis.series
            or history.source_url != analysis.source_url
            or any(
                not row.closed
                or row.ts_open + history.series.duration_ms
                > int(analysis.calculated_at.timestamp() * 1000)
                for row in history.candles
            )
            or len(bars) != analysis.closed_bars
        ):
            raise ValueError("research_archive_input_mismatch")
        identity = {
            "series": history.series.model_dump(),
            "formula_version": analysis.formula_version,
            "candles": [row.model_dump(mode="json") for row in bars],
        }
        digest = hashlib.sha256(
            json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        if digest != analysis.input_hash:
            raise ValueError("research_archive_input_mismatch")
        return history

    async def _archive_input(self, history, analysis) -> str:
        # The archive is the complete closed input, independent of retrieval
        # clocks. Re-fetching identical source rows can therefore restore a lost
        # object at its original hash without changing any historical fact.
        normalized = history.model_dump(mode="json", exclude={"received_at"})
        cutoff = int(analysis.calculated_at.timestamp() * 1000)
        normalized["candles"] = [
            row.model_dump(mode="json")
            for row in history.candles
            if row.closed and row.ts_open + history.series.duration_ms <= cutoff
        ]
        content = json.dumps(normalized, sort_keys=True, separators=(",", ":")).encode()
        return await asyncio.to_thread(self.documents.put, content)

    async def refresh(
        self,
        series: ResearchSeries,
        *,
        client: OKXResearchClient | None = None,
        progress: Callable[[str, int], None] | None = None,
    ) -> dict:
        lock = self._series_locks.setdefault(series.key, asyncio.Lock())
        async with lock, self._semaphore:
            source_documents = []

            async def archive_response(url, parameters, body, received_at):
                digest = await asyncio.to_thread(self.documents.put, body)
                source_documents.append(
                    ResearchSourceDocument(
                        source_url=url,
                        parameters=parameters,
                        received_at=received_at,
                        body_sha256=digest,
                    )
                )

            return await self._refresh(
                series,
                client or OKXResearchClient(observer=archive_response, rate_limit=self._rate_limit),
                progress,
                source_documents,
            )

    async def _refresh(self, series, client, progress, source_documents):
        digest = None

        def report(phase, percent):
            if progress:
                progress(phase, percent)

        try:
            report("reading_published", 5)
            previous, meta = await self.read(series)
            prior_history = None
            full_at = meta.get("last_full_refresh_at")
            due_full = not full_at or datetime.now(timezone.utc) - datetime.fromisoformat(
                full_at
            ) >= timedelta(days=1)
            if previous and not due_full:
                try:
                    prior_history = await self.history(previous)
                except ValueError:
                    logger.warning(
                        "research input unavailable; retrieving full history for %s", series.key
                    )
            report("retrieving_history", 15)
            fresh = await client.history(series, max_bars=300 if prior_history else 5000)
            if fresh.series != series:
                raise ResearchSourceError("research_series_identity_mismatch")
            if prior_history:
                # More than 300 bars offline: do not bridge an unobserved gap.
                if (
                    not fresh.candles
                    or fresh.candles[0].ts_open > prior_history.candles[-1].ts_open
                ):
                    fresh = await client.history(series, max_bars=5000)
                    prior_history = None
                else:
                    merged = {row.ts_open: row for row in prior_history.candles}
                    for row in fresh.candles:
                        old = merged.get(row.ts_open)
                        if old is None or row.closed or not old.closed:
                            merged[row.ts_open] = row
                    fresh = fresh.model_copy(
                        update={
                            "candles": tuple(merged[key] for key in sorted(merged)[-5000:]),
                            "exhausted": prior_history.exhausted,
                        }
                    )
            report("calculating_closed_bars", 65)
            analysis = ResearchPriceAnalysis.model_validate(analyze_history(fresh))
            now = datetime.now(timezone.utc)
            if previous and previous.analysis.input_hash == analysis.input_hash:
                try:
                    await asyncio.to_thread(self.documents.get, previous.history_document)
                except ValueError:
                    restored = await self._archive_input(fresh, analysis)
                    if restored != previous.history_document:
                        raise ResearchSourceError(
                            "research_archive_recovery_requires_original_input"
                        ) from None
                published = previous  # Preserve the first-known and publication clocks.
            else:
                # Archive exactly the closed input through the calculation time;
                # a forming candle is never frozen into a closed-bar snapshot.
                digest = await self._archive_input(fresh, analysis)
                identity = hashlib.sha256(
                    f"{series.key}:{analysis.input_hash}".encode()
                ).hexdigest()
                published = ResearchPriceSnapshot(
                    snapshot_id=f"research-price:{identity}",
                    published_at=now,
                    history_document=digest,
                    parent_snapshot_id=previous.snapshot_id if prior_history else None,
                    source_documents=tuple(source_documents),
                    analysis=analysis,
                )
            report("publishing_snapshot", 90)
            key = price_cache_key(series)
            result = {
                "status": "ready",
                "checked_at": now.isoformat(),
                "error_code": None,
                "snapshot_id": published.snapshot_id,
                "cache_key": key,
                "fact_count": analysis.closed_bars,
                "raw_document_hashes": [item.body_sha256 for item in source_documents],
            }
            async with self.database.writer_session() as session:
                existing = await session.get(EventStore, published.snapshot_id)
                if existing is None:
                    session.add(
                        EventStore(
                            event_id=published.snapshot_id,
                            event_type=PRICE_EVENT,
                            schema_version=1,
                            source="okx",
                            partition_key=f"research-price:{series.key}",
                            idempotency_key=published.snapshot_id,
                            ts_event=datetime.fromtimestamp(
                                analysis.event_time_ms / 1000, timezone.utc
                            ),
                            ts_ingest=published.published_at,
                            payload=published.model_dump(mode="json"),
                        )
                    )
                else:
                    # Reappearing input after a correction reuses its actual old
                    # publication, rather than inventing an identical new fact.
                    published = publication(existing, series=series)
                repository = MarketRepository(session)
                # The disposable head may itself be corrupt. Comparison and
                # change tracking use the validated immutable LKG read above.
                previous_id = previous.snapshot_id if previous else None
                result.update(
                    snapshot_id=published.snapshot_id,
                    previous_snapshot_id=previous_id,
                    comparison_contract="price-head-transition-v1",
                )
                attempt_id = await ResearchRepository(session).append_source_attempt(
                    series.key, result, at=datetime.now(timezone.utc)
                )
                prior_change = meta.get("change_attempt_id")
                change_id = (
                    attempt_id
                    if previous_id != published.snapshot_id or not prior_change
                    else prior_change
                )
                await repository.upsert_page_snapshot_cache(
                    cache_key=key,
                    page_type="research_price",
                    payload_json=published.model_dump(mode="json"),
                    status="ready",
                    cache_state="ready",
                    instrument_id=series.instrument,
                    timeframe=series.timeframe,
                    snapshot_at=published.published_at,
                    data_ts=datetime.fromtimestamp(analysis.event_time_ms / 1000, timezone.utc),
                    expires_at=now + timedelta(minutes=5),
                    source_updated_at=fresh.received_at,
                    source_version=analysis.formula_version,
                    meta_json={
                        "change_attempt_id": change_id,
                        "last_checked_at": now.isoformat(),
                        "last_full_refresh_at": now.isoformat()
                        if prior_history is None
                        else full_at,
                    },
                )
            logger.info(
                "research price published %s snapshot=%s bars=%d",
                series.key,
                published.snapshot_id,
                analysis.closed_bars,
            )
            report("published", 100)
            return result
        except (ResearchSourceError, ValueError, OSError) as exc:
            at = datetime.now(timezone.utc)
            code = (
                str(exc)
                if isinstance(exc, (ResearchSourceError, ResearchArchiveError))
                else "research_invalid_input_or_archive"
            )
            result = {
                "status": "source_unavailable",
                "error_code": code,
                "checked_at": at.isoformat(),
                "fact_count": None,
                "raw_document_hashes": [item.body_sha256 for item in source_documents],
                "input_document": digest,
            }
            async with self.database.writer_session() as session:
                await ResearchRepository(session).append_source_attempt(series.key, result, at=at)
            logger.warning("research price unavailable %s code=%s", series.key, code)
            # A failed job is distinct from a valid publication. No LKG update.
            raise ResearchSourceError(code) from exc
