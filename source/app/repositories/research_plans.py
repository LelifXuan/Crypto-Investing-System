"""Append-only plan revisions in EventStore; caller owns the writer transaction."""

import hashlib
from datetime import datetime

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.eventing import EventStore
from app.schemas.research_plan import ResearchPlanRevision

PLAN_EVENT = "research.plan_revision.v1"


def plan_source(tenant_id: str) -> str:
    return "research-plans:" + hashlib.sha256(tenant_id.encode()).hexdigest()


class ResearchPlanRepository:
    def __init__(self, session: AsyncSession, tenant_id: str):
        self.session, self.tenant_id = session, tenant_id
        self.source = plan_source(tenant_id)

    async def revision(self, revision_id: str) -> ResearchPlanRevision | None:
        row = await self.session.get(EventStore, revision_id)
        if row is None or row.event_type != PLAN_EVENT or row.source != self.source:
            return None
        revision = ResearchPlanRevision.model_validate(row.payload)
        return revision if revision.tenant_id == self.tenant_id else None

    async def head(self, plan_id: str) -> ResearchPlanRevision | None:
        row = await self.session.scalar(
            select(EventStore)
            .where(
                EventStore.event_type == PLAN_EVENT,
                EventStore.source == self.source,
                EventStore.partition_key == f"{self.source}:{plan_id}",
            )
            .order_by(EventStore.payload["revision_number"].as_integer().desc())
            .limit(1)
        )
        return ResearchPlanRevision.model_validate(row.payload) if row else None

    async def append(self, revision: ResearchPlanRevision) -> None:
        self.session.add(
            EventStore(
                event_id=revision.revision_id,
                event_type=PLAN_EVENT,
                schema_version=1,
                source=self.source,
                partition_key=f"{self.source}:{revision.plan_id}",
                idempotency_key=revision.revision_id,
                ts_event=revision.recorded_at,
                ts_ingest=revision.recorded_at,
                payload=revision.model_dump(mode="json"),
            )
        )
        await self.session.flush()

    async def history(self, plan_id: str, *, limit: int = 100):
        rows = (
            await self.session.scalars(
                select(EventStore)
                .where(
                    EventStore.event_type == PLAN_EVENT,
                    EventStore.source == self.source,
                    EventStore.partition_key == f"{self.source}:{plan_id}",
                )
                .order_by(EventStore.payload["revision_number"].as_integer().desc())
                .limit(limit)
            )
        ).all()
        return tuple(ResearchPlanRevision.model_validate(row.payload) for row in rows)

    async def successor(self, revision: ResearchPlanRevision):
        row = await self.session.scalar(
            select(EventStore)
            .where(
                EventStore.event_type == PLAN_EVENT,
                EventStore.source == self.source,
                EventStore.partition_key == f"{self.source}:{revision.plan_id}",
                EventStore.payload["revision_number"].as_integer() > revision.revision_number,
            )
            .order_by(EventStore.payload["revision_number"].as_integer())
            .limit(1)
        )
        return ResearchPlanRevision.model_validate(row.payload) if row else None

    async def list_heads(
        self, *, asset: str, product: str, cursor: tuple[datetime, str] | None, limit: int
    ):
        # Rank before filtering status/cursor: old revisions must never reappear
        # as current plans when a newer revision lies outside a page boundary.
        ranked = (
            select(
                EventStore.event_id,
                func.row_number()
                .over(
                    partition_by=EventStore.partition_key,
                    order_by=EventStore.payload["revision_number"].as_integer().desc(),
                )
                .label("rank"),
            )
            .where(EventStore.event_type == PLAN_EVENT, EventStore.source == self.source)
            .subquery()
        )
        query = (
            select(EventStore)
            .join(ranked, ranked.c.event_id == EventStore.event_id)
            .where(
                ranked.c.rank == 1,
                EventStore.payload["request"]["terms"]["asset"].as_string() == asset,
                EventStore.payload["request"]["terms"]["product"].as_string() == product,
            )
        )
        if cursor:
            at, event_id = cursor
            query = query.where(
                or_(
                    EventStore.ts_ingest < at,
                    and_(EventStore.ts_ingest == at, EventStore.event_id < event_id),
                )
            )
        rows = (
            await self.session.scalars(
                query.order_by(EventStore.ts_ingest.desc(), EventStore.event_id.desc()).limit(limit)
            )
        ).all()
        return tuple(ResearchPlanRevision.model_validate(row.payload) for row in rows)
