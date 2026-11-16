"""Append-only result journal; caller owns the full writer transaction."""

import hashlib

from sqlalchemy import func, select

from app.db.models.eventing import EventStore
from app.repositories.research_repository import _utc
from app.schemas.research_experiment_results import ExperimentEvaluationRecord

EVALUATION_EVENT = "research.experiment_evaluation.v1"


class ResearchExperimentResultRepository:
    def __init__(self, session, tenant_id):
        self.session, self.tenant_id = session, tenant_id
        self.source = (
            "research-experiment-results:" + hashlib.sha256(tenant_id.encode()).hexdigest()
        )

    def _decode(self, row):
        if row is None or row.event_type != EVALUATION_EVENT or row.source != self.source:
            return None
        value = ExperimentEvaluationRecord.model_validate(row.payload)
        if (
            row.schema_version != 1
            or row.event_id != value.evaluation_id
            or value.tenant_id != self.tenant_id
            or row.partition_key != f"{self.source}:{value.opportunity_id}"
            or _utc(row.ts_ingest) != value.recorded_at
            or _utc(row.ts_event) != value.recorded_at
        ):
            raise ValueError("experiment_evaluation_archive_identity_invalid")
        return value

    async def record(self, identity, *, as_of=None):
        row = await self.session.get(EventStore, identity)
        if row is not None and as_of is not None and _utc(row.ts_ingest) > as_of:
            return None
        return self._decode(row)

    def _scope(self, opportunity_id, *, as_of=None, maximum_number=None):
        query = select(EventStore).where(
            EventStore.event_type == EVALUATION_EVENT,
            EventStore.source == self.source,
            EventStore.partition_key == f"{self.source}:{opportunity_id}",
        )
        if as_of is not None:
            query = query.where(EventStore.ts_ingest <= as_of)
        if maximum_number is not None:
            query = query.where(
                EventStore.payload["evaluation_number"].as_integer() <= maximum_number
            )
        return query

    async def count(self, opportunity_id, *, as_of=None, maximum_number=None):
        return await self.session.scalar(
            select(func.count()).select_from(
                self._scope(opportunity_id, as_of=as_of, maximum_number=maximum_number).subquery()
            )
        )

    async def history(
        self, opportunity_id, *, as_of, limit=50, before_number=None, maximum_number=None
    ):
        query = self._scope(opportunity_id, as_of=as_of, maximum_number=maximum_number)
        if before_number is not None:
            query = query.where(
                EventStore.payload["evaluation_number"].as_integer() < before_number
            )
        rows = await self.session.scalars(
            query.order_by(EventStore.payload["evaluation_number"].as_integer().desc()).limit(limit)
        )
        return tuple(self._decode(row) for row in rows)

    async def append(self, record):
        self.session.add(
            EventStore(
                event_id=record.evaluation_id,
                event_type=EVALUATION_EVENT,
                schema_version=1,
                source=self.source,
                partition_key=f"{self.source}:{record.opportunity_id}",
                idempotency_key=record.evaluation_id,
                ts_event=record.recorded_at,
                ts_ingest=record.recorded_at,
                payload=record.model_dump(mode="json"),
            )
        )
        await self.session.flush()

    async def latest_for_registration(self, registration_id, *, as_of):
        ranked = (
            select(
                EventStore.event_id,
                func.row_number()
                .over(
                    partition_by=EventStore.partition_key,
                    order_by=EventStore.payload["evaluation_number"].as_integer().desc(),
                )
                .label("rank"),
            )
            .where(
                EventStore.source == self.source,
                EventStore.event_type == EVALUATION_EVENT,
                EventStore.ts_ingest <= as_of,
                EventStore.payload["registration_id"].as_string() == registration_id,
            )
            .subquery()
        )
        rows = await self.session.scalars(
            select(EventStore)
            .join(ranked, ranked.c.event_id == EventStore.event_id)
            .where(ranked.c.rank == 1)
            .limit(5001)
        )
        return tuple(self._decode(row) for row in rows)
