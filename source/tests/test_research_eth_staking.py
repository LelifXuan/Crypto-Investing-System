"""Minimal synthetic state and complete publication/API regressions, no network."""

import asyncio
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from sqlalchemy import func, select
from test_research_publication import publisher as publisher

from app.db.models.eventing import EventOutbox
from app.integrations.eth_staking_parser import anchor, decode, state_facts
from app.integrations.eth_staking_public import ETHStakingClient, StakingRate
from app.services.refresh_jobs import RefreshJobService
from app.services.research_archive_inventory import inventory_archive
from app.services.research_eth_staking import ETHStakingService

NOW = datetime(2026, 10, 20, 4, 15, tzinfo=timezone.utc)
FIXTURE = Path(__file__).parent / "fixtures/eth_staking/synthetic-state.json"


def fixture():
    return json.loads(FIXTURE.read_bytes())


@pytest.fixture
async def staking(publisher):
    state = {"at": NOW, "data": fixture(), "failure": False, "calls": 0, "clients": []}

    def factory(*, clock, observer):
        def handle(request):
            assert publisher.database._writer_owner is not asyncio.current_task()
            state["calls"] += 1
            if state["failure"]:
                return httpx.Response(403, content=b"unavailable")
            path = request.url.path
            kind = (
                "genesis"
                if path.endswith("/genesis")
                else "header"
                if path.endswith("/finalized")
                else "validators"
                if path.endswith("/validators")
                else "pending"
            )
            if kind == "validators":
                assert dict(request.url.params) == {"status": "withdrawal_possible"}
            return httpx.Response(200, json=state["data"][kind])

        def client():
            c = httpx.AsyncClient(transport=httpx.MockTransport(handle))
            state["clients"].append(c)
            return c

        return ETHStakingClient(clock=clock, observer=observer, factory=client, rate=StakingRate(0))

    service = ETHStakingService(
        publisher.database, publisher.documents, clock=lambda: state["at"], client_factory=factory
    )
    yield service, state
    assert all(c.is_closed for c in state["clients"])


async def read(service, **kw):
    return await service.view("ETH", RefreshJobService(), allow_refresh=False, **kw)


def test_synthetic_stock_units_and_requests_are_separate():
    d = fixture()
    rows = state_facts(d["genesis"], d["header"], d["pending"], d["validators"], received_at=NOW)
    request, eligible = [f for f, _ in rows]
    assert request.values["requested"] == 3 and request.values["epoch_reached_requested"] == 1
    assert request.metadata["request_count"] == 2 and request.metadata["distinct_validators"] == 1
    assert (
        eligible.values["execution_nonzero_address"] == 5
        and eligible.values["awaiting_execution_credentials"] == 1
    )
    assert eligible.metadata["awaiting_credentials_count"] == 1
    assert all(
        f.metadata["market_direction"] == "not_inferred"
        and hashlib.sha256(b).hexdigest() == f.revision
        for f, b in rows
    )


@pytest.mark.parametrize(
    "flag,value",
    [
        ("finalized", False),
        ("finalized", "true"),
        ("execution_optimistic", True),
        ("execution_optimistic", None),
    ],
)
def test_unfinalized_flags_reject(flag, value):
    d = fixture()
    d["validators"][flag] = value
    with pytest.raises(ValueError):
        state_facts(d["genesis"], d["header"], d["pending"], d["validators"], received_at=NOW)


def test_header_mutation_rejects_original_root():
    d = fixture()
    d["header"]["data"]["header"]["message"]["slot"] = "15470401"
    with pytest.raises(ValueError, match="merkle"):
        anchor(d["genesis"], d["header"], received_at=NOW)


@pytest.mark.parametrize("value", [True, 1.5, "NaN", "1e9", "-1", str(2**64)])
def test_inexact_or_invalid_amounts_reject(value):
    d = fixture()
    d["pending"]["data"][0]["amount"] = value
    with pytest.raises(ValueError):
        state_facts(d["genesis"], d["header"], d["pending"], d["validators"], received_at=NOW)


def test_duplicate_validator_index_rejects_and_empty_queue_is_not_missing():
    d = fixture()
    d["validators"]["data"].append(d["validators"]["data"][0])
    with pytest.raises(ValueError):
        state_facts(d["genesis"], d["header"], d["pending"], d["validators"], received_at=NOW)
    d = fixture()
    d["pending"]["data"] = []
    assert (
        state_facts(d["genesis"], d["header"], d["pending"], d["validators"], received_at=NOW)[0][
            0
        ].values["requested"]
        == 0
    )
    del d["pending"]["data"]
    with pytest.raises(ValueError):
        state_facts(d["genesis"], d["header"], d["pending"], d["validators"], received_at=NOW)


