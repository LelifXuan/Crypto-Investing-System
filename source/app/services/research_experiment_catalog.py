"""Read-only discovery and explicit bounded adoption of older experiment records."""

from app.repositories.research_experiment_catalog import (
    SYNC_EVENT,
    ResearchExperimentCatalogRepository,
)
from app.schemas.research_experiment_catalog import (
    ExperimentCatalogPage,
    ExperimentCatalogSyncReceipt,
)
from app.schemas.research_strategy import strategy_identity, strategy_payload_hash
from app.services.research_experiments import ResearchExperimentError, ResearchExperimentService


class ResearchExperimentCatalogService:
    def __init__(self, database, *, clock=None):
        self.database = database
        self.experiments = ResearchExperimentService(database, clock=clock)

    async def page(self, *, tenant_id, as_of=None, limit=50, cursor=None, snapshot_id=None):
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ResearchExperimentError("experiment_catalog_limit_invalid")
        if cursor is not None and (as_of is None or snapshot_id is None):
            raise ResearchExperimentError("experiment_catalog_cursor_requires_cutoff_and_snapshot")
        at = self.experiments.cutoff(as_of)
        async with self.database.session_factory() as session:
            repo = ResearchExperimentCatalogRepository(session, tenant_id)
            if snapshot_id is not None:
                anchor = await repo.get(snapshot_id, as_of=at)
                if anchor is None:
                    raise ResearchExperimentError("experiment_catalog_snapshot_invalid")
            else:
                values = await repo.history(as_of=at, limit=1)
                anchor = values[0] if values else None
            maximum = anchor.catalog_number if anchor else 0
            position = await repo.get(cursor, as_of=at) if cursor else None
            if cursor and (position is None or position.catalog_number > maximum):
                raise ResearchExperimentError("experiment_catalog_cursor_invalid")
            values = await repo.history(
                as_of=at,
                maximum=maximum,
                before=position.catalog_number if position else None,
                limit=limit + 1,
            )
            total = await repo.count(as_of=at, maximum=maximum)
            pending = await repo.unindexed_count(as_of=at)
            await repo.validate_entries(values)
        items = values[:limit]
        return ExperimentCatalogPage(
            items=items,
            as_of=at,
            total_indexed_registrations=total,
            unindexed_registrations_at_cutoff=pending,
            snapshot_catalog_id=anchor.catalog_id if anchor else None,
            next_cursor=items[-1].catalog_id if len(values) > limit else None,
        )

    async def sync(self, request, *, tenant_id, actor_id):
        identity = "research-experiment-catalog-sync:" + strategy_identity(
            tenant_id, request.request_id
        )
        digest = strategy_payload_hash(request)
        async with self.database.writer_session() as session:
            repo = ResearchExperimentCatalogRepository(session, tenant_id)
            at = self.experiments.cutoff()
            old = await repo.get(identity, kind=SYNC_EVENT)
            if old is not None:
                if old.request_hash != digest:
                    raise ResearchExperimentError(
                        "experiment_catalog_sync_idempotency_conflict", 409
                    )
                if at < old.recorded_at:
                    raise ResearchExperimentError("experiment_catalog_sync_clock_regression", 409)
                return old
            registrations = await repo.unindexed(as_of=at, limit=request.limit)
            entries = [await repo.index_registration(record, at=at) for record in registrations]
            receipt = ExperimentCatalogSyncReceipt(
                sync_id=identity,
                tenant_id=tenant_id,
                actor_id=actor_id,
                recorded_at=at,
                request=request,
                request_hash=digest,
                catalog_ids=tuple(entry.catalog_id for entry in entries),
                registration_ids=tuple(entry.registration_id for entry in entries),
                remaining_unindexed=await repo.unindexed_count(as_of=at),
            )
            await repo.append(receipt, kind=SYNC_EVENT)
        return receipt
