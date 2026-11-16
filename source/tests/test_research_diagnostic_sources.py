"""Actual SQLite publications and hash-addressed archives, with no live requests."""

from datetime import timedelta

import pytest
from pydantic import ValidationError
from sqlalchemy import event, select
from test_research_strategy_sources import END, READ, publish
from test_research_strategy_sources import publications as source_publications

from app.db.models.eventing import EventStore
from app.schemas.research_diagnostic import DiagnosticInputReceipt, DiagnosticSourceSelection
from app.services.research_diagnostic_sources import load_diagnostic_sources


@pytest.fixture
async def publications(tmp_path):
    async for service in source_publications.__wrapped__(tmp_path):
        yield service


def selection(snapshot, **changes):
    return DiagnosticSourceSelection.model_validate(
        dict(series=snapshot.analysis.series, snapshot_id=snapshot.snapshot_id) | changes
    )


async def test_verified_archives_keep_actual_clocks_and_issue_only_selects(publications):
    trigger, primary = await publish(publications, "4h"), await publish(publications, "1d")
    engine = publications.database.session_factory.kw["bind"].sync_engine
    statements = []

    def observe(_conn, _cursor, statement, _params, _context, _many):
        statements.append(statement.strip().split()[0].upper())

    event.listen(engine, "before_cursor_execute", observe)
    try:
        result = await load_diagnostic_sources(
            publications, [selection(trigger), selection(primary)], as_of=READ
        )
    finally:
        event.remove(engine, "before_cursor_execute", observe)
    assert statements and set(statements) == {"SELECT"}
    assert len(result.sources) == 2 and result.errors == {}
    for snapshot, receipt in zip((trigger, primary), result.receipts, strict=True):
        source = result.sources[snapshot.analysis.series.key]
        assert receipt.status == "verified"
        assert source.history == await publications.history(snapshot)
        assert source.published_at == source.ingested_at == END + timedelta(seconds=1)
        assert source.history.received_at == END
        assert source.price_formula_version == snapshot.analysis.formula_version
        assert receipt.source_known_at == END + timedelta(seconds=1) > END
        assert receipt.history_document == snapshot.history_document
        assert result.references[source.history.series.key] == snapshot.snapshot_id


async def test_missing_future_known_and_wrong_scope_are_retained_as_unknown(publications):
    root = await publish(publications, "4h")
    future = await load_diagnostic_sources(publications, [selection(root)], as_of=END)
    missing = await load_diagnostic_sources(
        publications, [selection(root, snapshot_id="research-price:" + "f" * 64)], as_of=READ
    )
    wrong = await load_diagnostic_sources(
        publications,
        [selection(root, series=root.analysis.series.model_copy(update={"asset": "ETH"}))],
        as_of=READ,
    )
    for result in (future, missing, wrong):
        assert not result.sources and len(result.receipts) == 1
        assert result.receipts[0].status == "unavailable"
        assert result.receipts[0].source_known_at is None
        assert result.references
    assert (
        list(future.errors.values())
        == list(missing.errors.values())
        == ["source_snapshot_not_known"]
    )
    assert list(wrong.errors.values()) == ["source_snapshot_scope_mismatch"]


@pytest.mark.parametrize("corruption", ["derived_value", "document_bytes", "ingest_clock"])
async def test_unreproducible_or_not_yet_ingested_inputs_never_become_sources(
    publications, corruption
):
    root = await publish(publications, "4h")
    if corruption == "document_bytes":
        path = publications.documents._path(root.history_document)
        path.write_bytes(b"invalid gzip fixture")
    else:
        async with publications.database.writer_session() as session:
            row = await session.get(EventStore, root.snapshot_id)
            if corruption == "ingest_clock":
                row.ts_ingest = READ + timedelta(seconds=1)
            else:
                row.payload = dict(row.payload) | {
                    "analysis": dict(row.payload["analysis"], atr_14="999")
                }
    result = await load_diagnostic_sources(publications, [selection(root)], as_of=READ)
    assert not result.sources and result.receipts[0].status == "unavailable"
    # A clock changed without changing the immutable payload is itself corrupt,
    # rather than a valid later publication that simply misses the cutoff.
    assert list(result.errors.values()) == ["source_archive_not_reproducible"]


async def test_missing_one_archive_does_not_discard_other_scope(publications):
    trigger, primary = await publish(publications, "4h"), await publish(publications, "1d")
    publications.documents._path(trigger.history_document).unlink()
    result = await load_diagnostic_sources(
        publications, [selection(trigger), selection(primary)], as_of=READ
    )
    assert set(result.sources) == {primary.analysis.series.key}
    assert result.errors == {trigger.analysis.series.key: "source_archive_not_reproducible"}
    assert [receipt.status for receipt in result.receipts] == ["unavailable", "verified"]
    # Reading did not add publications, jobs, outbox entries or replacement roots.
    async with publications.database.session_factory() as session:
        assert len((await session.scalars(select(EventStore))).all()) == 2


async def test_duplicate_scopes_rejected_before_reading(publications):
    root = await publish(publications, "4h")
    with pytest.raises(ValueError, match="source_selections_invalid"):
        await load_diagnostic_sources(publications, [selection(root)] * 2, as_of=READ)


@pytest.mark.parametrize(
    "fields",
    [
        dict(status="verified"),
        dict(status="unavailable"),
        dict(status="unavailable", reason="missing", source_known_at=READ),
    ],
)
def test_receipt_cannot_claim_verification_without_archive_clock_or_hide_unknown(fields):
    with pytest.raises(ValidationError):
        DiagnosticInputReceipt(
            selection=dict(
                series=dict(asset="BTC", product="SPOT", timeframe="4h"),
                snapshot_id="research-price:" + "a" * 64,
            ),
            **fields,
        )
