"""Real client/SQLite integration with synthetic provider responses; never market evidence."""

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from test_research_participation_reader import published_price
from test_research_publication import publisher as publisher

from app.db.models.eventing import EventStore
from app.integrations.coinglass_research import CoinGlassResearchClient
from app.integrations.okx_research import ResearchSourceError
from app.repositories.research_repository import ResearchRepository
from app.services.coinglass_research import CoinGlassResearchService
from app.services.research_archive_inventory import inventory_archive
from app.services.research_participation_reader import ResearchParticipationService


@pytest.fixture
async def collector(publisher, monkeypatch):
    four, cutoff, bodies = await published_price(publisher)
    state = dict(now=cutoff, failures={}, catalogs=set(), bodies=dict(bodies))
    requests = []
    client = None

    async def handle(request):
        assert publisher.database._writer_owner is not asyncio.current_task()
        client._last_request = -1e20  # Avoid wall-clock throttling in functional fixtures only.
        requests.append(request)
        assert request.headers["CG-API-KEY"] == "synthetic-private-key"
        assert "synthetic-private-key" not in str(request.url)
        path = request.url.path
        if "supported-exchange-pairs" in path:
            kind = "swap" if "/futures/" in path else "spot"
            row = dict(instrument_id="BTC-USDT", base_asset="BTC", quote_asset="USDT")
            if kind == "swap":
                row.update(instrument_id="BTC-USDT-SWAP", settlement_currency="USDT")
            return httpx.Response(
                200, json=dict(code="0", data={"OKX": [] if kind in state["catalogs"] else [row]})
            )
        kind = "oi" if "open-interest" in path else "swap" if "/futures/" in path else "spot"
        failure = state["failures"].get(kind)
        if failure == "timeout":
            raise httpx.ReadTimeout("fixture timeout", request=request)
        if failure:
            return httpx.Response(200, json=dict(code="403", msg="Upgrade plan"))
        return httpx.Response(200, content=state["bodies"][kind])

    transport = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    client = CoinGlassResearchClient(
        documents=publisher.documents,
        credential=SecretStr("synthetic-private-key"),
        client=transport,
        clock=lambda: state["now"],
    )
    service = CoinGlassResearchService(publisher.database, client, clock=lambda: state["now"])
    monkeypatch.setattr("app.services.coinglass_research.metrics_for", lambda asset: ("flow",))
    yield publisher, service, client, state, requests, four
    await transport.aclose()


async def heads(publisher, at):
    async with publisher.database.session_factory() as session:
        repository = ResearchRepository(session)
        return {
            kind: await repository.source_attempt_as_of(
                f"coinglass:BTC:participation:{kind}", as_of=at, include_identity=True
            )
            for kind in ("spot", "swap", "oi")
        }


async def read(publisher, state, four):
    return await ResearchParticipationService(publisher, clock=lambda: state["now"]).read(
        asset="BTC", product="SPOT", as_of=state["now"], four_hour_snapshot_id=four.snapshot_id
    )


async def test_shared_requests_publish_three_independent_inputs_and_keep_joint_contract(
    collector, caplog
):
    pub, service, _, state, requests, four = collector
    caplog.set_level("INFO", logger="uvicorn.error")
    result = await service.sync("BTC", only_due=True)
    assert result["sources"]["flow"]["status"] == "ready"
    assert result["sources"]["flow"]["fact_count"] == 7
    assert len(requests) == 5  # Two catalogs and the three existing history endpoints.
    value = await read(pub, state, four)
    for trace in (value.spot_cvd, value.swap_cvd, value.quantity_oi):
        assert trace.actual_buckets == 8
        assert trace.source.scope_basis == "archived_request_verified"
        request = json.loads(pub.documents.get(trace.source.request_document))
        assert request["received_at"] == state["now"].isoformat().replace("+00:00", "Z")
        assert set(request) == {
            "version",
            "method",
            "source_url",
            "parameters",
            "received_at",
            "status_code",
            "body_sha256",
        }
        assert "synthetic-private-key" not in json.dumps(request)
    assert caplog.text.count("participation published asset=BTC") == 3
    report = inventory_archive(pub.documents.root.parent / "publication.db", pub.documents.root)
    assert not report.issues
    assert all(item.status == "protected" for item in report.objects)
    prior = await heads(pub, state["now"])
    assert await service.due_metrics("BTC") == ()
    await service.sync("BTC", only_due=True)
    assert len(requests) == 5 and await heads(pub, state["now"]) == prior


