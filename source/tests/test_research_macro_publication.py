"""Public release/forecast storage: independent clocks, raw replay and failure LKG."""

import asyncio
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import func, select
from test_research_macro_parser import HTML, NOW, synthetic_row
from test_research_macro_parser import RSS as FEED
from test_research_publication import publisher as publisher

from app.db.models.eventing import EventOutbox, EventStore
from app.integrations.macro_public_parser import RSS
from app.integrations.macro_public_research import MacroPublicClient, RequestBudget
from app.repositories.research_macro import FORECAST_TYPE
from app.repositories.research_repository import ResearchRepository
from app.services.refresh_jobs import RefreshJobService
from app.services.research_archive_inventory import inventory_archive
from app.services.research_macro import ResearchMacroService


@pytest.fixture
async def macro(publisher):
    state = {"at": NOW, "rows": [synthetic_row()], "failure": set(), "requests": 0}
    clients = []

    def factory(*, clock, observer):
        def handler(request):
            assert publisher.database._writer_owner is not asyncio.current_task()
            state["requests"] += 1
            source = "ff_forecasts" if request.url.host == "nfs.faireconomy.media" else "fed_policy"
            if source in state["failure"]:
                return httpx.Response(403, json={"error": "unavailable"})
            if source == "ff_forecasts":
                return httpx.Response(200, json=state["rows"])
            return httpx.Response(200, content=FEED if str(request.url) == RSS else HTML.encode())

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        clients.append(client)
        return MacroPublicClient(
            client=client, clock=clock, observer=observer, budget=RequestBudget(0)
        )

    service = ResearchMacroService(
        publisher.database, publisher.documents, client_factory=factory, clock=lambda: state["at"]
    )
    yield service, state
    for client in clients:
        await client.aclose()


async def read(service, **kwargs):
    return await service.view(RefreshJobService(), allow_refresh=False, **kwargs)


async def test_both_sources_publish_exact_clocks_and_verify_without_network(
    macro, publisher, tmp_path
):
    service, state = macro
    for source in ["fed_policy", "ff_forecasts"]:
        assert (await service.sync(source))["status"] == "ready"
    view = await read(service)
    policy, vendor = view.sources
    assert policy.status == vendor.status == "ready"
    assert policy.facts[0].fact.asset == "GLOBAL" and len(vendor.forecasts) == 1
    quote = vendor.forecasts[0]
    assert quote.forecast.available_at == quote.recorded_at == NOW
    assert quote.forecast.scheduled_at > NOW
    assert view.survey_consensus_status == "source_unavailable"
    assert view.cpi_ppi_release_status == "source_unavailable"
    calls = state["requests"]
    for source in view.sources:
        assert (await service.verify(source.publication_attempt_id)).matched
    assert calls == state["requests"]
    old = await read(service, as_of=NOW - timedelta(seconds=1))
    assert all(not source.facts and not source.forecasts for source in old.sources)
    async with publisher.database.session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(EventOutbox)) == 0
    assert not inventory_archive(tmp_path / "publication.db", publisher.documents.root).issues


async def test_valid_week_without_target_quotes_is_not_source_failure_or_zero_forecast(macro):
    service, state = macro
    state["rows"] = [{**synthetic_row(), "country": "CAD"}]
    await service.sync("ff_forecasts")
    source = (await read(service)).sources[1]
    assert source.status == "ready" and not source.forecasts and source.reported_feed_rows == 1
    assert source.publication_attempt_id and source.error_code is None
    audit = await service.verify(source.publication_attempt_id)
    assert audit.matched and audit.parsed_forecasts == 0


async def test_a_b_a_retains_pre_scheduled_observation_after_republication(macro, publisher):
    service, state = macro
    await service.sync("ff_forecasts")
    first = (await read(service)).sources[1].forecasts[0]
    state.update(at=NOW + timedelta(hours=1), rows=[{**synthetic_row(), "forecast": "0.4%"}])
    await service.sync("ff_forecasts")
    second = (await read(service)).sources[1].forecasts[0]
    assert second.forecast.value != first.forecast.value
    state.update(at=NOW + timedelta(days=2), rows=[synthetic_row()])
    await service.sync("ff_forecasts")
    current = (await read(service)).sources[1]
    assert current.forecasts[0] == first
    assert current.published_at > first.forecast.scheduled_at > first.forecast.available_at
    assert (await service.verify(current.publication_attempt_id)).matched
    async with publisher.database.session_factory() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(EventStore)
                .where(EventStore.event_type == FORECAST_TYPE)
            )
            == 2
        )


