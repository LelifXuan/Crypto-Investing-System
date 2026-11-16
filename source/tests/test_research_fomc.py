"""Registered compatibility facts: synthetic corruption and native fixture replay."""

import hashlib
import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from test_research_publication import publisher as publisher
from test_research_workbench_api import api as api

from app.db.models.eventing import EventStore
from app.integrations.macro_public_parser import MacroSourceError
from app.integrations.registered_fomc_parser import registered_policy_fact as policy_fact
from app.repositories.research_documents import ResearchDocumentStore
from app.services.research_fomc_reader import registered_fomc

ROOT = Path(r"E:/Personal/Research/Crypto Investing System/source/tests/fixtures/macro")
KNOWN = datetime(2026, 10, 21, 13, 23, 3, 859291, tzinfo=UTC)


def identity(payload):
    value = {
        k: v for k, v in payload.items() if k not in {"fact_id", "available_at", "recorded_at"}
    }
    return (
        "fomc-release:"
        + hashlib.sha256(
            json.dumps(
                value,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode()
        ).hexdigest()
    )


@pytest.fixture
def registered(tmp_path):
    # Current original fixture is official HTML. Previous decision below is an
    # explicitly synthetic date/rate transformation, not a new historical fact.
    html = (ROOT / "fed-statement.html").read_text(encoding="utf-8")
    previous = (
        html.replace("September 16, 2026", "July 29, 2026")
        .replace("decided to raise the target range", "decided to maintain the target range")
        .replace("to 3-3/4 to 4 percent", "at 3-1/2 to 3-3/4 percent")
    )
    previous = previous.replace("by 1/4 percentage point<strong> </strong>", "").replace(
        "to 3-3/4<strong> </strong>to 4 percent",
        "at 3-1/2<strong> </strong>to 3-3/4 percent",
    )
    docs = ResearchDocumentStore(tmp_path / "documents")
    raw = dict(
        local_date="2026-09-16",
        published_at="2026-09-16T18:00:00+00:00",
        source_url="https://www.federalreserve.gov/newsevents/pressreleases/monetary20260916a.htm",
        lower="3.75",
        upper="4",
        action="raise",
        source_excerpt=(
            "The Committee decided to raise the target range for the federal funds rate "
            "by 1/4 percentage point to 3-3/4 to 4 percent"
        ),
        document_sha256=docs.put(html.encode()),
        previous_lower="3.5",
        previous_upper="3.75",
        previous_source_url="https://www.federalreserve.gov/newsevents/pressreleases/monetary20260729a.htm",
        previous_document_sha256=docs.put(previous.encode()),
        change_basis_points="25.00",
        unit="percentage_points",
        available_at=KNOWN.isoformat(),
        recorded_at=KNOWN.isoformat(),
    )
    # Match the exact official sentence without inventing case or extra wording.
    import re

    from app.integrations.macro_public_parser import plain

    raw["source_excerpt"] = re.search(
        r"[Tt]he Committee decided to raise the target range for the federal funds rate .*?percent",
        plain(html),
    ).group(0)
    raw["fact_id"] = identity(raw)
    row = EventStore(
        event_id=raw["fact_id"],
        event_type="macro.fomc.release.v1",
        schema_version=1,
        source="federal_reserve",
        partition_key="macro:fomc:2026-09-16",
        idempotency_key=raw["fact_id"],
        ts_event=datetime(2026, 9, 16, 18, tzinfo=UTC),
        ts_ingest=KNOWN,
        payload=raw,
    )
    return row, docs


def test_registered_fact_separates_knowledge_from_release_and_reparses_documents(
    registered,
):
    row, docs = registered
    result = registered_fomc(row, docs, as_of=KNOWN)
    assert result.change_basis_points == 25
    assert result.available_at == result.recorded_at == KNOWN
    assert registered_fomc(row, docs, as_of=KNOWN - timedelta(microseconds=1)) is None


@pytest.mark.parametrize(
    "fault",
    [
        "identity",
        "source",
        "partition",
        "clock",
        "change",
        "action",
        "excerpt",
        "native_range",
        "native_previous",
        "future_previous",
        "float",
        "extra",
    ],
)
def test_tampered_registered_facts_and_original_document_mismatches_are_rejected(registered, fault):
    original, docs = registered
    row = deepcopy(original)
    p = row.payload
    if fault == "identity":
        row.event_id = "fomc-release:" + "0" * 64
    elif fault == "source":
        row.source = "unverified"
    elif fault == "partition":
        row.partition_key = "macro:fomc:other"
    elif fault == "clock":
        p["available_at"] = "2026-09-01T00:00:00Z"
    elif fault == "change":
        p["change_basis_points"] = "0"
    elif fault == "action":
        p["action"] = "lower"
    elif fault == "excerpt":
        p["source_excerpt"] = "An invented sentence"
    elif fault == "native_range":
        p.update(lower="4", upper="4.25", change_basis_points="50")
    elif fault == "native_previous":
        p.update(
            previous_document_sha256=p["document_sha256"],
            previous_lower="3.25",
            previous_upper="3.5",
            change_basis_points="50",
        )
    elif fault == "future_previous":
        p["previous_source_url"] = p["source_url"]
    elif fault == "float":
        p["lower"] = 3.75
    else:
        p["surprise"] = "up"
    if fault not in {"identity", "source", "partition"}:
        row.event_id = row.idempotency_key = p["fact_id"] = identity(p)
    with pytest.raises((ValueError, TypeError)):
        registered_fomc(row, docs, as_of=KNOWN)
    assert (
        original.payload != p
        or row.event_id != original.event_id
        or row.source != original.source
        or row.partition_key != original.partition_key
    )


@pytest.mark.parametrize("case", ["The", "the"])
def test_official_policy_sentence_accepts_both_initial_cases(case):
    html = (ROOT / "fed-statement.html").read_text(encoding="utf-8")
    html = html.replace("The Committee decided", case + " Committee decided")
    fact, _ = policy_fact(
        html,
        dict(
            url="https://www.federalreserve.gov/newsevents/pressreleases/monetary20260916a.htm",
            published_at=datetime(2026, 9, 16, 18, tzinfo=UTC),
        ),
        received_at=KNOWN,
    )
    assert str(fact.values["lower"]) == "3.75" and str(fact.values["upper"]) == "4"


def test_mixed_case_duplicate_policy_sentences_remain_ambiguous():
    html = (ROOT / "fed-statement.html").read_text(encoding="utf-8")
    import re

    from app.integrations.macro_public_parser import plain

    sentence = re.search(r"The Committee decided .*?percent[.;,]", plain(html)).group(0)
    altered, count = re.subn(
        r'(<div\b[^>]*id="lastUpdate")',
        lambda match: (
            "<p>" + sentence.replace("The Committee", "the Committee") + "</p>" + match[1]
        ),
        html,
        count=1,
    )
    assert count == 1 and altered != html
    html = altered
    with pytest.raises(MacroSourceError, match="unknown_or_ambiguous"):
        policy_fact(
            html,
            dict(
                url="https://www.federalreserve.gov/newsevents/pressreleases/monetary20260916a.htm",
                published_at=datetime(2026, 9, 16, 18, tzinfo=UTC),
            ),
            received_at=KNOWN,
        )


def test_registered_reparse_has_its_own_version_and_preserves_legacy_parser():
    from app.integrations.macro_public_parser import policy_fact as legacy_policy_fact

    html = (ROOT / "fed-statement.html").read_text(encoding="utf-8")
    statement = dict(
        url="https://www.federalreserve.gov/newsevents/pressreleases/monetary20260916a.htm",
        published_at=datetime(2026, 9, 16, 18, tzinfo=UTC),
    )
    legacy, legacy_raw = legacy_policy_fact(html, statement, received_at=KNOWN)
    current, current_raw = policy_fact(html, statement, received_at=KNOWN)
    assert legacy.formula_version == "fed-policy-document-v1"
    assert current.formula_version == "registered-fomc-document-v1"
    assert legacy.values == current.values
    legacy_data, current_data = json.loads(legacy_raw), json.loads(current_raw)
    assert legacy_data.pop("parser_version") != current_data.pop("parser_version")
    assert legacy_data == current_data
    lower = html.replace("The Committee decided", "the Committee decided")
    with pytest.raises(MacroSourceError, match="unknown_or_ambiguous"):
        legacy_policy_fact(lower, statement, received_at=KNOWN)
    assert policy_fact(lower, statement, received_at=KNOWN)[0].values == legacy.values


@pytest.mark.asyncio
async def test_history_read_is_known_time_bounded_read_only_and_reports_corrupt_rows(
    registered, publisher
):
    from sqlalchemy import func, select

    from app.db.models.eventing import EventOutbox
    from app.services.research_fomc_reader import FomcHistoryService

    row, docs = registered
    async with publisher.database.writer_session() as session:
        session.add(row)
    service = FomcHistoryService(publisher.database, docs)
    assert (await service.read(as_of=KNOWN - timedelta(microseconds=1))).status == "missing"
    result = await service.read(as_of=KNOWN)
    assert result.status == "ready" and len(result.records) == 1 and not result.truncated
    # An invalid later immutable event stays visible as a source issue, while
    # a valid earlier event is retained. This simulates corruption in QA only.
    bad = EventStore(
        event_id="fomc-release:" + "f" * 64,
        event_type="macro.fomc.release.v1",
        schema_version=1,
        source="federal_reserve",
        partition_key="macro:fomc:invalid",
        ts_event=row.ts_event,
        ts_ingest=KNOWN,
        payload={},
    )
    async with publisher.database.writer_session() as session:
        session.add(bad)
    result = await service.read(as_of=KNOWN)
    assert result.status == "partial" and len(result.records) == len(result.issues) == 1
    assert result.issues[0].fact_id == bad.event_id
    async with publisher.database.session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(EventStore)) == 2
        assert await session.scalar(select(func.count()).select_from(EventOutbox)) == 0