@pytest.mark.parametrize("failed", ["spot", "swap", "oi"])
async def test_one_denied_history_retains_two_successful_markets(collector, failed):
    pub, service, _, state, requests, four = collector
    state["failures"][failed] = "denied"
    result = await service.sync("BTC", only_due=True)
    assert (
        result["sources"]["flow"]["error_code"] == "coinglass_flow_independent_source_unavailable"
    )
    assert len(requests) == 5
    value = await read(pub, state, four)
    for kind, trace in (
        ("spot", value.spot_cvd),
        ("swap", value.swap_cvd),
        ("oi", value.quantity_oi),
    ):
        assert trace.actual_buckets == (0 if kind == failed else 8)
    latest = await heads(pub, state["now"])
    failure = latest[failed]
    assert failure["error_code"] == "coinglass_endpoint_not_entitled"
    assert (
        json.loads(pub.documents.get(failure["participation_request_sha256"]))["status_code"] == 200
    )
    # Other markets become due while the denied endpoint requires an explicit retry.
    state["now"] += timedelta(minutes=16)
    requests.clear()
    await service.sync("BTC", only_due=True)
    assert all(
        not (
            r.url.path.endswith("/open-interest/history")
            if failed == "oi"
            else (
                "/spot/taker" in r.url.path
                if failed == "spot"
                else "/futures/v2/taker" in r.url.path
            )
        )
        for r in requests
    )
    assert (await heads(pub, state["now"]))[failed]["attempt_id"] == failure["attempt_id"]
    state["failures"].clear()
    requests.clear()
    await service.sync("BTC", force=True)
    assert len([r for r in requests if "supported-exchange-pairs" not in r.url.path]) == 3
    assert (await heads(pub, state["now"]))[failed]["status"] == "ready"


@pytest.mark.parametrize("catalog", ["spot", "swap"])
async def test_catalog_failure_does_not_block_the_other_market(collector, catalog):
    pub, service, _, state, requests, four = collector
    state["catalogs"].add(catalog)
    await service.sync("BTC", only_due=True)
    value = await read(pub, state, four)
    assert value.spot_cvd.actual_buckets == (0 if catalog == "spot" else 8)
    assert (
        value.swap_cvd.actual_buckets
        == value.quantity_oi.actual_buckets
        == (8 if catalog == "spot" else 0)
    )
    history_requests = [r for r in requests if "supported-exchange-pairs" not in r.url.path]
    assert len(history_requests) == (2 if catalog == "spot" else 1)


@pytest.mark.parametrize(
    "failure", ["timeout", "negative", "duplicate", "echo", "forming_only", "deep"]
)
async def test_invalid_spot_is_independent_and_raw_errors_are_archived_safely(collector, failure):
    pub, service, _, state, _, four = collector
    body = json.loads(state["bodies"]["spot"])
    if failure == "timeout":
        state["failures"]["spot"] = "timeout"
    elif failure == "negative":
        body["data"][0]["taker_buy_volume_usd"] = "-1"
    elif failure == "duplicate":
        body["data"].append(body["data"][0])
    elif failure == "echo":
        body["msg"] = "synthetic-private-key"
    elif failure == "deep":
        nested = None
        for _ in range(40):
            nested = [nested]
        body["data"][0]["unexpected_nested_value"] = nested
    else:
        body["data"] = [{**body["data"][-1], "time": four.analysis.event_time_ms}]
    state["bodies"]["spot"] = json.dumps(body).encode()
    await service.sync("BTC", only_due=True)
    value = await read(pub, state, four)
    assert value.spot_cvd.status == "coverage_missing"
    assert value.swap_cvd.actual_buckets == value.quantity_oi.actual_buckets == 8
    latest = (await heads(pub, state["now"]))["spot"]
    if failure in {"negative", "duplicate", "forming_only"}:
        assert latest["participation_body_sha256"] and latest["participation_request_sha256"]
    if failure == "echo":
        assert latest["error_code"] == "coinglass_credential_echo_rejected"
        for path in pub.documents.root.rglob("*.json.gz"):
            assert b"synthetic-private-key" not in pub.documents.get(
                path.name.removesuffix(".json.gz")
            )


