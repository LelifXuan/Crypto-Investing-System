"""Append curated independent forecasts; never backdate the system's knowledge."""

import asyncio
import hashlib
import json
from datetime import UTC, datetime

from sqlalchemy import select

from app.db.models.eventing import EventStore
from app.repositories.research_repository import _utc
from app.schemas.research import ResearchHistory
from app.schemas.research_macro_expectations import (
    CuratedMacroExpectation,
    MacroExpectationImport,
    MacroExpectationPage,
    MacroExpectationRecord,
)

EVENT = "research.macro_expectation.v1"


def expectation_identity(packet):
    value = packet.model_dump(mode="json", exclude={"observed_at"})
    value["measures"] = sorted(value["measures"], key=lambda m: m["metric"])
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return "research-forecast:" + hashlib.sha256(raw).hexdigest()


def normalized(packet, input_document, source_document):
    return CuratedMacroExpectation(
        **packet.model_dump(exclude={"schema_version", "source_text"}),
        input_document=input_document,
        source_document_sha256=source_document,
    )


class MacroExpectationService:
    def __init__(self, database, documents, *, clock=None):
        self.database, self.documents = database, documents
        self.clock = clock or (lambda: datetime.now(UTC))

    def cutoff(self, as_of):
        now = ResearchHistory.aware_utc(self.clock())
        value = ResearchHistory.aware_utc(as_of) if as_of is not None else now
        if value > now:
            raise ValueError("macro_expectation_future_cutoff")
        return value

    async def _record(self, row):
        forecast = CuratedMacroExpectation.model_validate(row.payload)
        raw, text = await asyncio.gather(
            asyncio.to_thread(self.documents.get, forecast.input_document),
            asyncio.to_thread(self.documents.get, forecast.source_document_sha256),
        )
        packet = MacroExpectationImport.model_validate_json(raw)
        if (
            row.event_type != EVENT
            or row.schema_version != 1
            or row.event_id != expectation_identity(packet)
            or row.idempotency_key != row.event_id
            or row.source != "macro_expectation." + packet.provider
            or row.partition_key != "research:macro-expectation:" + packet.release
            or _utc(row.ts_event) != packet.scheduled_at
            or text != packet.source_text.encode()
            or forecast
            != normalized(packet, forecast.input_document, forecast.source_document_sha256)
        ):
            raise ValueError("macro_expectation_archive_or_identity_invalid")
        return MacroExpectationRecord(
            forecast_id=row.event_id, recorded_at=_utc(row.ts_ingest), forecast=forecast
        )

    async def publish(self, value):
        packet = MacroExpectationImport.model_validate(
            value.model_dump(mode="json") if isinstance(value, MacroExpectationImport) else value
        )
        now = self.cutoff(None)
        if packet.observed_at > now:
            raise ValueError("macro_expectation_observation_in_future")
        identity = expectation_identity(packet)
        async with self.database.session_factory() as session:
            row = await session.get(EventStore, identity)
            if row is not None:
                return await self._record(row)
        input_document = await asyncio.to_thread(
            self.documents.put, packet.model_dump_json().encode()
        )
        source_document = await asyncio.to_thread(self.documents.put, packet.source_text.encode())
        forecast = normalized(packet, input_document, source_document)
        async with self.database.writer_session() as session:
            row = await session.get(EventStore, identity)
            if row is not None:
                return await self._record(row)
            row = EventStore(
                event_id=identity,
                event_type=EVENT,
                schema_version=1,
                source="macro_expectation." + packet.provider,
                partition_key="research:macro-expectation:" + packet.release,
                idempotency_key=identity,
                ts_event=packet.scheduled_at,
                ts_ingest=now,
                payload=forecast.model_dump(mode="json"),
            )
            session.add(row)
            await session.flush()
        return MacroExpectationRecord(forecast_id=identity, recorded_at=now, forecast=forecast)

    async def read(self, identity, *, as_of=None):
        cutoff = self.cutoff(as_of)
        async with self.database.session_factory() as session:
            row = await session.get(EventStore, identity)
            if row is None or row.event_type != EVENT or _utc(row.ts_ingest) > cutoff:
                return None
            return await self._record(row)

    async def page(self, release, *, month=None, as_of=None):
        from app.schemas.research_macro_import import reference_month

        cutoff = self.cutoff(as_of)
        if release not in {"cpi", "ppi"}:
            raise ValueError("macro_expectation_release_invalid")
        if month is not None:
            reference_month(month)
        query = select(EventStore).where(
            EventStore.event_type == EVENT,
            EventStore.partition_key == "research:macro-expectation:" + release,
            EventStore.ts_ingest <= cutoff,
        )
        if month is not None:
            query = query.where(EventStore.payload["reference_month"].as_string() == month)
        # Month first prevents a later import storm for an old period from
        # pushing the current period out of the bounded head selection window.
        query = query.order_by(
            EventStore.payload["reference_month"].as_string().desc(),
            EventStore.ts_ingest.desc(),
            EventStore.event_id,
        ).limit(33)
        records, unreadable = [], 0
        async with self.database.session_factory() as session:
            rows = list(await session.scalars(query))
            for row in rows[:32]:
                try:
                    record = await self._record(row)
                    if (
                        record.forecast.release != release
                        or month is not None
                        and record.forecast.reference_month != month
                    ):
                        raise ValueError("macro_expectation_scope_invalid")
                    records.append(record)
                except (ValueError, TypeError, KeyError, OSError):
                    unreadable += 1
        return MacroExpectationPage(
            as_of=cutoff,
            release=release,
            records=records,
            unreadable_records=unreadable,
            scan_limited=len(rows) > 32,
        )
