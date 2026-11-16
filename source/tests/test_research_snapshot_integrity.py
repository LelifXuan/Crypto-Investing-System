"""Imported corruption must not become valid financial evidence or erase an LKG."""

import copy
import hashlib
import json

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, event
from test_research_price import candle, history
from test_research_publication import Client
from test_research_publication import publisher as publisher  # noqa: F401
from test_research_workbench_api import api as api  # noqa: F401

from app.db.models.eventing import EventStore
from app.db.models.market import PageSnapshotCache
from app.repositories.market_repository import MarketRepository
from app.repositories.research_documents import ResearchDocumentStore
from app.schemas.research import ResearchCandle, ResearchSeries
from app.schemas.research_price import ResearchPriceSnapshot
from app.services.research_publication import price_cache_key


async def published(publisher):
    series = ResearchSeries(asset="BTC", timeframe="4h")
    await publisher.refresh(
        series, client=Client(publisher, history([candle(i) for i in range(200)]))
    )
    return series, (await publisher.read(series))[0]


@pytest.mark.parametrize(
    "path",
    [
        ("close",),
        ("ema", "30", "value"),
        ("ema", "30", "seed_weight"),
        ("atr_14",),
        ("natr_14",),
        ("quote_volume_ratio_20",),
    ],
)
@pytest.mark.parametrize("bad", [1.25, True, "NaN", "Infinity", "1e1000000", "nonsense"])
async def test_imported_financial_fields_reject_lossy_or_nonfinite_values(publisher, path, bad):
    _, original = await published(publisher)
    payload = original.model_dump(mode="json")
    node = payload["analysis"]
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = bad
    with pytest.raises(ValidationError):
        ResearchPriceSnapshot.model_validate(payload)


@pytest.mark.parametrize(
    "field,value",
    [
        ("series_key", "okx:SPOT:ETH-USDT:4h:UTC"),
        ("closed_bars", True),
        ("last_open_ms", 0),
        ("event_time_ms", "1"),
        ("available_at", "2099-01-01T00:00:00Z"),
    ],
)
async def test_imported_analysis_market_and_time_contracts(publisher, field, value):
    _, snapshot = await published(publisher)
    body = snapshot.model_dump(mode="json")
    body["analysis"][field] = value
    with pytest.raises(ValidationError):
        ResearchPriceSnapshot.model_validate(body)


@pytest.mark.parametrize(
    "corruption", ["missing_ema", "unknown_profile", "wrong_period", "wrong_maturity"]
)
async def test_imported_ema_profile_is_complete_and_internally_consistent(publisher, corruption):
    _, snapshot = await published(publisher)
    body = snapshot.model_dump(mode="json")
    analysis = body["analysis"]
    if corruption == "missing_ema":
        del analysis["ema"]["30"]
    elif corruption == "unknown_profile":
        analysis["formula_version"] = "unreviewed-profile"
    elif corruption == "wrong_period":
        analysis["ema"]["30"]["period"] = 90
    else:
        analysis["ema"]["676"]["status"] = "ready"
    with pytest.raises(ValidationError):
        ResearchPriceSnapshot.model_validate(body)


@pytest.mark.parametrize("bad", ["", "NaN", "1e1000000", [], {}])
def test_bad_raw_decimal_is_a_validation_error_not_an_uncaught_decimal_error(bad):
    payload = candle(0).model_dump(mode="json")
    payload["close"] = bad
    with pytest.raises(ValidationError):
        ResearchCandle.model_validate(payload)


def test_invalid_deflate_stream_has_the_same_explicit_archive_error(tmp_path):
    store = ResearchDocumentStore(tmp_path)
    digest = store.put(b'{"input":"exact"}')
    # A valid gzip header with the reserved DEFLATE block type reaches zlib,
    # unlike a truncated header; it must not escape as an unhandled 500.
    path = tmp_path / digest[:2] / (digest + ".json.gz")
    path.write_bytes(b"\x1f\x8b\x08\x00" + b"\x00" * 6 + b"\x07" + b"\x00" * 8)
    with pytest.raises(ValueError, match="research_document_missing_or_corrupt"):
        store.get(digest)