@pytest.mark.asyncio
async def test_legacy_iso_sqlite_spelling_keeps_exact_microsecond_cutoff(registered, publisher):
    from sqlalchemy import text

    from app.services.research_fomc_reader import FomcHistoryService

    row, docs = registered
    async with publisher.database.writer_session() as session:
        # Append exactly as the old importer did; no fact UPDATE is involved.
        await session.execute(
            text(
                "INSERT INTO event_store(event_id,event_type,schema_version,source,partition_key,"
                "idempotency_key,ts_event,ts_ingest,payload) "
                "VALUES (:id,:type,1,:source,:partition,:id,:event,:known,:payload)"
            ),
            dict(
                id=row.event_id,
                type=row.event_type,
                source=row.source,
                partition=row.partition_key,
                event=row.ts_event.isoformat(),
                known=row.ts_ingest.isoformat(),
                payload=json.dumps(row.payload),
            ),
        )
    service = FomcHistoryService(publisher.database, docs)
    exact = await service.read(as_of=KNOWN)
    assert exact.status == "ready" and len(exact.records) == 1
    before = await service.read(as_of=KNOWN - timedelta(microseconds=1))
    assert before.status == "missing" and not before.records


@pytest.mark.asyncio
async def test_fomc_history_api_roles_cutoffs_openapi_and_no_jobs(api, registered):
    from test_research_temporal import counts

    from app.api.dependencies import CurrentUser, get_current_user

    client, workbench, app = api
    row, _ = registered
    async with workbench.publications.database.writer_session() as session:
        session.add(row)
    before = await counts(workbench.publications)
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="viewer",
        tenant_id="local",
        username="viewer",
        roles=["viewer"],
        is_active=True,
    )
    response = await client.get(
        "/api/v1/research/fomc-history", params=dict(as_of=KNOWN.isoformat())
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "ready" and len(response.json()["records"]) == 1
    earlier = await client.get(
        "/api/v1/research/fomc-history",
        params=dict(as_of=(KNOWN - timedelta(microseconds=1)).isoformat()),
    )
    assert earlier.status_code == 200 and earlier.json()["status"] == "missing"
    for bad in (KNOWN.replace(tzinfo=None), KNOWN + timedelta(days=10000)):
        assert (
            await client.get("/api/v1/research/fomc-history", params=dict(as_of=bad.isoformat()))
        ).status_code == 422
    assert "/api/v1/research/fomc-history" in app.openapi()["paths"]
    assert await counts(workbench.publications) == before
    assert not workbench.jobs._jobs


async def store_registered(publisher, registered):
    row, documents = registered
    for name in ("document_sha256", "previous_document_sha256"):
        digest = row.payload[name]
        assert publisher.documents.put(documents.get(digest)) == digest
    async with publisher.database.writer_session() as session:
        session.add(row)
    return row


@pytest.mark.asyncio
async def test_fomc_context_keeps_release_first_knowledge_and_missing_prices_separate(
    publisher, registered
):
    from test_research_temporal import counts

    from app.services.research_fomc_context import FomcMarketContextService

    row = await store_registered(publisher, registered)
    before = await counts(publisher)
    service = FomcMarketContextService(publisher, clock=lambda: KNOWN)
    result = await service.read(
        asset="BTC",
        product="SPOT",
        as_of=KNOWN,
        previous_as_of=KNOWN - timedelta(microseconds=1),
    )
    assert not result.previous.events
    assert result.current.events[0].decision.fact_id == row.event_id
    assert result.current.events[0].decision.published_at < KNOWN
    assert [r.status for r in result.current.events[0].reactions] == [
        "source_unavailable",
        "source_unavailable",
    ]
    assert all(r.percent_change is None for r in result.current.events[0].reactions)
    assert await counts(publisher) == before


@pytest.mark.asyncio
async def test_fomc_context_binds_each_native_price_publication_and_rejects_other_market(
    publisher, registered
):
    from test_research_macro_analysis import add_prices
    from test_research_temporal import counts

    from app.services.research_fomc_context import FomcMarketContextService
    from app.services.research_macro_analysis import MacroAnalysisError

    await store_registered(publisher, registered)
    close = datetime(2026, 9, 20, tzinfo=UTC)
    four, _ = await add_prices(publisher, at=KNOWN, timeframe="4h", close=close)
    day, _ = await add_prices(publisher, at=KNOWN, timeframe="1d", close=close)
    service = FomcMarketContextService(publisher, clock=lambda: KNOWN)
    arguments = dict(
        asset="BTC",
        product="SPOT",
        as_of=KNOWN,
        four_hour_snapshot_id=four.snapshot_id,
        day_snapshot_id=day.snapshot_id,
    )
    before = await counts(publisher)
    result = await service.read(**arguments)
    reactions = result.current.events[0].reactions
    assert [r.status for r in reactions] == ["observed", "observed"]
    assert [r.snapshot_id for r in reactions] == [four.snapshot_id, day.snapshot_id]
    assert all(r.source_published_at == KNOWN for r in reactions)
    assert all(r.percent_change == 0 for r in reactions)
    with pytest.raises(MacroAnalysisError, match="price_scope_invalid"):
        await service.read(**{**arguments, "product": "SWAP"})
    assert await counts(publisher) == before


@pytest.mark.asyncio
async def test_fomc_context_api_is_read_only_and_does_not_turn_no_fact_into_market_direction(api):
    from test_research_temporal import counts

    client, workbench, app = api
    before = await counts(workbench.publications)
    response = await client.get(
        "/api/v1/research/fomc-context/BTC",
        params={"product": "SPOT", "as_of": KNOWN.isoformat()},
    )
    assert response.status_code == 200
    assert response.json()["current"]["events"] == []
    assert "direction" not in response.json()
    assert set(app.openapi()["paths"]["/api/v1/research/fomc-context/{asset}"]) == {"get"}
    assert await counts(workbench.publications) == before
    assert not workbench.jobs._jobs


@pytest.mark.asyncio
async def test_history_document_reparse_keeps_async_request_thread_free(
    publisher, registered, monkeypatch
):
    from threading import get_ident

    from app.services.research_fomc_reader import FomcHistoryService

    row, documents = registered
    async with publisher.database.writer_session() as session:
        session.add(row)
    request_thread = get_ident()
    original = documents.get
    calls = []

    def checked_read(digest):
        assert get_ident() != request_thread
        calls.append(digest)
        return original(digest)

    monkeypatch.setattr(documents, "get", checked_read)
    result = await FomcHistoryService(publisher.database, documents).read(as_of=KNOWN)
    assert result.status == "ready"
    assert calls == [row.payload["document_sha256"], row.payload["previous_document_sha256"]]


async def store_import_packet(publisher, registered, fault=None):
    row = await store_registered(publisher, registered)
    migration = publisher.documents.put(b"synthetic QA migration source")
    html = publisher.documents.get(row.payload["document_sha256"]).decode() + "\n"
    extra = publisher.documents.put(html.encode())
    packet = dict(
        schema_version="fomc-history-input-v1",
        migration_source_document_sha256=migration,
        provenance="Synthetic packet; one extra source body is reachable only through the import.",
        documents=[
            dict(
                html=html,
                action=row.payload["action"],
                lower=row.payload["lower"],
                upper=row.payload["upper"],
                source_url=row.payload["source_url"],
                published_at=row.payload["published_at"],
                received_at=row.payload["available_at"],
            )
        ],
    )
    if fault == "mismatched_values":
        packet["documents"][0].update(lower="8", upper="9")
    raw = json.dumps(packet)
    if fault == "duplicate_key":
        raw = '{"provenance":"duplicate",' + raw[1:]
    digest = publisher.documents.put(raw.encode())
    payload = dict(
        packet_sha256=digest,
        fact_ids=[row.event_id],
        calendar_event_ids=["synthetic-calendar"],
        recorded_at=KNOWN.isoformat(),
    )
    async with publisher.database.writer_session() as session:
        session.add(
            EventStore(
                event_id="fomc-import:" + "1" * 64,
                event_type="macro.fomc.unknown.v1"
                if fault == "unknown_event"
                else "macro.fomc.import.v1",
                schema_version=2 if fault == "storage_version" else 1,
                source="federal_reserve",
                partition_key="macro:fomc:import",
                ts_event=KNOWN,
                ts_ingest=KNOWN,
                payload=payload,
            )
        )
    if fault == "missing_packet":
        publisher.documents._path(digest).unlink()
    return {
        digest,
        migration,
        extra,
        row.payload["document_sha256"],
        row.payload["previous_document_sha256"],
    }


@pytest.mark.asyncio
async def test_inventory_protects_fomc_packet_migration_and_packet_only_html(publisher, registered):
    from test_research_temporal import counts

    from app.services.research_archive_inventory import inventory_archive

    digests = await store_import_packet(publisher, registered)
    before = await counts(publisher)
    database = Path(publisher.database.session_factory.kw["bind"].url.database)
    report = inventory_archive(database, publisher.documents.root, now=KNOWN)
    assert not report.issues
    assert report.event_type_counts["macro.fomc.release.v1"] == 1
    assert report.event_type_counts["macro.fomc.import.v1"] == 1
    assert {item.sha256 for item in report.objects if item.status == "protected"} == digests
    assert await counts(publisher) == before


@pytest.mark.parametrize(
    "fault",
    ["missing_packet", "mismatched_values", "duplicate_key", "unknown_event", "storage_version"],
)
@pytest.mark.asyncio
async def test_inventory_blocks_unverifiable_or_unknown_fomc_imports(publisher, registered, fault):
    from app.services.research_archive_inventory import inventory_archive

    await store_import_packet(publisher, registered, fault)
    report = inventory_archive(
        Path(publisher.database.session_factory.kw["bind"].url.database),
        publisher.documents.root,
        now=KNOWN,
    )
    assert report.status == "blocked" and report.issues
    assert any(
        item.code
        in {
            "invalid_reference_root",
            "fomc_import_packet_unavailable",
            "unknown_research_event_type",
        }
        for item in report.issues
    )