async def test_publish_first_known_raw_replay_history_and_inventory(staking, publisher, tmp_path):
    service, state = staking
    assert (await service.sync())["status"] == "ready"
    view = await read(service)
    assert view.status == "ready" and len(view.records) == 2
    assert (
        view.actual_withdrawals == "not_integrated" and view.subsequent_transfers == "not_observed"
    )
    assert (await service.verify(view.publication_attempt_id)).matched
    calls = state["calls"]
    past = await read(service, as_of=NOW - timedelta(seconds=1))
    assert not past.records and state["calls"] == calls
    assert not inventory_archive(tmp_path / "publication.db", publisher.documents.root).issues
    async with publisher.database.session_factory() as s:
        assert await s.scalar(select(func.count()).select_from(EventOutbox)) == 0


async def test_failure_retains_lkg_without_zero_and_backoff(staking):
    service, state = staking
    await service.sync()
    old = await read(service)
    state.update(at=NOW + timedelta(minutes=5), failure=True)
    result = await service.sync()
    assert result["status"] == "source_unavailable"
    current = await read(service)
    assert (
        current.records == old.records
        and current.status == "stale"
        and current.error_code == "eth_staking_http_403"
    )
    jobs = RefreshJobService()
    current = await service.view("ETH", jobs)
    assert not jobs._tasks and current.records == old.records
    assert (await service.verify(old.publication_attempt_id)).matched


async def test_a_b_a_republication_preserves_first_observed_identity(staking):
    service, state = staking
    await service.sync()
    first = (await read(service)).records
    state["at"] += timedelta(minutes=1)
    state["data"]["pending"]["data"][0]["amount"] = "2000000000"
    await service.sync()
    assert (await read(service)).records != first
    state["at"] += timedelta(minutes=1)
    state["data"] = fixture()
    await service.sync()
    current = await read(service)
    assert current.records == first and current.published_at > first[0].recorded_at
    assert (await service.verify(current.publication_attempt_id)).matched


async def test_corrupt_latest_capture_falls_back_and_verify_fails(staking, publisher):
    service, state = staking
    await service.sync()
    old = await read(service)
    state["at"] += timedelta(minutes=1)
    state["data"]["pending"]["data"][0]["amount"] = "3000000000"
    await service.sync()
    latest = await read(service)
    publisher.documents._path(latest.records[0].fact.metadata["input_document"]).write_bytes(
        b"bad gzip"
    )
    current = await read(service)
    assert current.records == old.records and current.status == "stale"
    with pytest.raises(ValueError):
        await service.verify(latest.publication_attempt_id)


async def test_cold_jobs_dedupe_and_non_eth_never_fetch(staking, monkeypatch):
    service, state = staking
    jobs = RefreshJobService()
    gate = asyncio.Event()
    original = service.sync

    async def delayed():
        await gate.wait()
        return await original()

    async def held(*, progress=None):
        return await delayed()

    monkeypatch.setattr(service, "sync", held)
    first = await service.view("ETH", jobs)
    second = await service.view("ETH", jobs)
    assert first.refresh_job_id == second.refresh_job_id and first.status == "building"
    assert (await service.view("BTC", jobs)).status == "not_applicable" and len(jobs._jobs) == 1
    gate.set()
    assert (await jobs.wait(first.refresh_job_id, timeout_seconds=2)).status == "success"
    await jobs.shutdown()


async def test_future_naive_clock_and_failed_capture_references(staking, publisher, tmp_path):
    service, state = staking
    for when in [NOW + timedelta(seconds=1), NOW.replace(tzinfo=None)]:
        with pytest.raises(ValueError):
            await read(service, as_of=when)
    state["failure"] = True
    await service.sync()
    audit = inventory_archive(tmp_path / "publication.db", publisher.documents.root)
    assert not audit.issues and audit.unique_referenced_objects == 1
    assert not (await read(service)).records


@pytest.mark.parametrize("raw", [b'{"data":[],"data":[1]}', b'{"x":1.2}', b'{"x":NaN}'])
def test_duplicate_and_inexact_json_reject(raw):
    with pytest.raises(ValueError):
        decode(raw)


@pytest.mark.parametrize("fault", ["duplicate_pubkey", "bad_credential_padding"])
def test_malformed_validator_identity_and_execution_credentials_reject(fault):
    data = fixture()
    rows = data["validators"]["data"]
    if fault == "duplicate_pubkey":
        rows[1]["validator"]["pubkey"] = rows[0]["validator"]["pubkey"]
    else:
        value = rows[1]["validator"]["withdrawal_credentials"]
        rows[1]["validator"]["withdrawal_credentials"] = value[:4] + "f" + value[5:]
    with pytest.raises(ValueError):
        state_facts(**data, received_at=NOW)