@pytest.mark.parametrize(
    "corruption", ["float", "other_close", "wrong_market", "wrong_id", "metadata", "missing"]
)
async def test_damaged_disposable_head_recovers_immutable_publication_without_writing(
    publisher, corruption
):
    series, snapshot = await published(publisher)
    key = price_cache_key(series)
    async with publisher.database.writer_session() as session:
        row = await MarketRepository(session).get_page_snapshot_cache(key)
        payload = copy.deepcopy(row.payload_json)
        if corruption == "missing":
            await session.delete(row)
        elif corruption == "metadata":
            row.meta_json = {"last_full_refresh_at": "not-a-date"}
        else:
            if corruption == "float":
                payload["analysis"]["close"] = 299.0
            elif corruption == "other_close":
                payload["analysis"]["close"] = "999999"
            elif corruption == "wrong_market":
                payload["analysis"]["series"]["asset"] = "ETH"
            else:
                payload["snapshot_id"] = "research-price:" + "0" * 64
            row.payload_json = payload
    statements = []
    engine = publisher.database._session_factory.kw["bind"].sync_engine

    def observe(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", observe)
    try:
        recovered, meta = await publisher.read(series)
    finally:
        event.remove(engine, "before_cursor_execute", observe)
    assert recovered == snapshot
    assert meta["expires_at"] is None
    assert meta["cache_error_code"] == (
        "research_price_cache_missing"
        if corruption == "missing"
        else "research_price_cache_invalid"
    )
    assert all(statement.lstrip().upper().startswith("SELECT") for statement in statements)
    assert any("LIMIT" in statement for statement in statements)
    async with publisher.database.session_factory() as session:
        assert (await session.get(EventStore, snapshot.snapshot_id)).payload == snapshot.model_dump(
            mode="json"
        )
        row = await MarketRepository(session).get_page_snapshot_cache(key)
        if corruption == "missing":
            assert row is None
        elif corruption == "metadata":
            assert row.meta_json == {"last_full_refresh_at": "not-a-date"}
        else:
            assert row.payload_json == payload


async def test_corrupt_immutable_publication_is_never_blessed_by_a_valid_looking_cache(publisher):
    series, snapshot = await published(publisher)
    async with publisher.database.writer_session() as session:
        row = await session.get(EventStore, snapshot.snapshot_id)
        body = copy.deepcopy(row.payload)
        body["analysis"]["close"] = "NaN"
        row.payload = body
    value, metadata = await publisher.read(series)
    assert value is None and metadata["cache_error_code"] == "research_price_cache_invalid"
    with pytest.raises(ValueError):
        await publisher.snapshot(snapshot.snapshot_id)


async def test_missing_cache_uses_only_correct_market_and_skips_invalid_newer_event(publisher):
    series, original = await published(publisher)
    source = history([candle(i) for i in range(202)])
    await publisher.refresh(series, client=Client(publisher, source))
    newer, _ = await publisher.read(series)
    async with publisher.database.writer_session() as session:
        await session.execute(delete(PageSnapshotCache))
        row = await session.get(EventStore, newer.snapshot_id)
        row.source = "unreviewed_source"
    recovered, _ = await publisher.read(series)
    assert recovered == original
    assert await publisher.read(series.model_copy(update={"product": "SWAP"})) == (None, {})


@pytest.mark.parametrize("kind", ["high", "open_candle", "series", "duplicate", "list"])
async def test_hash_valid_but_semantically_wrong_history_is_rejected(publisher, kind):
    _, snapshot = await published(publisher)
    content = json.loads(publisher.documents.get(snapshot.history_document))
    if kind == "high":
        content["candles"][0]["high"] = "1000000"
    elif kind == "open_candle":
        content["candles"][-1]["closed"] = False
    elif kind == "series":
        content["series"]["asset"] = "ETH"
    elif kind == "list":
        content = []
    body = json.dumps(content).encode()
    if kind == "duplicate":
        body = b'{"duplicate":1,"duplicate":2,' + body[1:]
    digest = publisher.documents.put(body)
    assert hashlib.sha256(publisher.documents.get(digest)).hexdigest() == digest
    broken = snapshot.model_copy(update={"history_document": digest})
    with pytest.raises(ValueError, match="research_archive"):
        await publisher.history(broken)


async def test_rest_recovers_lkg_and_reports_invalid_publication_as_503(api, monkeypatch):
    client, service, _ = api
    series, snapshot = await published(service.publications)
    async with service.publications.database.writer_session() as session:
        row = await MarketRepository(session).get_page_snapshot_cache(price_cache_key(series))
        row.payload_json = {"damaged": True}

    async def fail_refresh(*args, **kwargs):
        raise ValueError("offline fixture")

    monkeypatch.setattr(service.publications, "refresh", fail_refresh)
    view = await service.price(series)
    assert view.snapshot == snapshot and view.status == "stale_revalidating"
    assert view.source_error_code == "research_price_cache_invalid" and view.refresh
    response = await client.get("/api/v1/research/snapshots/" + snapshot.snapshot_id)
    assert response.status_code == 200
    async with service.publications.database.writer_session() as session:
        row = await session.get(EventStore, snapshot.snapshot_id)
        body = copy.deepcopy(row.payload)
        body["snapshot_id"] = "research-price:" + "0" * 64
        row.payload = body
    response = await client.get("/api/v1/research/snapshots/" + snapshot.snapshot_id)
    assert response.status_code == 503
    assert response.json()["detail"] == "research_publication_invalid"


@pytest.mark.parametrize("field", ["payload_json", "meta_json"])
async def test_explicit_refresh_repairs_nonmapping_cache_without_changing_fact(publisher, field):
    series, snapshot = await published(publisher)
    async with publisher.database.writer_session() as session:
        row = await MarketRepository(session).get_page_snapshot_cache(price_cache_key(series))
        setattr(row, field, [])
    result = await publisher.refresh(
        series, client=Client(publisher, history([candle(i) for i in range(200)]))
    )
    recovered, meta = await publisher.read(series)
    assert recovered == snapshot and result["status"] == "ready"
    assert result["previous_snapshot_id"] == snapshot.snapshot_id
    assert "cache_error_code" not in meta


async def test_refresh_does_not_publish_success_from_invalid_existing_fact(publisher):
    from app.integrations.okx_research import ResearchSourceError

    series, snapshot = await published(publisher)
    async with publisher.database.writer_session() as session:
        row = await session.get(EventStore, snapshot.snapshot_id)
        row.source = "unreviewed_source"
    with pytest.raises(ResearchSourceError, match="research_invalid_input_or_archive"):
        await publisher.refresh(
            series, client=Client(publisher, history([candle(i) for i in range(200)]))
        )
    assert (await publisher.read(series))[0] is None
    async with publisher.database.session_factory() as session:
        assert (await session.get(EventStore, snapshot.snapshot_id)).source == "unreviewed_source"


async def test_lost_cache_recovers_latest_transition_when_input_returns_to_older_id(publisher):
    series, original = await published(publisher)
    await publisher.refresh(
        series, client=Client(publisher, history([candle(i) for i in range(202)]))
    )
    revised, _ = await publisher.read(series)
    assert revised != original
    await publisher.refresh(
        series, client=Client(publisher, history([candle(i) for i in range(200)]))
    )
    # A full retrieval is needed to remove the two newer bars, just as when an
    # original input reappears after an exchange historical correction.
    async with publisher.database.writer_session() as session:
        row = await MarketRepository(session).get_page_snapshot_cache(price_cache_key(series))
        row.meta_json = {"last_full_refresh_at": "2020-01-01T00:00:00Z"}
    await publisher.refresh(
        series, client=Client(publisher, history([candle(i) for i in range(200)]))
    )
    assert (await publisher.read(series))[0] == original
    async with publisher.database.writer_session() as session:
        await session.execute(delete(PageSnapshotCache))
    recovered, meta = await publisher.read(series)
    assert recovered == original
    assert meta["change_attempt_id"].startswith("research-attempt:")
