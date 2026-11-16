"""Public fixture uses invented identifiers and amounts, never the private case."""

import csv
import hashlib
import io
import json
from datetime import UTC, datetime
from decimal import Inexact, localcontext

import pytest
from pydantic import ValidationError

from app.integrations import okx_strategy_statement as parser

KNOWN = datetime(2026, 10, 25, tzinfo=UTC)
ACCOUNT = hashlib.sha256(
    json.dumps(
        ["用户ID:invented-user", "synthetic"], ensure_ascii=False, separators=(",", ":")
    ).encode()
).hexdigest()
ROW = [
    "2026-10-24 08:00:00",
    "strategy-test",
    "order-test",
    "test-kind",
    "0.0001",
    "-0.00002",
    "USDT",
    "TEST-USDT",
    "1.000000000000000001",
    "100",
    "100.01",
    "0.01",
]


def document(row=None, header=None, metadata=None):
    text = io.StringIO(newline="")
    writer = csv.writer(text)
    writer.writerow(metadata if metadata is not None else ["用户ID:invented-user", "synthetic"])
    writer.writerow(header if header is not None else parser.HEADERS)
    writer.writerow(ROW if row is None else row)
    return io.BytesIO(text.getvalue().encode("utf-8-sig"))


def parse(stream, **kwargs):
    arguments = dict(
        expected_sha256=hashlib.sha256(stream.getvalue()).hexdigest(),
        expected_account_metadata_sha256=ACCOUNT,
        known_at=KNOWN,
        source_timezone="UTC+08:00",
    )
    arguments.update(kwargs)
    return list(parser.rows(stream, **arguments))


def test_preserves_reported_units_equation_and_distinct_knowledge_clock():
    source = document()
    with localcontext() as context:
        context.prec = 2
        context.traps[Inexact] = True
        row = parse(source)[0]
    assert not source.closed
    assert row.observed_at == datetime(2026, 10, 24, tzinfo=UTC)
    assert row.known_at == KNOWN and row.source_record_number == 3
    assert str(row.quantity_reported) == "1.000000000000000001"
    assert str(row.fee_reported) == "-0.00002"
    assert row.amount_scope == "statement_row_reported_balance"
    assert "fill_id" not in row.model_dump() and "price" not in row.model_dump()


@pytest.mark.parametrize(
    "change",
    [
        {"source_timezone": "UTC"},
        {"source_timezone": None},
        {"expected_sha256": "0" * 64},
        {"known_at": KNOWN.replace(tzinfo=None)},
        {"expected_account_metadata_sha256": "0" * 64},
    ],
)
def test_timezone_hash_and_knowledge_are_explicit(change):
    with pytest.raises(ValueError):
        parse(document(), **change)


@pytest.mark.parametrize(
    "index,value",
    [
        (0, "2026-10-24T08:00:00"),
        (0, "2026-1-1 00:00:00"),
        (0, "2026-12-01 08:00:00"),
        (1, ""),
        (2, ""),
        (5, "NaN"),
        (5, "1e-19"),
        (11, "0.02"),
        (6, "x" * 201),
    ],
)
def test_rejects_clock_identity_precision_and_balance_corruption(index, value):
    row = ROW.copy()
    row[index] = value
    with pytest.raises((ValueError, ValidationError)):
        parse(document(row))


def test_metadata_header_and_width_contracts_are_strict():
    with pytest.raises(ValueError, match="account_metadata_invalid"):
        parse(document(metadata=["unlabelled", "user"]))
    with pytest.raises(ValueError, match="header_contract_mismatch"):
        parse(document(header=["unsupported"]))
    with pytest.raises(ValueError, match="row_width_invalid"):
        parse(document(row=ROW[:-1]))


def test_changed_document_after_first_yield_cannot_be_published_as_valid():
    stream = document()
    iterator = parser.rows(
        stream,
        expected_sha256=hashlib.sha256(stream.getvalue()).hexdigest(),
        expected_account_metadata_sha256=ACCOUNT,
        known_at=KNOWN,
        source_timezone="UTC+08:00",
    )
    next(iterator)
    stream.seek(0, io.SEEK_END)
    stream.write(b"\n")
    with pytest.raises(ValueError, match="changed_during_parse"):
        next(iterator)


def test_iterator_cancel_does_not_close_archive_file_or_claim_completion():
    stream = document()
    iterator = parser.rows(
        stream,
        expected_sha256=hashlib.sha256(stream.getvalue()).hexdigest(),
        expected_account_metadata_sha256=ACCOUNT,
        known_at=KNOWN,
        source_timezone="UTC+08:00",
    )
    next(iterator)
    iterator.close()
    assert not stream.closed
