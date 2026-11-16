"""Catalog is discoverable after reload, append-only and stable under same-clock writes."""

import asyncio
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, func, select
from test_research_experiment_registry import registry as registry
from test_research_experiment_registry import request
from test_research_strategy_sources import publications as publications

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints.research_experiment_catalog import make_experiment_catalog_router
from app.db.models.eventing import EventStore
from app.repositories.research_experiment_catalog import (
    CATALOG_EVENT,
    ResearchExperimentCatalogRepository,
)
from app.schemas.research_experiment_catalog import ExperimentCatalogSyncWrite
from app.services.research_archive_inventory import inventory_archive
from app.services.research_experiment_catalog import ResearchExperimentCatalogService
from app.services.research_experiments import ResearchExperimentError


async def registration(service):
    body = request().model_dump(mode="json")
    body["protocol"]["campaign_id"] = str(uuid4())
    return await service.register(type(request()).model_validate(body), tenant_id="a", actor_id="r")


def sync_request(**changes):
    return ExperimentCatalogSyncWrite.model_validate(
        dict(
            request_id=uuid4(),
            limit=1,
            reason="Index existing experiments without changing their original clock",
        )
        | changes
    )


async def count(service):
    async with service.database.session_factory() as session:
        return await session.scalar(select(func.count()).select_from(EventStore))


@pytest.fixture
async def catalog(registry):
    service, clock = registry
    return ResearchExperimentCatalogService(service.database, clock=service.clock), service, clock


async def test_new_registration_atomically_publishes_catalog_and_get_is_read_only(catalog):
    catalog, experiments, _ = catalog
    original = await registration(experiments)
    before = await count(catalog)
    page = await catalog.page(tenant_id="a")
    assert len(page.items) == page.total_indexed_registrations == 1
    item = page.items[0]
    assert item.registration_id == original.registration_id
    assert item.registration_recorded_at == item.indexed_at == original.recorded_at
    assert (
        item.protocol_hash == original.protocol_hash and page.unindexed_registrations_at_cutoff == 0
    )
    assert (await catalog.page(tenant_id="b")).items == ()
    assert await count(catalog) == before


async def test_same_clock_cross_campaign_pagination_pins_catalog_number(catalog):
    catalog, experiments, _ = catalog
    originals = [await registration(experiments) for _ in range(3)]
    page = await catalog.page(tenant_id="a", limit=2)
    assert [e.registration_id for e in page.items] == [
        r.registration_id for r in reversed(originals[1:])
    ]
    await registration(experiments)
    older = await catalog.page(
        tenant_id="a",
        limit=2,
        as_of=page.as_of,
        snapshot_id=page.snapshot_catalog_id,
        cursor=page.next_cursor,
    )
    assert older.total_indexed_registrations == 3 and older.next_cursor is None
    assert [e.registration_id for e in older.items] == [originals[0].registration_id]


async def test_catalog_failure_rolls_back_registration_and_index_together(catalog, monkeypatch):
    catalog, experiments, _ = catalog
    append = ResearchExperimentCatalogRepository.append

    async def fail(self, value, **kwargs):
        await append(self, value, **kwargs)
        raise RuntimeError("catalog flush failure")

    body = request()
    with monkeypatch.context() as patch:
        patch.setattr(ResearchExperimentCatalogRepository, "append", fail)
        with pytest.raises(RuntimeError, match="flush failure"):
            await experiments.register(body, tenant_id="a", actor_id="r")
    assert await count(catalog) == 0
    await experiments.register(body, tenant_id="a", actor_id="r")
    assert (await catalog.page(tenant_id="a")).total_indexed_registrations == 1


async def old_records(catalog, experiments):
    originals = [await registration(experiments) for _ in range(3)]
    async with catalog.database.writer_session() as session:
        # Fixture only: simulate a database created before catalog publication.
        await session.execute(delete(EventStore).where(EventStore.event_type == CATALOG_EVENT))
    return originals


async def test_explicit_bounded_adoption_preserves_clock_json_and_exact_retry(catalog):
    catalog, experiments, clock = catalog
    originals = await old_records(catalog, experiments)
    clock["now"] += timedelta(days=1)
    before = await count(catalog)
    page = await catalog.page(tenant_id="a")
    assert page.items == () and page.unindexed_registrations_at_cutoff == 3
    assert await count(catalog) == before
    body = sync_request()
    receipt = await catalog.sync(body, tenant_id="a", actor_id="r")
    assert len(receipt.registration_ids) == 1 and receipt.remaining_unindexed == 2
    await catalog.sync(sync_request(limit=100), tenant_id="a", actor_id="r")
    assert await catalog.sync(body, tenant_id="a", actor_id="r") == receipt
    page = await catalog.page(tenant_id="a")
    assert len(page.items) == 3 and page.unindexed_registrations_at_cutoff == 0
    assert all(e.indexed_at > e.registration_recorded_at for e in page.items)
    for record in originals:
        assert (await experiments.get(record.registration_id, tenant_id="a")).model_dump(
            mode="json"
        ) == record.model_dump(mode="json")
    with pytest.raises(ResearchExperimentError, match="idempotency_conflict"):
        await catalog.sync(
            sync_request(request_id=body.request_id, reason="Changed"), tenant_id="a", actor_id="r"
        )