async def test_legacy_entitlement_cannot_prevent_first_independent_collection(collector):
    pub, service, _, state, requests, _ = collector
    async with pub.database.writer_session() as session:
        await ResearchRepository(session).append_source_attempt(
            "coinglass:BTC:flow",
            dict(
                status="source_unavailable",
                checked_at=state["now"].isoformat(),
                error_code="coinglass_endpoint_not_entitled",
            ),
            at=state["now"] - timedelta(seconds=1),
        )
    assert await service.due_metrics("BTC") == ("flow",)
    await service.sync("BTC", only_due=True)
    assert len(requests) == 5
    assert all(v["status"] == "ready" for v in (await heads(pub, state["now"])).values())


async def test_response_clock_precedes_archive_work_at_four_hour_boundary(collector, monkeypatch):
    _, _, client, state, _, four = collector
    boundary = datetime.fromtimestamp(four.analysis.event_time_ms // 1000, timezone.utc)
    state["now"] = boundary - timedelta(microseconds=1)
    original = client._archive

    async def delayed(content):
        if content == state["bodies"]["spot"]:
            state["now"] = boundary + timedelta(seconds=1)
        return await original(content)

    monkeypatch.setattr(client, "_archive", delayed)
    _, meta = await client.fetch("BTC", "flow")
    slots = meta["participation_publications"]
    assert slots["spot"]["bucket_count"] == 7
    assert slots["swap"]["bucket_count"] == slots["oi"]["bucket_count"] == 8
    request = json.loads(client.documents.get(slots["spot"]["participation_request_sha256"]))
    assert datetime.fromisoformat(request["received_at"].replace("Z", "+00:00")) < boundary
    assert datetime.fromisoformat(slots["spot"]["checked_at"]) > boundary


async def test_failed_later_capture_preserves_verified_lkg_without_rewriting_old_facts(collector):
    pub, service, _, state, _, four = collector
    await service.sync("BTC", only_due=True)
    first = await read(pub, state, four)
    state["now"] += timedelta(minutes=16)
    state["failures"]["spot"] = "timeout"
    await service.sync("BTC", only_due=True)
    later = await read(pub, state, four)
    assert later.spot_cvd.source.attempt_id == first.spot_cvd.source.attempt_id
    assert later.spot_cvd.source.read_fallback
    assert later.spot_cvd.source.availability == "stale"
    assert later.swap_cvd.source.attempt_id != first.swap_cvd.source.attempt_id
    async with pub.database.session_factory() as session:
        facts = (
            await session.scalars(
                select(EventStore).where(EventStore.event_type == "research.evidence.v1")
            )
        ).all()
        assert len(facts) == 7


async def test_missing_key_publishes_explicit_independent_errors_without_network(collector):
    pub, service, client, state, requests, four = collector
    client._credential = SecretStr("")
    await service.sync("BTC", only_due=True)
    assert requests == []
    value = await read(pub, state, four)
    for trace in (value.spot_cvd, value.swap_cvd, value.quantity_oi):
        assert trace.source.availability == "source_unavailable"
        assert trace.source.error_code == "coinglass_api_key_missing"


@pytest.mark.parametrize(
    "status,body,code",
    [
        (429, b'{"code":"429"}', "rate_limited"),
        (403, b'{"code":"403","msg":"Upgrade"}', "endpoint_not_entitled"),
        (302, b"{}", "provider_error"),
        (503, b'{"code":"0","data":[]}', "provider_error"),
        (200, b'{"code":"0","code":"0"}', "response_schema_invalid"),
    ],
)
async def test_failed_http_envelopes_are_preserved_without_ready_data(
    collector, status, body, code
):
    pub, _, client, _, _, _ = collector

    def handler(request):
        client._last_request = -1e20
        return httpx.Response(
            status, content=body, headers={"Location": "https://example.invalid/"}
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), follow_redirects=True
    ) as transport:
        client._client = transport
        with pytest.raises(ResearchSourceError, match=code) as caught:
            await client._get_bound(
                "/api/spot/taker-buy-sell-volume/history",
                dict(exchange="OKX", symbol="BTC-USDT", interval="4h", limit="180"),
            )
    refs = caught.value.participation_references
    request = json.loads(pub.documents.get(refs["participation_request_sha256"]))
    assert request["status_code"] == status
    assert pub.documents.get(request["body_sha256"]) == body