async def test_source_failure_keeps_successful_quote_and_does_not_degrade_policy(
    macro, publisher, tmp_path
):
    service, state = macro
    for source in ["fed_policy", "ff_forecasts"]:
        await service.sync(source)
    first = (await read(service)).sources[1].forecasts
    state["failure"].add("ff_forecasts")
    for i in range(12):
        state["at"] = NOW + timedelta(seconds=i + 1)
        assert (await service.sync("ff_forecasts"))["status"] == "source_unavailable"
    policy, vendor = (await read(service)).sources
    assert policy.status == "ready" and vendor.status == "stale"
    assert vendor.forecasts == first and vendor.error_code == "macro_public_access_unavailable"
    assert not inventory_archive(tmp_path / "publication.db", publisher.documents.root).issues


@pytest.mark.parametrize("defect", ["receipt", "normalized", "url"])
async def test_bad_newest_head_retains_older_verifiable_publication(macro, publisher, defect):
    service, state = macro
    await service.sync("ff_forecasts")
    first = (await read(service)).sources[1]
    state.update(at=NOW + timedelta(seconds=1), rows=[{**synthetic_row(), "forecast": "0.4%"}])
    await service.sync("ff_forecasts")
    head = (await read(service)).sources[1]
    if defect == "normalized":
        digest = head.forecasts[0].forecast.input_document
        (publisher.documents.root / digest[:2] / f"{digest}.json.gz").write_bytes(b"broken fixture")
    else:
        async with publisher.database.writer_session() as session:
            row = await session.get(EventStore, head.publication_attempt_id)
            payload = {**row.payload}
            if defect == "receipt":
                payload["forecast_ids"] = ["research-forecast:" + "0" * 64]
            else:
                payload["documents"] = [
                    {**row.payload["documents"][0], "source_url": "https://example.com/raw"}
                ]
            row.payload = payload
    fallback = (await read(service)).sources[1]
    assert fallback.status == "stale" and fallback.forecasts == first.forecasts
    assert fallback.error_code == "macro_latest_publication_invalid"


async def test_cold_jobs_deduplicate_and_historical_reads_do_not_enqueue(macro, monkeypatch):
    service, _ = macro
    event, jobs = asyncio.Event(), RefreshJobService()
    original = service.sync

    async def delayed(*args, **kwargs):
        await event.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(service, "sync", delayed)
    first, second = await service.view(jobs), await service.view(jobs)
    assert [s.refresh_job_id for s in first.sources] == [s.refresh_job_id for s in second.sources]
    assert len(jobs._jobs) == 2
    assert all(s.status == "building" for s in first.sources)
    historical = await service.view(jobs, as_of=NOW)
    assert all(s.refresh_job_id is None for s in historical.sources) and len(jobs._jobs) == 2
    event.set()
    for source in first.sources:
        assert (await jobs.wait(source.refresh_job_id, timeout_seconds=2)).status == "success"


async def test_future_or_naive_cutoffs_are_rejected(macro):
    service, _ = macro
    for cutoff in [NOW.replace(tzinfo=None), NOW + timedelta(seconds=1)]:
        with pytest.raises(ValueError):
            await read(service, as_of=cutoff)


async def test_failed_publication_rolls_back_forecasts_and_retains_archive_references(
    macro, publisher, tmp_path, monkeypatch
):
    service, _ = macro
    original = ResearchRepository.append_source_attempt
    calls = 0

    async def fail_once(self, *args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ValueError("synthetic publication failure")
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(ResearchRepository, "append_source_attempt", fail_once)
    assert (await service.sync("ff_forecasts"))["status"] == "source_unavailable"
    async with publisher.database.session_factory() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(EventStore)
                .where(EventStore.event_type == FORECAST_TYPE)
            )
            == 0
        )
    assert not (await read(service)).sources[1].forecasts
    assert not inventory_archive(tmp_path / "publication.db", publisher.documents.root).issues
