"""Public raw -> exact facts -> immutable receipt -> offline replay."""

import asyncio
import json
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select
from test_research_evidence import sessions as sessions
from test_research_public import NOW, fill, meta

from app.core.db import DatabaseManager
from app.db.models.eventing import EventStore
from app.integrations.research_public import ResearchPublicClient
from app.repositories.research_documents import ResearchDocumentStore
from app.repositories.research_repository import ResearchRepository
from app.services.refresh_jobs import RefreshJobService
from app.services.research_evidence import ResearchEvidenceService


@pytest.fixture
def public_pipeline(sessions, tmp_path):
    clock = [NOW + timedelta(hours=1)]
    db = DatabaseManager()
    db._session_factory = sessions
    store = ResearchDocumentStore(tmp_path / "documents")
    service = ResearchEvidenceService(db, store, clock=lambda: clock[0])
    state = {"queue_error": False, "comment": "first"}

    def respond(request):
        assert db._writer_owner is not asyncio.current_task(), "network owns SQLite writer gate"
        if request.method == "GET":
            if state["queue_error"]:
                return httpx.Response(403, text="public page unavailable")
            return httpx.Response(
                200,
                text=(
                    'const historical_data = [{"date":"2026-10-18",'
                    '"entry_queue":1.123456789012345678,"exit_queue":0}];'
                    + "// "
                    + state["comment"]
                ),
            )
        body = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "spotMeta": meta(),
                "spotClearinghouseState": {
                    "balances": [{"coin": "HYPE", "token": 150, "total": "48123737.2547392324"}]
                },
                "userFillsByTime": [fill()],
            }[body["type"]],
        )

    return service, clock, state, respond


async def latest_attempt(service, source, at):
    async with service.database.session_factory() as session:
        row = await ResearchRepository(session).source_attempt_as_of(
            source, as_of=at, include_identity=True
        )
    return await service.source_attempt(row["attempt_id"])


async def test_both_sources_archive_raw_responses_and_replay_without_network(public_pipeline):
    service, clock, _, respond = public_pipeline
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        results = await service.sync_public(ResearchPublicClient(http, clock=lambda: NOW))
    assert all(result["status"] == "ready" for result in results.values())
    for source, document_count, fact_count in [("validatorqueue", 1, 1), ("hyperliquid", 3, 2)]:
        attempt = await latest_attempt(service, source, clock[0])
        assert len(attempt.documents) == document_count and len(attempt.fact_ids) == fact_count
        assert attempt.input_document
        proof = await service.verify_attempt(attempt)
        assert proof.matched and proof.network_used is False
        assert proof.parsed_facts == fact_count and proof.referenced_documents == document_count
        for doc in attempt.documents:
            assert service.documents.get(doc.body_sha256)
    records = await service.as_of(asset="ETH", family="staking", as_of=clock[0])
    assert str(records[0].fact.values["entry"]) == "1.123456789012345678"


async def test_new_source_read_never_rewrites_first_known_fact(public_pipeline):
    service, clock, state, respond = public_pipeline
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = ResearchPublicClient(http, clock=lambda: clock[0] - timedelta(minutes=1))
        await service.sync_public(client, asset="ETH")
        original = await latest_attempt(service, "validatorqueue", clock[0])
        first_fact = (await service.as_of(asset="ETH", family="staking", as_of=clock[0]))[0]
        clock[0] += timedelta(minutes=1)
        state["comment"] = "unrelated HTML changed"
        await service.sync_public(client, asset="ETH")
    later = await latest_attempt(service, "validatorqueue", clock[0])
    assert original.fact_ids == later.fact_ids
    assert original.documents[0].body_sha256 != later.documents[0].body_sha256
    assert original.input_document != later.input_document
    assert (await service.as_of(asset="ETH", family="staking", as_of=clock[0])) == [first_fact]
    assert (await service.verify_attempt(original)).matched
    assert (await service.verify_attempt(later)).matched


