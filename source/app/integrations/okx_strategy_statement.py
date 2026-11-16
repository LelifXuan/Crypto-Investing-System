"""Strict streaming adapter for the supplied OKX strategy statement CSV shape.

No fills, funding classes, account equity, FX conversion or gross/net fee
assumptions are inferred. The immutable document SHA/row is the row identity;
an order ID is not an execution-fill ID. User-owned raw identifiers remain in
the local import DTO and must not appear in public fixtures or QA reports.
"""

import csv
import hashlib
import io
import json
from datetime import UTC, datetime, timedelta, timezone

from app.domain.execution.contracts import utc
from app.schemas.execution_statement import StrategyStatementRow

HEADERS = (
    "时间",
    "策略 ID",
    "订单 ID",
    "策略单类型",
    "手续费费率",
    "手续费",
    "币种名称",
    "币对名称",
    "交易量（每笔）",
    "交易前余额",
    "交易后余额",
    "余额变化",
)
SOURCE_ZONE = timezone(timedelta(hours=8))
MAX_ROWS = 1_000_000
MAX_CELL_CHARACTERS = 200


def rows(
    binary_stream, *, expected_sha256, expected_account_metadata_sha256, known_at, source_timezone
):
    """Read a seekable immutable document, hash-checking before and after yield.

    The caller must fully consume the iterator in a staging transaction before
    publishing observations. Close/cancel/parse failure must roll it back. The
    source timezone must be explicit; the file's header has no timezone column.
    """
    utc(known_at)
    if source_timezone != "UTC+08:00":
        raise ValueError("statement_source_timezone_required")
    if not binary_stream.seekable():
        raise ValueError("statement_seekable_document_required")
    binary_stream.seek(0)
    if hashlib.file_digest(binary_stream, "sha256").hexdigest() != expected_sha256:
        raise ValueError("statement_document_hash_mismatch")
    binary_stream.seek(0)
    text = io.TextIOWrapper(binary_stream, encoding="utf-8-sig", newline="")
    try:
        reader = csv.reader(text, strict=True)
        metadata = next(reader, None)
        if not metadata or len(metadata) != 2 or "用户ID:" not in metadata[0]:
            raise ValueError("statement_account_metadata_invalid")
        metadata_hash = hashlib.sha256(
            json.dumps(metadata, ensure_ascii=False, separators=(",", ":")).encode()
        ).hexdigest()
        if metadata_hash != expected_account_metadata_sha256:
            raise ValueError("statement_account_binding_mismatch")
        header = next(reader, None)
        if header is None or tuple(cell.lstrip("\ufeff").strip() for cell in header) != HEADERS:
            raise ValueError("statement_header_contract_mismatch")
        count = 0
        for record_number, raw in enumerate(reader, 3):
            if len(raw) != len(HEADERS):
                raise ValueError("statement_row_width_invalid")
            count += 1
            if count > MAX_ROWS:
                raise ValueError("statement_document_row_budget_exceeded")
            if any(len(cell) > MAX_CELL_CHARACTERS for cell in raw):
                raise ValueError("statement_cell_budget_exceeded")
            cells = [cell.lstrip("\ufeff").strip() for cell in raw]
            try:
                stamp = datetime.strptime(cells[0], "%Y-%m-%d %H:%M:%S")
            except ValueError as error:
                raise ValueError("statement_local_clock_invalid") from error
            # strptime accepts unpadded fields; the source contract is strict.
            if stamp.strftime("%Y-%m-%d %H:%M:%S") != cells[0]:
                raise ValueError("statement_local_clock_invalid")
            raw_json = json.dumps(cells, ensure_ascii=False, separators=(",", ":"))
            yield StrategyStatementRow(
                source_sha256=expected_sha256,
                source_record_number=record_number,
                content_sha256=hashlib.sha256(raw_json.encode()).hexdigest(),
                account_metadata_sha256=metadata_hash,
                observed_at=stamp.replace(tzinfo=SOURCE_ZONE).astimezone(UTC),
                known_at=known_at,
                strategy_id=cells[1],
                order_id=cells[2],
                strategy_type_reported=cells[3],
                fee_rate_reported=cells[4],
                fee_reported=cells[5],
                currency=cells[6],
                symbol_reported=cells[7],
                quantity_reported=cells[8],
                balance_before_reported=cells[9],
                balance_after_reported=cells[10],
                balance_change_reported=cells[11],
            )
        if not count:
            raise ValueError("statement_empty_document")
    finally:
        # Do not close a file owned by the upload/archive layer.
        text.detach()
    binary_stream.seek(0)
    if hashlib.file_digest(binary_stream, "sha256").hexdigest() != expected_sha256:
        raise ValueError("statement_document_changed_during_parse")
