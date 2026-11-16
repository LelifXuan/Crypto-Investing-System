"""Bounded indexed publication reads for independent participation projections."""

from sqlalchemy import select

from app.db.models.eventing import EventStore


class ParticipationRepository:
    def __init__(self, session):
        self.session = session

    async def attempt(self, identity, *, as_of):
        return await self.session.scalar(
            select(EventStore).where(
                EventStore.event_id == identity,
                EventStore.event_type == "research.source_attempt.v1",
                EventStore.ts_ingest <= as_of,
                EventStore.ts_event <= as_of,
            )
        )

    async def candidates(self, *, asset, kind, as_of, explicit=None):
        if explicit:
            row = await self.attempt(explicit, as_of=as_of)
            return ([row] if row is not None else []), row
        groups = []
        heads = []
        # Prefer the dedicated independent publication once it exists. Legacy
        # joint captures are a declared fallback, not an interchangeable head.
        for key in (f"coinglass:{asset}:participation:{kind}", f"coinglass:{asset}:flow"):
            query = select(EventStore).where(
                EventStore.event_type == "research.source_attempt.v1",
                EventStore.partition_key == f"research:availability:{key}",
                EventStore.ts_ingest <= as_of,
                EventStore.ts_event <= as_of,
            )
            order = (EventStore.ts_ingest.desc(), EventStore.event_id)
            head = await self.session.scalar(query.order_by(*order).limit(1))
            if head is not None:
                heads.append(head)
            rows = await self.session.scalars(
                query.where(EventStore.payload["status"].as_string() == "ready")
                .order_by(*order)
                .limit(8)
            )
            groups.extend(rows.all())
        return groups, heads[0] if heads else None

    async def witnesses(self, identities, *, as_of):
        if not isinstance(identities, list) or not 1 <= len(identities) <= 1000:
            return []
        # Primary-key bounded candidates only. Missing earlier joint facts do
        # not erase valid raw-market coverage before a verified close witness.
        return list(
            (
                await self.session.scalars(
                    select(EventStore)
                    .where(
                        EventStore.event_id.in_(identities),
                        EventStore.event_type == "research.evidence.v1",
                        EventStore.ts_ingest <= as_of,
                        EventStore.ts_event <= as_of,
                    )
                    .order_by(
                        EventStore.ts_event.desc(), EventStore.ts_ingest.desc(), EventStore.event_id
                    )
                    .limit(2)
                )
            ).all()
        )
