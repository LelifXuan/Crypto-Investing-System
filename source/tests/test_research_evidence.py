from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.db import DatabaseManager
from app.db.models.eventing import EventOutbox, EventStore
from app.integrations.research_public import ResearchPublicClient
from app.repositories.research_documents import ResearchDocumentStore
from app.repositories.research_repository import ResearchRepository
from app.schemas.research import EvidenceFact
from app.services.refresh_jobs import RefreshJobService
from app.services.research_evidence import ResearchEvidenceService

NOW = datetime(2026, 10, 19, tzinfo=timezone.utc)


def fact(**changes):
    return EvidenceFact(
        **{
            "family": "etf",
            "asset": "BTC",
            "metric": "net_flow",
            "source": "publisher",
            "source_url": "https://example.org/flows",
            "source_event_id": "2026-10-15",
            "revision": "v1",
            "event_time": NOW - timedelta(days=4),
            "available_at": NOW - timedelta(days=3),
            "values": {"net_usd": "100.1234567890123456789"},
            "unit": "USD",
            "quality": "reported",
            "formula_version": "publisher-v1",
            "metadata": {"provisional": True},
            **changes,
        }
    )


@pytest.fixture
async def sessions(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'evidence.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(lambda conn: EventStore.__table__.create(conn))
        await connection.run_sync(lambda conn: EventOutbox.__table__.create(conn))
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def test_append_only_idempotence_conflict_revision_and_no_execution_outbox(sessions):
    async with sessions() as session:
        repository = ResearchRepository(session)
        a = await repository.append_fact(fact(), recorded_at=NOW)
        b = await repository.append_fact(fact(), recorded_at=NOW + timedelta(seconds=1))
        assert a == b
        assert str(a.fact.values["net_usd"]) == "100.1234567890123456789"
        with pytest.raises(ValueError, match="new_revision"):
            await repository.append_fact(fact(values={"net_usd": "200"}), recorded_at=NOW)
        c = await repository.append_fact(
            fact(revision="v2", values={"net_usd": "200"}), recorded_at=NOW + timedelta(hours=1)
        )
        assert c.fact_id != a.fact_id
        await session.commit()
        assert await session.scalar(select(func.count()).select_from(EventStore)) == 2
        assert await session.scalar(select(func.count()).select_from(EventOutbox)) == 0


async def test_backfilled_document_and_later_revision_do_not_leak_into_replay(sessions):
    async with sessions() as session:
        repository = ResearchRepository(session)
        await repository.append_fact(fact(), recorded_at=NOW)
        await repository.append_fact(
            fact(revision="v2", values={"net_usd": "200"}), recorded_at=NOW + timedelta(hours=1)
        )
        await session.commit()
        assert not await repository.facts_as_of(
            asset="BTC", family="etf", as_of=NOW - timedelta(seconds=1)
        )
        at_first = await repository.facts_as_of(asset="BTC", family="etf", as_of=NOW)
        assert [item.fact.revision for item in at_first] == ["v1"]
        equivalent = NOW.astimezone(timezone(timedelta(hours=8)))
        assert await repository.facts_as_of(asset="BTC", family="etf", as_of=equivalent) == at_first
        current = await repository.facts_as_of(
            asset="BTC", family="etf", as_of=NOW + timedelta(hours=2)
        )
        assert [item.fact.revision for item in current] == ["v2", "v1"]
        assert not await repository.facts_as_of(asset="ETH", family="etf", as_of=NOW)


async def test_unchanged_public_document_preserves_first_observed_time(sessions):
    async with sessions() as session:
        repository = ResearchRepository(session)
        first = fact(availability_basis="first_observed")
        a = await repository.append_fact(first, recorded_at=NOW)
        later = first.model_copy(update={"available_at": NOW + timedelta(hours=1)})
        b = await repository.append_fact(later, recorded_at=NOW + timedelta(hours=1))
        assert a == b
        assert b.fact.available_at == first.available_at


async def test_public_sync_keeps_lkg_and_records_independent_source_failure(sessions, tmp_path):
    database = DatabaseManager()
    database._session_factory = sessions
    state = {"failed": False, "now": NOW}
    service = ResearchEvidenceService(
        database, ResearchDocumentStore(tmp_path / "docs"), clock=lambda: state["now"]
    )

    def transport(request):
        assert database._writer_owner is not asyncio.current_task(), "network owns writer"
        if request.url.host == "www.validatorqueue.com" and not state["failed"]:
            return httpx.Response(
                200,
                text='const historical_data = [{"date":"2026-10-18",'
                '"entry_queue":123,"exit_queue":456}];',
            )
        return httpx.Response(401, json={"error": "source unavailable"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http:
        client = ResearchPublicClient(http, clock=lambda: state["now"])
        first = await service.sync_public(client)
        assert first["validatorqueue"]["status"] == "ready"
        assert first["hyperliquid"]["status"] == "source_unavailable"
        state["failed"] = True
        state["now"] += timedelta(seconds=1)
        second = await service.sync_public(client)
    assert second["validatorqueue"]["error_code"] == "validatorqueue_unavailable:HTTPStatusError"
    assert second["validatorqueue"]["documents"][0]["status_code"] == 401
    records = await service.as_of(asset="ETH", family="staking", as_of=NOW + timedelta(days=1))
    assert len(records) == 1
    async with sessions() as session:
        availability = await ResearchRepository(session).source_attempt_as_of(
            "validatorqueue", as_of=NOW + timedelta(days=1)
        )
        assert availability["status"] == "source_unavailable"
    assert not database._write_lock.locked()


@pytest.mark.parametrize(
    "changes",
    [
        {"values": {"amount": 1.1}},
        {"values": {"amount": "NaN"}},
        {"metadata": {"hidden": [{"amount": 1.1}]}},
        {"source_url": "http://example.org"},
        {"source_url": "https://user:secret@example.org"},
        {"source_url": "https://example.org?api_key=secret"},
        {"available_at": NOW.replace(tzinfo=None)},
    ],
)
def test_evidence_rejects_ambiguous_money_time_and_credential_urls(changes):
    with pytest.raises(ValidationError):
        fact(**changes)


async def test_latest_metrics_keep_stock_beside_many_fills_and_obey_first_known_clock(sessions):
    async with sessions() as session:
        repo = ResearchRepository(session)
        stock = fact(asset="HYPE", family="supply", source="hyperliquid", metric="stock")
        await repo.append_fact(stock, recorded_at=NOW)
        for i in range(25):
            await repo.append_fact(
                fact(
                    asset="HYPE",
                    family="supply",
                    source="hyperliquid",
                    metric="fill",
                    source_event_id=str(i),
                    event_time=NOW - timedelta(seconds=i),
                ),
                recorded_at=NOW,
            )
        await repo.append_fact(
            type(stock).model_validate(
                {**stock.model_dump(), "revision": "v2", "values": {"net_usd": "200"}}
            ),
            recorded_at=NOW + timedelta(hours=1),
        )
        await session.commit()
        old = await repo.latest_metrics(
            asset="HYPE", source="hyperliquid", metrics=("stock", "fill"), as_of=NOW
        )
        assert len(old) == 2
        assert old[0].fact.revision == "v1"
        assert not await repo.latest_metrics(
            asset="HYPE", source="hyperliquid", metrics=("stock",), as_of=NOW - timedelta(seconds=1)
        )
        current = await repo.latest_metrics(
            asset="HYPE", source="hyperliquid", metrics=("stock",), as_of=NOW + timedelta(hours=2)
        )
        assert current[0].fact.revision == "v2"


async def test_public_view_tracks_one_job_and_keeps_lkg_on_failure(sessions, monkeypatch):
    db = DatabaseManager()
    db._session_factory = sessions
    service, jobs = ResearchEvidenceService(db), RefreshJobService()
    hold = asyncio.Event()

    async def refresh(*, asset=None):
        await hold.wait()
        return {}

    monkeypatch.setattr(service, "sync_public", refresh)
    cold = await service.view("ETH", jobs)
    again = await service.view("ETH", jobs)
    assert cold.status == "building" and cold.refresh_job_id == again.refresh_job_id
    hype = await service.view("HYPE", jobs)
    assert hype.refresh_job_id != cold.refresh_job_id
    assert (await service.view("BTC", jobs)).status == "source_unavailable"
    now = datetime.now(timezone.utc)
    await service.append(
        [fact(asset="ETH", family="staking", source="validatorqueue", metric="validator_queue_eth")]
    )
    async with db.writer_session() as session:
        await ResearchRepository(session).append_source_attempt(
            "validatorqueue",
            {
                "status": "source_unavailable",
                "checked_at": now.isoformat(),
                "error_code": "queue_timeout",
            },
            at=now,
        )
    stale = await service.view("ETH", jobs)
    assert stale.status == "stale" and stale.records
    assert stale.source_error_code == "queue_timeout"
    assert stale.refresh_job_id is None
    hold.set()
    await jobs.wait(cold.refresh_job_id, timeout_seconds=1)
    await jobs.wait(hype.refresh_job_id, timeout_seconds=1)
    assert (await service.view("HYPE", jobs, allow_refresh=False)).refresh_job_id is None
