"""Validate the whole server capture before handing facts to reconstruction.

Digest integrity is not exchange authentication or coverage proof. Captures are
server-owned: no public request accepts a client-built packet, seal or PnL.
"""

import json
from dataclasses import asdict

from app.schemas.execution_capture import (
    CAPTURE_VERSION,
    CaptureHeader,
    CaptureSeal,
    CompleteExecutionCapture,
    ReadFences,
)
from app.schemas.execution_cash import StoredCashEvent
from app.schemas.execution_import import StoredFill, body_hash, canonical


def encoded_size(value):
    return len(json.dumps(canonical(value), ensure_ascii=True, separators=(",", ":")).encode())


def verify_execution_capture(capture):
    if not isinstance(capture, CompleteExecutionCapture):
        raise ValueError("capture_complete_object_required")
    header, seal = capture.header, capture.seal
    if (
        not isinstance(header, CaptureHeader)
        or not isinstance(seal, CaptureSeal)
        or not isinstance(header.fences, ReadFences)
    ):
        raise ValueError("capture_complete_packet_types_required")
    if header.version != CAPTURE_VERSION:
        raise ValueError("capture_version_unsupported")
    numbers = (
        *asdict(header.fences).values(),
        seal.fill_count,
        seal.cash_count,
        seal.accounted_bytes,
    )
    if any(type(value) is not int or value < 0 for value in numbers):
        raise ValueError("capture_boundary_counts_invalid")
    if (
        header.read_completeness_only is not True
        or header.source_coverage_verified is not False
        or seal.read_complete is not True
        or seal.source_coverage_verified is not False
    ):
        raise ValueError("capture_completeness_scope_invalid")
    values = asdict(header)
    values["header_hash"] = ""
    if body_hash(values) != header.header_hash or seal.header_hash != header.header_hash:
        raise ValueError("capture_header_digest_mismatch")
    if header.account_id != header.plan.account_id or header.captured_at < header.plan.known_as_of:
        raise ValueError("capture_header_scope_invalid")
    if seal.fill_count != len(capture.fills) or seal.cash_count != len(capture.cash_events):
        raise ValueError("capture_seal_count_mismatch")
    digest, size = header.header_hash, encoded_size(asdict(header))
    for kind, rows, model, lower, fence in (
        ("FILLS", capture.fills, StoredFill, header.fills_after, header.fences.fills),
        ("CASH", capture.cash_events, StoredCashEvent, header.cash_after, header.fences.cash),
    ):
        seen_ids, seen_keys, after = set(), set(), 0
        for row in rows:
            if not isinstance(row, model):
                raise ValueError("capture_fact_type_invalid")
            row = model.model_validate(canonical(row))
            fact = row.fill if kind == "FILLS" else row.event
            at = fact.executed_at if kind == "FILLS" else fact.effective_at
            key = (fact.source, fact.account_id, fact.fill_id if kind == "FILLS" else fact.event_id)
            if (
                fact.account_id != header.account_id
                or row.known_at > header.plan.known_as_of
                or not lower < at <= header.plan.period_end
                or not after < row.sequence <= fence
            ):
                raise ValueError("capture_fact_scope_or_order_invalid")
            if row.fact_id in seen_ids or key in seen_keys:
                raise ValueError("capture_duplicate_fact_identity")
            economic = (
                dict(fill=row.fill, specification=row.specification) if kind == "FILLS" else fact
            )
            if body_hash(economic) != row.economic_hash:
                raise ValueError("capture_fact_economic_hash_mismatch")
            seen_ids.add(row.fact_id)
            seen_keys.add(key)
            after = row.sequence
            digest = body_hash((digest, kind, row))
            size += encoded_size(row)
    if digest != seal.facts_digest or size != seal.accounted_bytes:
        raise ValueError("capture_terminal_digest_or_size_mismatch")
    return capture
