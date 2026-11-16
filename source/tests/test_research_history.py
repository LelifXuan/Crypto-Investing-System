import base64
from datetime import timedelta

import pytest
from test_research_evidence import NOW, fact
from test_research_evidence import sessions as sessions
from test_research_publication import publisher as publisher
from test_research_workbench_api import api as api

from app.core.db import DatabaseManager
from app.db.models.eventing import EventStore
from app.repositories.research_repository import ResearchRepository
from app.services.research_history import ResearchEvidenceHistoryService, ResearchHistoryError


async def seed(sessions, count=51):
    async with sessions() as session:
        repo = ResearchRepository(session)
        records = []
        for i in range(count):
            records.append(
                await repo.append_fact(
                    fact(source_event_id=str(i)), recorded_at=NOW - timedelta(seconds=i // 17)
                )
            )
        await session.commit()
    return sorted(records, key=lambda r: (-r.recorded_at.timestamp(), r.fact_id))


def service(sessions, now=NOW):
    db = DatabaseManager()
    db._session_factory = sessions
    return ResearchEvidenceHistoryService(db, clock=lambda: now)


async def test_keyset_pages_keep_ties_exact_values_and_cutoff_during_new_appends(sessions):
    expected = await seed(sessions)
    reader = service(sessions)
    first = await reader.page(asset="BTC", family="etf", limit=7)
    assert len(first.records) == 7 and first.next_cursor and first.as_of == NOW
    async with sessions() as session:
        await ResearchRepository(session).append_fact(
            fact(source_event_id="new"), recorded_at=NOW + timedelta(seconds=1)
        )
        await session.commit()
    reader.clock = lambda: NOW + timedelta(days=1)
    records = list(first.records)
    cursor = first.next_cursor
    while cursor:
        page = await reader.page(asset="BTC", family="etf", limit=10, cursor=cursor)
        assert page.as_of == NOW
        records.extend(page.records)
        cursor = page.next_cursor
    assert records == expected
    assert len({r.fact_id for r in records}) == 51
    assert all(str(r.fact.values["net_usd"]) == "100.1234567890123456789" for r in records)
    assert not reader.database._write_lock.locked()


async def test_cursor_scope_anchor_clock_and_encoding_are_validated(sessions):
    await seed(sessions, 3)
    reader = service(sessions)
    first = await reader.page(asset="BTC", family="etf", limit=1)
    for changes in [
        {"asset": "ETH"},
        {"family": "staking"},
        {"as_of": NOW - timedelta(seconds=1)},
        {"as_of": NOW + timedelta(days=1)},
    ]:
        with pytest.raises(ResearchHistoryError):
            await reader.page(
                **{"asset": "BTC", "family": "etf", "cursor": first.next_cursor, **changes}
            )
    for token in ["invalid", "!", "a" * 1025, base64.urlsafe_b64encode(b"{}").decode()]:
        with pytest.raises(ResearchHistoryError, match="cursor_invalid"):
            await reader.page(asset="BTC", family="etf", cursor=token)
    from app.services.research_history import decode_cursor, encode_cursor

    changed = decode_cursor(first.next_cursor).model_copy(
        update={"after_id": "research:" + "0" * 64}
    )
    with pytest.raises(ResearchHistoryError, match="cursor_invalid"):
        await reader.page(asset="BTC", family="etf", cursor=encode_cursor(changed))
    with pytest.raises(ResearchHistoryError, match="scope_or_time_invalid"):
        await reader.page(asset="BTC", family="etf", as_of=NOW.replace(tzinfo=None))
    for limit in [0, 201]:
        with pytest.raises(ResearchHistoryError, match="limit_outside"):
            await reader.page(asset="BTC", family="etf", limit=limit)


async def test_future_available_import_does_not_stall_pagination_or_leak(sessions):
    expected = await seed(sessions, 3)
    async with sessions() as session:
        for r in expected:
            row = await session.get(EventStore, r.fact_id)
            row.payload = {**row.payload, "available_at": (NOW + timedelta(days=1)).isoformat()}
        await session.commit()
    reader = service(sessions)
    first = await reader.page(asset="BTC", family="etf", limit=1)
    assert not first.records and first.next_cursor
    cursor = first.next_cursor
    pages = 1
    while cursor:
        page = await reader.page(asset="BTC", family="etf", limit=1, cursor=cursor)
        assert not page.records
        cursor = page.next_cursor
        pages += 1
        assert pages <= 3
    assert pages == 3


@pytest.mark.parametrize(
    "changes",
    [
        {"asset": "ETH"},
        {"source": "another_source"},
        {"event_time": (NOW + timedelta(days=1)).isoformat()},
    ],
)
async def test_stored_scope_or_clock_corruption_is_explicit(sessions, changes):
    expected = await seed(sessions, 1)
    async with sessions() as session:
        row = await session.get(EventStore, expected[0].fact_id)
        row.payload = {**row.payload, **changes}
        await session.commit()
    with pytest.raises(ResearchHistoryError) as exc:
        await service(sessions).page(asset="BTC", family="etf")
    assert exc.value.status == 503


async def test_history_rest_pages_validate_scopes_and_openapi_without_jobs(api):
    client, workbench, app = api
    async with workbench.publications.database.writer_session() as session:
        for i in range(3):
            await ResearchRepository(session).append_fact(
                fact(source_event_id=str(i)), recorded_at=NOW
            )
    first = await client.get(
        "/api/v1/research/evidence-history/BTC", params={"family": "etf", "limit": 1}
    )
    assert first.status_code == 200, first.text
    a = first.json()
    assert len(a["records"]) == 1 and a["next_cursor"]
    second = await client.get(
        "/api/v1/research/evidence-history/BTC",
        params={"family": "etf", "cursor": a["next_cursor"]},
    )
    assert second.status_code == 200 and len(second.json()["records"]) == 2
    assert second.json()["as_of"] == a["as_of"] and second.json()["next_cursor"] is None
    assert not workbench.jobs._tasks
    for path, params in [
        ("ETH", {"family": "etf", "cursor": a["next_cursor"]}),
        ("BTC", {"family": "bad"}),
        ("BTC", {"family": "etf", "limit": 201}),
        ("DOGE", {"family": "etf"}),
        ("BTC", {"family": "etf", "cursor": "!"}),
    ]:
        assert (
            await client.get("/api/v1/research/evidence-history/" + path, params=params)
        ).status_code == 422
    schema = app.openapi()
    assert "/api/v1/research/evidence-history/{asset}" in schema["paths"]
    assert "ResearchEvidencePage" in schema["components"]["schemas"]