async def test_concurrent_adoption_never_duplicates_registration(catalog):
    catalog, experiments, _ = catalog
    await old_records(catalog, experiments)
    body = sync_request(limit=2)
    receipts = await asyncio.gather(
        catalog.sync(body, tenant_id="a", actor_id="r"),
        catalog.sync(body, tenant_id="a", actor_id="r"),
    )
    assert receipts[0] == receipts[1]
    more = await asyncio.gather(
        *[catalog.sync(sync_request(limit=1), tenant_id="a", actor_id="r") for _ in range(2)]
    )
    assert sum(len(r.registration_ids) for r in more) == 1
    assert (await catalog.page(tenant_id="a")).total_indexed_registrations == 3


@pytest.mark.parametrize("limit", [0, 51, True])
async def test_catalog_limits_and_cursor_requirements(catalog, limit):
    catalog, experiments, _ = catalog
    await registration(experiments)
    with pytest.raises(ResearchExperimentError, match="limit_invalid"):
        await catalog.page(tenant_id="a", limit=limit)


async def test_catalog_retention_protects_adopted_records_and_its_parent_chain(
    catalog, publications
):
    catalog, experiments, _ = catalog
    await old_records(catalog, experiments)
    await catalog.sync(sync_request(limit=100), tenant_id="a", actor_id="r")
    async with catalog.database.session_factory() as session:
        path = Path(session.bind.url.database)
    audit = inventory_archive(path, publications.documents.root)
    assert not audit.issues, [(i.root_id, i.code) for i in audit.issues]
    async with catalog.database.writer_session() as session:
        row = await session.scalar(select(EventStore).where(EventStore.event_type == CATALOG_EVENT))
        row.schema_version = 2
    assert any(
        i.code == "invalid_reference_root"
        for i in inventory_archive(path, publications.documents.root).issues
    )


async def test_catalog_api_roles_and_source_registration_discovery(catalog):
    service, experiments, _ = catalog
    original = await registration(experiments)

    class Workbench:
        publications = SimpleNamespace(database=service.database)

    app = FastAPI()
    workbench = Workbench()
    app.include_router(
        make_experiment_catalog_router(lambda: workbench, service_factory=lambda _: service)
    )
    roles = {"value": ["viewer"]}
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="r", tenant_id="a", username="r", roles=roles["value"], is_active=True
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        reply = await client.get("/experiment-catalog")
        assert (
            reply.status_code == 200
            and reply.json()["items"][0]["registration_id"] == original.registration_id
        )
        body = sync_request().model_dump(mode="json")
        assert (await client.post("/experiment-catalog/sync", json=body)).status_code == 403
        roles["value"] = ["analyst"]
        assert (await client.post("/experiment-catalog/sync", json=body)).status_code == 201
        assert (
            await client.post("/experiment-catalog/sync", json=body | {"equity": "1"})
        ).status_code == 422
        assert (await client.get("/experiment-catalog", params={"limit": 51})).status_code == 422
    assert len(app.openapi()["paths"]) == 2


async def test_catalog_labels_must_match_immutable_registration(catalog):
    service, experiments, _ = catalog
    await registration(experiments)
    async with service.database.writer_session() as session:
        row = await session.scalar(select(EventStore).where(EventStore.event_type == CATALOG_EVENT))
        row.payload = row.payload | {"protocol_hash": "f" * 64}
    with pytest.raises(ValueError, match="registration_binding_invalid"):
        await service.page(tenant_id="a")


async def test_catalog_cursor_scope_and_sync_after_flush_failure(catalog, monkeypatch):
    service, experiments, _ = catalog
    await old_records(service, experiments)
    append = ResearchExperimentCatalogRepository.append

    async def fail(self, value, **kwargs):
        await append(self, value, **kwargs)
        if kwargs.get("kind") == "research.experiment_catalog_sync.v1":
            raise RuntimeError("sync receipt flush failure")

    body = sync_request(limit=2)
    with monkeypatch.context() as patch:
        patch.setattr(ResearchExperimentCatalogRepository, "append", fail)
        with pytest.raises(RuntimeError, match="flush failure"):
            await service.sync(body, tenant_id="a", actor_id="r")
    assert (await service.page(tenant_id="a")).total_indexed_registrations == 0
    await service.sync(body, tenant_id="a", actor_id="r")
    page = await service.page(tenant_id="a", limit=1)
    with pytest.raises(ResearchExperimentError, match="requires_cutoff_and_snapshot"):
        await service.page(tenant_id="a", cursor=page.next_cursor)
    with pytest.raises(ResearchExperimentError, match="snapshot_invalid"):
        await service.page(tenant_id="b", snapshot_id=page.snapshot_catalog_id)