async def test_http_client_cleanup_cannot_promote_a_forming_response(collector, monkeypatch):
    pub, _, client, state, _, four = collector
    boundary = datetime.fromtimestamp(four.analysis.event_time_ms // 1000, timezone.utc)
    state["now"] = boundary - timedelta(microseconds=1)
    client._client = None
    transport = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, content=state["bodies"]["spot"])
        )
    )

    @asynccontextmanager
    async def factory(*args, **kwargs):
        try:
            yield transport
        finally:
            state["now"] = boundary + timedelta(seconds=1)

    monkeypatch.setattr("app.integrations.coinglass_research.client_for_source", factory)
    try:
        _, _, received, request_hash = await client._get_bound(
            "/api/spot/taker-buy-sell-volume/history",
            dict(exchange="OKX", symbol="BTC-USDT", interval="4h", limit="180"),
        )
    finally:
        await transport.aclose()
    assert received < boundary < state["now"]
    archived = json.loads(pub.documents.get(request_hash))
    assert datetime.fromisoformat(archived["received_at"].replace("Z", "+00:00")) == received


async def test_one_publication_db_failure_rolls_back_then_publishes_other_sources(
    collector, monkeypatch
):
    pub, service, _, state, requests, four = collector
    original = ResearchRepository.append_source_attempt
    fail = True

    async def append(self, source, payload, *, at):
        assert pub.database._write_lock.locked()
        assert pub.database._writer_owner is asyncio.current_task()
        if fail and source == "coinglass:BTC:participation:spot":
            raise OperationalError("INSERT receipt", {}, RuntimeError("fixture source failure"))
        return await original(self, source, payload, at=at)

    monkeypatch.setattr(ResearchRepository, "append_source_attempt", append)
    with pytest.raises(ResearchSourceError, match="research_participation_publication_failed"):
        await service.sync("BTC", only_due=True)
    assert not pub.database._write_lock.locked()
    latest = await heads(pub, state["now"])
    assert latest["spot"] is None
    assert latest["swap"]["status"] == latest["oi"]["status"] == "ready"
    fail = False
    requests.clear()
    state["now"] += timedelta(seconds=1)
    await service.sync("BTC", only_due=True)
    # Recovery reuses the two already committed receipts without refreshing their clocks.
    assert len(requests) == 2
    assert all("/spot/" in request.url.path for request in requests)
    repaired = await read(pub, state, four)
    assert (
        repaired.spot_cvd.actual_buckets
        == repaired.swap_cvd.actual_buckets
        == repaired.quantity_oi.actual_buckets
        == 8
    )
    assert (await heads(pub, state["now"]))["swap"]["attempt_id"] == latest["swap"]["attempt_id"]


async def test_response_clock_reversal_is_an_explicit_source_error(collector, monkeypatch):
    _, _, client, state, _, _ = collector
    original = client._archive
    reversed_once = False

    async def archive(content):
        nonlocal reversed_once
        if content == state["bodies"]["spot"] and not reversed_once:
            reversed_once = True
            state["now"] -= timedelta(seconds=1)
        return await original(content)

    monkeypatch.setattr(client, "_archive", archive)
    with pytest.raises(ResearchSourceError) as caught:
        await client.fetch("BTC", "flow")
    slots = caught.value.participation_publications
    assert slots["spot"]["error_code"] == "coinglass_capture_clock_invalid"
    assert slots["swap"]["status"] == slots["oi"]["status"] == "ready"


async def test_legacy_fact_write_failure_keeps_independent_receipts_and_recovers_from_archives(
    collector, monkeypatch
):
    pub, service, _, state, requests, four = collector
    original = ResearchRepository.append_fact
    fail = True

    async def append(self, *args, **kwargs):
        if fail:
            raise OperationalError("INSERT legacy fact", {}, RuntimeError("fixture legacy failure"))
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(ResearchRepository, "append_fact", append)
    with pytest.raises(OperationalError):
        await service.sync("BTC", only_due=True)
    assert all(v["status"] == "ready" for v in (await heads(pub, state["now"])).values())
    value = await read(pub, state, four)
    assert (
        value.spot_cvd.actual_buckets
        == value.swap_cvd.actual_buckets
        == value.quantity_oi.actual_buckets
        == 8
    )
    assert not pub.database._write_lock.locked()
    fail = False
    requests.clear()
    state["now"] += timedelta(seconds=1)
    result = await service.sync("BTC", only_due=True)
    assert result["sources"]["flow"]["status"] == "ready"
    assert result["sources"]["flow"]["fact_count"] == 7
    assert requests == []
