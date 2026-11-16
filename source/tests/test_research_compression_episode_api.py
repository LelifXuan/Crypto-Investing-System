"""Append-only/idempotent writes, full SQLite writer boundary, reads and tenant gates."""

import asyncio
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession
from test_research_compression_episode import follow, formation_case
from test_research_publication import publisher as publisher
from test_research_temporal import counts, publish
from test_research_workbench_api import api as api

from app.api.dependencies import CurrentUser, get_current_user
from app.repositories.research_compression_episodes import CompressionEpisodeRepository
from app.schemas.research_compression_episode import CompressionEpisodeTerms
from app.services.research_archive_inventory import inventory_archive
from app.services.research_compression_episode_reader import (
    CompressionEpisodeError,
    CompressionEpisodeService,
)


async def archived(pub, **kwargs):
    original, s, h = formation_case(**kwargs)
    snapshot, history = await publish(
        pub,
        h.received_at - timedelta(seconds=1),
        timeframe=h.series.timeframe,
        asset=h.series.asset,
        product=h.series.product,
        bars=h.candles,
        seen=h.received_at,
    )
    request = original.request.model_copy(
        update={"snapshot_id": snapshot.snapshot_id, "as_of": snapshot.published_at}
    )
    return request, snapshot, history


async def test_concurrent_idempotent_receipt_and_retry_do_not_extend_expiry(publisher):
    request, source, history = await archived(publisher)
    clock = [history.received_at + timedelta(minutes=1)]
    service = CompressionEpisodeService(publisher, clock=lambda: clock[0])
    before = await counts(publisher)
    results = await asyncio.gather(
        *(service.write(request, tenant_id="local", actor_id=f"actor-{i}") for i in range(6))
    )
    assert sum(r.created for r in results) == 1
    assert len({r.episode.episode_id for r in results}) == 1
    first = results[0].episode
    assert all(r.episode == first for r in results)
    clock[0] += timedelta(days=3)
    retried = await service.write(
        request.model_copy(update={"as_of": clock[0]}), tenant_id="local", actor_id="later"
    )
    assert not retried.created and retried.episode == first
    after = await counts(publisher)
    assert after == (before[0] + 1, before[1])
    # Existing acknowledgements survive a lost archive, but new replay must
    # fail visibly rather than manufacture an observation from the stored box.
    publisher.documents._path(source.history_document).unlink()
    assert (await service.write(request, tenant_id="local", actor_id="later")).episode == first
    with pytest.raises(CompressionEpisodeError, match="projection_unavailable"):
        await service.evolve(
            first.episode_id,
            tenant_id="local",
            as_of=clock[0],
            current_snapshot_id=source.snapshot_id,
        )


async def test_write_lock_covers_flush_commit_and_rollback_then_new_session_recovers(
    publisher, monkeypatch
):
    request, _, h = await archived(publisher)
    service = CompressionEpisodeService(
        publisher, clock=lambda: h.received_at + timedelta(minutes=1)
    )
    baseline = await counts(publisher)
    original_append = CompressionEpisodeRepository.append

    async def failing(repo, value):
        assert publisher.database._writer_owner is asyncio.current_task()
        await original_append(repo, value)
        assert publisher.database._write_lock.locked()
        raise OperationalError("injected failure", {}, Exception("after flush"))

    monkeypatch.setattr(CompressionEpisodeRepository, "append", failing)
    with pytest.raises(OperationalError):
        await service.write(request, tenant_id="local", actor_id="actor")
    assert await counts(publisher) == baseline
    assert not publisher.database._write_lock.locked() and publisher.database._writer_owner is None
    monkeypatch.setattr(CompressionEpisodeRepository, "append", original_append)
    original_commit = AsyncSession.commit
    commits = []

    async def checked_commit(session):
        assert publisher.database._write_lock.locked()
        assert publisher.database._writer_owner is asyncio.current_task()
        commits.append(True)
        return await original_commit(session)

    monkeypatch.setattr(AsyncSession, "commit", checked_commit)
    assert (await service.write(request, tenant_id="local", actor_id="actor")).created
    assert commits == [True] and await counts(publisher) == (baseline[0] + 1, baseline[1])


