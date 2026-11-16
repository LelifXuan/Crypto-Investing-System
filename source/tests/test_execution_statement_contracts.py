"""Statement import contracts are not fills, PnL, or verified venue facts."""

from datetime import timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError
from test_okx_strategy_statement import KNOWN, document, parse

from app.schemas.execution_import import body_hash
from app.schemas.execution_statement import (
    StatementBatchImport,
    StatementImportReceipt,
    StatementObservationCursor,
    StatementObservationPage,
    StatementObservationRead,
    statement_row_hash,
)


def row():
    return parse(document())[0]


def stored(**changes):
    original = row()
    values = dict(
        fact_id="statement:test",
        sequence=1,
        account_id="a",
        recorded_by="u",
        known_at=KNOWN + timedelta(hours=1),
        row=original,
        row_body_hash=statement_row_hash(original),
        row_payload_hash=body_hash(original),
    )
    values.update(changes)
    return StatementObservationRead.model_validate(values)


def test_identity_is_stable_across_reparse_but_not_across_reported_content():
    original = row()
    later = original.model_copy(update={"known_at": KNOWN + timedelta(days=1)})
    assert statement_row_hash(original) == statement_row_hash(later)
    altered = original.model_copy(update={"symbol_reported": "another-symbol"})
    assert statement_row_hash(original) != statement_row_hash(altered)
    observation = stored()
    assert observation.row.known_at == KNOWN
    assert observation.known_at > observation.row.known_at
    assert observation.model_dump(mode="json")["row"]["quantity_reported"] == "1.000000000000000001"
    assert observation.source_validation == "importer_asserted"
    assert not {"fill_id", "side", "price", "pnl"} & observation.model_dump().keys()


@pytest.mark.parametrize(
    "change", ["source", "account", "duplicate", "empty", "oversized", "server_clock"]
)
def test_batch_is_bounded_single_source_and_has_no_authoritative_clock_field(change):
    first = row()
    second = first.model_copy(update={"source_record_number": 4})
    values = dict(request_id=uuid4(), account_id="a", rows=[first, second])
    if change == "source":
        values["rows"][1] = second.model_copy(update={"source_sha256": "f" * 64})
    elif change == "account":
        values["rows"][1] = second.model_copy(update={"account_metadata_sha256": "f" * 64})
    elif change == "duplicate":
        values["rows"] = [first, first]
    elif change == "empty":
        values["rows"] = []
    elif change == "oversized":
        values["rows"] = [first] * 1001
    else:
        values["known_at"] = KNOWN
    with pytest.raises(ValidationError):
        StatementBatchImport.model_validate(values)


@pytest.mark.parametrize("change", ["hash", "row_clock", "clock", "verified", "float", "naive"])
def test_observation_rejects_tampering_unproven_validation_and_bad_clocks(change):
    values = stored().model_dump(mode="json")
    if change == "hash":
        values["row_body_hash"] = "f" * 64
    elif change == "row_clock":
        values["row"]["known_at"] = (KNOWN - timedelta(minutes=1)).isoformat()
    elif change == "clock":
        values["known_at"] = (KNOWN - timedelta(hours=1)).isoformat()
    elif change == "verified":
        values["source_validation"] = "verified"
    elif change == "float":
        values["row"]["fee_reported"] = 0.1
    else:
        values["known_at"] = "2026-10-25T01:00:00"
    with pytest.raises(ValidationError):
        StatementObservationRead.model_validate(values)


@pytest.mark.parametrize("change", ["account", "market_cutoff", "knowledge_cutoff"])
def test_page_checks_account_and_separate_report_knowledge_cutoffs(change):
    item = stored()
    values = dict(account_id="a", as_of=KNOWN, known_as_of=item.known_at, items=[item])
    if change == "account":
        values["account_id"] = "b"
    elif change == "market_cutoff":
        values["as_of"] = item.row.observed_at - timedelta(seconds=1)
    else:
        values["known_as_of"] = item.known_at - timedelta(seconds=1)
    with pytest.raises(ValidationError):
        StatementObservationPage.model_validate(values)


def test_cursor_fences_later_rows_and_does_not_merge_knowledge_with_report_cutoff():
    values = dict(
        tenant_key="f" * 64,
        account_id="a",
        as_of=KNOWN,
        known_as_of=KNOWN + timedelta(days=1),
        fence_sequence=5,
        after_sequence=2,
    )
    cursor = StatementObservationCursor.model_validate(values)
    assert cursor.as_of != cursor.known_as_of
    with pytest.raises(ValidationError):
        StatementObservationCursor.model_validate({**values, "after_sequence": 6})
    for version in (True, 1.0, 2):
        with pytest.raises(ValidationError):
            StatementObservationCursor.model_validate({**values, "version": version})


def test_page_rejects_repeated_or_out_of_order_sequences():
    item = stored()
    base = dict(account_id="a", as_of=KNOWN, known_as_of=item.known_at)
    with pytest.raises(ValidationError):
        StatementObservationPage(**base, items=(item, item))
    with pytest.raises(ValidationError):
        StatementObservationPage(**base, items=(stored(sequence=2), item))


@pytest.mark.parametrize(
    "change",
    [
        "conflict_writes",
        "duplicate_creates",
        "created_zero",
        "wrong_count",
        "duplicate_ids",
        "bad_rows",
        "float",
    ],
)
def test_receipt_cannot_claim_partial_conflict_or_fabricate_counts(change):
    values = dict(
        request_id=uuid4(),
        status="created",
        accepted_at=KNOWN,
        recorded_by="u",
        created_count=1,
        duplicate_count=0,
        fact_ids=["statement:a"],
    )
    if change == "conflict_writes":
        values.update(status="conflict", conflict_rows=[3])
    elif change == "duplicate_creates":
        values["status"] = "duplicate"
    elif change == "created_zero":
        values.update(created_count=0, duplicate_count=1)
    elif change == "wrong_count":
        values["created_count"] = 2
    elif change == "duplicate_ids":
        values.update(created_count=2, fact_ids=["statement:a", "statement:a"])
    elif change == "bad_rows":
        values.update(status="conflict", created_count=0, fact_ids=[], conflict_rows=[2])
    else:
        values["created_count"] = 1.0
    with pytest.raises(ValidationError):
        StatementImportReceipt.model_validate(values)


def test_atomic_conflict_receipt_and_mixed_created_duplicate_receipt_are_valid():
    base = dict(request_id=uuid4(), accepted_at=KNOWN, recorded_by="u")
    conflict = StatementImportReceipt(
        **base,
        status="conflict",
        created_count=0,
        duplicate_count=0,
        fact_ids=(),
        conflict_rows=(3, 4),
    )
    assert conflict.conflict_rows == (3, 4)
    result = StatementImportReceipt(
        **base,
        status="created",
        created_count=1,
        duplicate_count=1,
        fact_ids=("statement:a", "statement:b"),
    )
    assert result.created_count + result.duplicate_count == 2