async def test_failure_keeps_raw_document_and_old_facts_and_is_not_a_publication(public_pipeline):
    service, clock, state, respond = public_pipeline
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = ResearchPublicClient(http, clock=lambda: NOW)
        await service.sync_public(client, asset="ETH")
        first = await latest_attempt(service, "validatorqueue", clock[0])
        clock[0] += timedelta(seconds=1)
        state["queue_error"] = True
        await service.sync_public(client, asset="ETH")
    failed = await latest_attempt(service, "validatorqueue", clock[0])
    assert failed.status == "source_unavailable" and failed.input_document is None
    assert failed.documents[0].status_code == 403
    assert service.documents.get(failed.documents[0].body_sha256) == b"public page unavailable"
    with pytest.raises(ValueError, match="not_available"):
        await service.verify_attempt(failed)
    jobs = RefreshJobService()
    view = await service.view("ETH", jobs, allow_refresh=False)
    assert view.status == "stale" and view.records[0].fact_id == first.fact_ids[0]
    assert view.source_attempt_id == failed.attempt_id
    assert (await service.verify_attempt(first)).matched


async def test_corrupt_archive_and_parser_drift_do_not_report_verified(
    public_pipeline, monkeypatch
):
    service, clock, _, respond = public_pipeline
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        await service.sync_public(ResearchPublicClient(http, clock=lambda: NOW), asset="ETH")
    attempt = await latest_attempt(service, "validatorqueue", clock[0])
    import app.services.research_public_archive as archive

    original = archive.parse_validator_queue

    def different(*args, **kwargs):
        facts = original(*args, **kwargs)
        return [facts[0].model_copy(update={"unit": "changed-parser"})]

    monkeypatch.setattr(archive, "parse_validator_queue", different)
    assert not (await service.verify_attempt(attempt)).matched
    monkeypatch.setattr(archive, "parse_validator_queue", original)
    service.documents._path(attempt.documents[0].body_sha256).write_bytes(b"corrupted gzip")
    with pytest.raises(ValueError, match="missing_or_corrupt"):
        await service.verify_attempt(attempt)


async def test_disk_failure_cannot_publish_unarchived_facts(public_pipeline, monkeypatch):
    service, clock, _, respond = public_pipeline

    def full(_):
        raise OSError("disk full")

    monkeypatch.setattr(service.documents, "put", full)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        result = await service.sync_public(
            ResearchPublicClient(http, clock=lambda: NOW), asset="ETH"
        )
    assert result["validatorqueue"]["error_code"] == "research_public_archive_unavailable"
    assert not await service.as_of(asset="ETH", family="staking", as_of=clock[0])
    async with service.database.session_factory() as session:
        assert len((await session.scalars(select(EventStore))).all()) == 1


async def test_legacy_attempt_without_archive_remains_readable(public_pipeline):
    service, clock, _, _ = public_pipeline
    async with service.database.writer_session() as session:
        await ResearchRepository(session).append_source_attempt(
            "validatorqueue", {"status": "ready", "checked_at": clock[0].isoformat()}, at=clock[0]
        )
    attempt = await latest_attempt(service, "validatorqueue", clock[0])
    assert not attempt.documents and attempt.input_document is None
    with pytest.raises(ValueError, match="not_available"):
        await service.verify_attempt(attempt)


async def test_replay_rejects_changed_request_provenance(public_pipeline):
    service, clock, _, respond = public_pipeline
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        await service.sync_public(ResearchPublicClient(http, clock=lambda: NOW), asset="HYPE")
    attempt = await latest_attempt(service, "hyperliquid", clock[0])
    document = attempt.documents[1]
    changed = document.model_copy(
        update={"request_body": {"type": "spotClearinghouseState", "user": "other"}}
    )
    altered = attempt.model_copy(
        update={"documents": (attempt.documents[0], changed, attempt.documents[2])}
    )
    with pytest.raises(ValueError, match="manifest_invalid"):
        await service.verify_attempt(altered)