@pytest.mark.parametrize("asset", ["BTC", "ETH", "HYPE", "OKB"])
@pytest.mark.parametrize("product", ["SPOT", "SWAP"])
async def test_scope_bound_archive_replay_and_all_gets_write_zero(publisher, asset, product):
    request, source, h = await archived(publisher, asset=asset, product=product, timeframe="4h")
    clock = [h.received_at + timedelta(minutes=1)]
    service = CompressionEpisodeService(publisher, clock=lambda: clock[0])
    episode = (await service.write(request, tenant_id="local", actor_id="actor")).episode
    _, new = follow(episode, h, ["111", "112", {"close": "111", "low": "110.1", "high": "112"}])
    current, _ = await publish(
        publisher,
        new.received_at - timedelta(seconds=1),
        timeframe="4h",
        asset=asset,
        product=product,
        bars=new.candles,
        seen=new.received_at,
        parent=source.snapshot_id,
    )
    clock[0] = new.received_at + timedelta(seconds=1)
    before = await counts(publisher)
    result = await service.evolve(
        episode.episode_id,
        tenant_id="local",
        as_of=clock[0],
        current_snapshot_id=current.snapshot_id,
    )
    assert result.status == "ready" and result.observed_state == "outside_confirmed"
    assert "retest_held" in result.observations[-1].markers
    assert await service.get(episode.episode_id, tenant_id="local", as_of=clock[0]) == episode
    page = await service.list(
        tenant_id="local", asset=asset, product=product, timeframe="4h", as_of=clock[0]
    )
    assert page.episodes == (episode,)
    assert await counts(publisher) == before
    inventory = inventory_archive(
        Path(publisher.database._session_factory.kw["bind"].url.database), publisher.documents.root
    )
    assert not inventory.issues, inventory.issues
    assert any(
        obj.sha256 == source.history_document and obj.status == "protected"
        for obj in inventory.objects
    )


async def test_list_cursor_tenant_isolation_and_record_clock_are_not_price_clock(publisher):
    request, source, h = await archived(publisher)
    clock = [h.received_at + timedelta(minutes=1)]
    service = CompressionEpisodeService(publisher, clock=lambda: clock[0])
    receipts = []
    for confirmation in (1, 2, 3):
        modified = request.model_copy(
            update={"terms": CompressionEpisodeTerms(confirmation_closes=confirmation)}
        )
        receipts.append(
            (await service.write(modified, tenant_id="local", actor_id="actor")).episode
        )
    first = receipts[0]
    args = dict(
        tenant_id="local", asset="BTC", product="SPOT", timeframe="1d", as_of=clock[0], limit=1
    )
    found = []
    cursor = None
    while True:
        page = await service.list(**args, cursor=cursor)
        found.extend(e.episode_id for e in page.episodes)
        if page.next_cursor is None:
            break
        cursor = page.next_cursor
    assert len(found) == len(set(found)) == 3 and set(found) == {e.episode_id for e in receipts}
    assert not (await service.list(**{**args, "tenant_id": "other"})).episodes
    for tenant, at in [
        ("other", clock[0]),
        ("local", first.recorded_at - timedelta(microseconds=1)),
    ]:
        with pytest.raises(CompressionEpisodeError, match="not_found"):
            await service.get(first.episode_id, tenant_id=tenant, as_of=at)
    early = await service.list(**{**args, "as_of": source.published_at})
    assert not early.episodes
    for cursor in ("bad", "2026-10-01T00:00:00|bad"):
        with pytest.raises(CompressionEpisodeError, match="cursor_invalid"):
            await service.list(**args, cursor=cursor)
    clock[0] = first.recorded_at - timedelta(seconds=1)
    with pytest.raises(CompressionEpisodeError, match="clock_regression"):
        await service.write(
            request.model_copy(update={"terms": first.request.terms}),
            tenant_id="local",
            actor_id="actor",
        )


async def test_api_roles_server_prices_semantic_retry_and_openapi(api, publisher):
    client, workbench, app = api
    request, _, _ = await archived(publisher)
    body = request.model_dump(mode="json")
    response = await client.post("/api/v1/research/compression-episodes", json=body)
    assert response.status_code == 201, response.text
    receipt = response.json()
    episode = receipt["episode"]
    identity = episode["episode_id"]
    repeated = await client.post("/api/v1/research/compression-episodes", json=body)
    assert repeated.status_code == 200 and not repeated.json()["created"]
    assert repeated.json()["episode"] == episode
    before = await counts(publisher)
    at = episode["recorded_at"]
    view = await client.get(
        "/api/v1/research/compression-episodes/" + identity, params={"as_of": at}
    )
    assert view.status_code == 200 and view.json() == episode
    evolution = await client.get(
        "/api/v1/research/compression-episodes/" + identity + "/evolution",
        params={"as_of": at, "current_snapshot_id": body["snapshot_id"]},
    )
    assert evolution.status_code == 200 and evolution.json()["status"] == "awaiting_prices"
    assert await counts(publisher) == before and not workbench.jobs._tasks
    bad = await client.post("/api/v1/research/compression-episodes", json={**body, "upper": "999"})
    assert bad.status_code == 422
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="viewer", tenant_id="local", username="v", roles=["viewer"], is_active=True
    )
    assert (
        await client.post("/api/v1/research/compression-episodes", json=body)
    ).status_code == 403
    assert (
        await client.get("/api/v1/research/compression-episodes/" + identity, params={"as_of": at})
    ).status_code == 200
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="other", tenant_id="other", username="o", roles=["analyst"], is_active=True
    )
    assert (
        await client.get("/api/v1/research/compression-episodes/" + identity, params={"as_of": at})
    ).status_code == 404
    paths = app.openapi()["paths"]
    assert {"200", "201"} <= set(
        paths["/api/v1/research/compression-episodes"]["post"]["responses"]
    )
    assert all(
        not {"put", "patch", "delete"} & set(v)
        for k, v in paths.items()
        if "/compression-episodes" in k
    )
