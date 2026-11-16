"""Compact append-only attempt/batch/report/terminal journal on the existing EventStore."""

import hashlib

from sqlalchemy import func, select

from app.db.models.eventing import EventStore
from app.repositories.research_repository import _utc
from app.schemas.research_diagnostic_execution import (
    DiagnosticBatchReceipt,
    DiagnosticExecutionAttempt,
    DiagnosticExecutionTerminal,
    DiagnosticReportReceipt,
)

ATTEMPT_EVENT = "research.diagnostic_execution.v1"
BATCH_EVENT = "research.diagnostic_batch.v1"
REPORT_EVENT = "research.diagnostic_report.v1"
TERMINAL_EVENT = "research.diagnostic_execution_terminal.v1"
EVENTS = {
    ATTEMPT_EVENT: (DiagnosticExecutionAttempt, "execution_id", "registration_id"),
    BATCH_EVENT: (DiagnosticBatchReceipt, "batch_id", "execution_id"),
    REPORT_EVENT: (DiagnosticReportReceipt, "report_id", "execution_id"),
    TERMINAL_EVENT: (DiagnosticExecutionTerminal, "terminal_id", "execution_id"),
}


class DiagnosticExecutionRepository:
    def __init__(self, session, tenant_id):
        self.session, self.tenant_id = session, tenant_id
        self.source = (
            "research-diagnostic-executions:" + hashlib.sha256(tenant_id.encode()).hexdigest()
        )

    def _decode(self, row, event_type):
        if row is None or row.event_type != event_type or row.source != self.source:
            return None
        schema, identity, scope = EVENTS[event_type]
        value = schema.model_validate(row.payload)
        if (
            row.schema_version != 1
            or getattr(value, identity) != row.event_id
            or value.tenant_id != self.tenant_id
            or row.partition_key != f"{self.source}:{getattr(value, scope)}"
            or _utc(row.ts_event) != value.recorded_at
            or _utc(row.ts_ingest) != value.recorded_at
        ):
            raise ValueError("diagnostic_execution_journal_identity_invalid")
        return value

    async def record(self, identity, event_type, *, as_of=None):
        if event_type not in EVENTS:
            raise ValueError("diagnostic_execution_event_type_invalid")
        row = await self.session.get(EventStore, identity)
        if row is not None and as_of is not None and _utc(row.ts_ingest) > as_of:
            return None
        return self._decode(row, event_type)

    def _scope(self, event_type, identity, *, as_of=None):
        query = select(EventStore).where(
            EventStore.event_type == event_type,
            EventStore.source == self.source,
            EventStore.partition_key == f"{self.source}:{identity}",
        )
        if as_of is not None:
            query = query.where(EventStore.ts_ingest <= as_of)
        return query

    async def count(self, event_type, identity, *, as_of=None, maximum_number=None):
        query = self._scope(event_type, identity, as_of=as_of)
        if maximum_number is not None:
            query = query.where(
                EventStore.payload["execution_number"].as_integer() <= maximum_number
            )
        return await self.session.scalar(select(func.count()).select_from(query.subquery()))

    async def attempts(
        self, registration_id, *, as_of, limit=50, maximum_number=None, before_number=None
    ):
        query = (
            self._scope(ATTEMPT_EVENT, registration_id, as_of=as_of)
            .order_by(EventStore.payload["execution_number"].as_integer().desc())
            .limit(limit)
        )
        if maximum_number is not None:
            query = query.where(
                EventStore.payload["execution_number"].as_integer() <= maximum_number
            )
        if before_number is not None:
            query = query.where(EventStore.payload["execution_number"].as_integer() < before_number)
        return tuple(self._decode(row, ATTEMPT_EVENT) for row in await self.session.scalars(query))

    async def batches(self, execution_id, *, as_of):
        query = (
            self._scope(BATCH_EVENT, execution_id, as_of=as_of)
            .order_by(EventStore.payload["offset"].as_integer())
            .limit(50001)
        )
        values = tuple(self._decode(row, BATCH_EVENT) for row in await self.session.scalars(query))
        if len(values) > 50000:
            raise ValueError("diagnostic_batch_inventory_exceeds_budget")
        return values

    async def batch_at(self, execution_id, offset, *, as_of):
        query = (
            self._scope(BATCH_EVENT, execution_id, as_of=as_of)
            .where(
                EventStore.payload["offset"].as_integer() <= offset,
                EventStore.payload["offset"].as_integer()
                + EventStore.payload["candidate_count"].as_integer()
                > offset,
            )
            .limit(2)
        )
        values = tuple(self._decode(row, BATCH_EVENT) for row in await self.session.scalars(query))
        if len(values) > 1:
            raise ValueError("diagnostic_candidate_batches_overlap")
        return values[0] if values else None

    async def append(self, value, event_type):
        schema, identity, scope = EVENTS[event_type]
        if not isinstance(value, schema):
            raise ValueError("diagnostic_execution_record_type_mismatch")
        key = getattr(value, identity)
        old = await self.record(key, event_type)
        if old is not None:
            if old != value:
                raise ValueError("diagnostic_execution_immutable_record_conflict")
            return old
        self.session.add(
            EventStore(
                event_id=key,
                event_type=event_type,
                schema_version=1,
                source=self.source,
                partition_key=f"{self.source}:{getattr(value, scope)}",
                idempotency_key=key,
                ts_event=value.recorded_at,
                ts_ingest=value.recorded_at,
                payload=value.model_dump(mode="json"),
            )
        )
        await self.session.flush()
        return value
