"""Immutable public acquisition, offline replay, LKG and known-time boundaries."""

import asyncio
from copy import deepcopy
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import func, select
from test_coinmetrics_parser import NOW, REFERENCE, ROWS
from test_research_publication import publisher as publisher

from app.db.models.eventing import EventOutbox, EventStore
from app.integrations.coinmetrics_research import CoinMetricsClient, RequestBudget
from app.services.refresh_jobs import RefreshJobService
from app.services.research_archive_inventory import inventory_archive
from app.services.research_onchain import ResearchOnchainService


@pytest.fixture
async def onchain(publisher):
    state = {"at": NOW, "failure": False, "override": None, "requests": 0}
    clients = []

    def factory(*, clock, observer):
        def handler(request):
            assert publisher.database._writer_owner is not asyncio.current_task()
            state["requests"] += 1
            if state["failure"]:
                return httpx.Response(403, json={"error": {"type": "forbidden"}})
            if "reference-data" in request.url.path:
                return httpx.Response(200, json=REFERENCE)
            rows = [deepcopy(r) for r in ROWS if r["asset"] == request.url.params["assets"]]
            if state["override"] is not None:
                rows[-1]["FlowInExNtv"] = state["override"]
            if state.get("partial"):
                for suffix in ["", "-status", "-status-time"]:
                    rows[-1]["FlowOutExNtv" + suffix] = None
            return httpx.Response(200, json={"data": rows})

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        clients.append(client)
        return CoinMetricsClient(
            client=client, clock=clock, observer=observer, budget=RequestBudget(spacing=0)
        )

    service = ResearchOnchainService(
        publisher.database, publisher.documents, client_factory=factory, clock=lambda: state["at"]
    )
    yield service, state
    for client in clients:
        await client.aclose()


async def read(service, asset="BTC", **kwargs):
    return await service.view(asset, RefreshJobService(), allow_refresh=False, **kwargs)


async def test_actual_contract_publishes_exact_data_and_verifies_without_network(
    onchain, publisher, tmp_path
):
    service, state = onchain
    first = await service.sync("BTC")
    view = await read(service)
    assert first["status"] == view.status == "ready" and len(view.records) == 2
    assert view.records[0].fact.unit == "BTC" and view.records[0].fact.available_at == NOW
    assert not (await read(service, as_of=NOW - timedelta(seconds=1))).records
    count = state["requests"]
    verified = await service.verify(view.publication_attempt_id)
    assert verified.matched and verified.parsed_facts == 2 and verified.referenced_documents == 4
    assert state["requests"] == count
    async with publisher.database.session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(EventOutbox)) == 0
    assert not inventory_archive(tmp_path / "publication.db", publisher.documents.root).issues


async def test_a_b_a_success_heads_restore_original_values_and_first_observation(
    onchain, publisher
):
    service, state = onchain
    await service.sync("BTC")
    first = await read(service)
    state.update(at=NOW + timedelta(seconds=1), override="1000")
    await service.sync("BTC")
    second = await read(service)
    assert second.records[0].fact.values["inflow"] == 1000
    state.update(at=NOW + timedelta(seconds=2), override=None)
    await service.sync("BTC")
    third = await read(service)
    assert (
        third.records == first.records
        and third.publication_attempt_id != first.publication_attempt_id
    )
    assert third.records[0].fact.available_at == NOW
    async with publisher.database.session_factory() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(EventStore)
                .where(EventStore.event_type == "research.evidence.v1")
            )
            == 3
        )
    assert (await service.verify(third.publication_attempt_id)).matched
    historical = await read(service, as_of=NOW + timedelta(seconds=1))
    assert historical.records == second.records


async def test_repeated_failures_do_not_evict_good_records_or_fake_zero_activity(
    onchain, tmp_path, publisher
):
    service, state = onchain
    await service.sync("ETH")
    first = await read(service, "ETH")
    state["failure"] = True
    for i in range(12):
        state["at"] = NOW + timedelta(seconds=i + 1)
        result = await service.sync("ETH")
        assert result["status"] == "source_unavailable"
    stale = await read(service, "ETH")
    assert stale.status == "stale" and stale.records == first.records
    assert stale.error_code == "coinmetrics_endpoint_not_entitled"
    assert not (await read(service)).records
    assert not inventory_archive(tmp_path / "publication.db", publisher.documents.root).issues


@pytest.mark.parametrize("defect", ["receipt", "normalized"])
async def test_corrupt_newest_head_keeps_older_verified_publication(onchain, publisher, defect):
    service, state = onchain
    await service.sync("BTC")
    first = await read(service)
    state.update(at=NOW + timedelta(seconds=1), override="1000")
    await service.sync("BTC")
    current = await read(service)
    if defect == "receipt":
        async with publisher.database.writer_session() as session:
            row = await session.get(EventStore, current.publication_attempt_id)
            row.payload = {
                **row.payload,
                "fact_ids": ["research:missing", row.payload["fact_ids"][1]],
            }
    else:
        digest = current.records[0].fact.metadata["input_document"]
        path = publisher.documents.root / digest[:2] / f"{digest}.json.gz"
        path.write_bytes(b"broken test input")
    fallback = await read(service)
    assert fallback.status == "stale" and fallback.records == first.records
    assert fallback.error_code == "onchain_latest_publication_invalid"


async def test_raw_request_changes_are_rejected_and_historical_views_never_enqueue(
    onchain, publisher
):
    service, state = onchain
    await service.sync("BTC")
    jobs = RefreshJobService()
    view = await service.view("BTC", jobs, as_of=NOW, allow_refresh=True)
    assert not jobs._jobs and view.refresh_job_id is None
    assert (await service.view("HYPE", jobs)).status == "not_applicable"
    for cutoff in [NOW.replace(tzinfo=None), NOW + timedelta(seconds=1)]:
        with pytest.raises(ValueError):
            await service.view("BTC", jobs, as_of=cutoff)
    async with publisher.database.writer_session() as session:
        row = await session.get(EventStore, view.publication_attempt_id)
        payload = deepcopy(row.payload)
        payload["documents"][-1]["parameters"]["assets"] = "eth"
        row.payload = payload
    with pytest.raises(ValueError, match="archive_request_mismatch"):
        await service.verify(view.publication_attempt_id)


async def test_cold_selected_jobs_deduplicate_without_faking_a_market_conclusion(onchain):
    service, state = onchain
    jobs = RefreshJobService()
    first = await service.view("BTC", jobs)
    second = await service.view("BTC", jobs)
    assert first.status == second.status == "building" and not first.records
    assert first.refresh_job_id == second.refresh_job_id
    assert (await jobs.wait(first.refresh_job_id, timeout_seconds=2)).status == "success"
    assert (await read(service)).status == "ready"


async def test_unreleased_half_report_keeps_complete_history_and_explicit_gap(onchain):
    service, state = onchain
    state["partial"] = True
    assert (await service.sync("ETH"))["status"] == "ready"
    view = await read(service, "ETH")
    assert len(view.records) == len(view.omitted_reports) == 1 and view.status == "ready"
    assert view.omitted_reports[0].missing_metrics == ("outflow",)
    assert view.omitted_reports[0].report_time > view.records[0].fact.event_time
    assert (await service.verify(view.publication_attempt_id)).matched
    assert not (await read(service, "ETH", as_of=NOW - timedelta(seconds=1))).records
    state.update(partial=False, at=NOW + timedelta(seconds=1))
    await service.sync("ETH")
    complete = await read(service, "ETH")
    assert len(complete.records) == 2 and not complete.omitted_reports
    assert (await service.verify(complete.publication_attempt_id)).matched
