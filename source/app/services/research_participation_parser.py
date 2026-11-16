"""Independent bounded raw-response normalization; never intersect taker markets with OI."""

import hashlib
import json
from decimal import Decimal

from app.schemas.research_participation import (
    DURATION,
    SOURCE_PATHS,
    ParticipationRequestDocument,
    QuantityOIBucket,
    QuantityOIInput,
    TakerBucket,
    TakerInput,
)
from app.services.research_participation import digest

MAX_SOURCE_BYTES = 1024 * 1024


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("participation_duplicate_json_key")
        result[key] = value
    return result


def _constant(value):
    raise ValueError("participation_non_json_number")


def decode(content, *, limit=MAX_SOURCE_BYTES):
    if not content or len(content) > limit:
        raise ValueError("participation_response_size_invalid")
    try:
        result = json.loads(
            content, parse_float=Decimal, parse_constant=_constant, object_pairs_hook=_unique
        )
    except RecursionError as exc:
        raise ValueError("participation_response_structure_invalid") from exc
    stack, visited = [(result, 1)], 0
    while stack:
        value, depth = stack.pop()
        visited += 1
        if visited > 20_000 or depth > 30:
            raise ValueError("participation_response_structure_invalid")
        if isinstance(value, dict):
            stack.extend((child, depth + 1) for child in value.values())
        elif isinstance(value, list):
            stack.extend((child, depth + 1) for child in value)
    return result


def verify_request(source, content, *, asset):
    """A verified request level requires an actual hash-bound envelope, not metadata alone."""
    if (
        source.request_document is None
        or hashlib.sha256(content).hexdigest() != source.request_document
    ):
        raise ValueError("participation_request_document_mismatch")
    request = ParticipationRequestDocument.model_validate(decode(content, limit=16 * 1024))
    validate_request_scope(request, asset=asset, kind=source.kind)
    if (
        request.body_sha256 != source.source_document
        or request.received_at != source.response_received_at
        or request.received_at > source.checked_at
    ):
        raise ValueError("participation_request_scope_invalid")
    return request


def validate_request_scope(request, *, asset, kind):
    p = request.parameters
    symbol = f"{asset}-USDT" if kind == "spot" else f"{asset}-USDT-SWAP"
    if (
        request.source_url != "https://open-api-v4.coinglass.com" + SOURCE_PATHS[kind]
        or not 200 <= request.status_code <= 299
        or p.get("exchange") != "OKX"
        or p.get("symbol") != symbol
        or p.get("interval") != "4h"
        or not p.get("limit", "").isdigit()
        or not 1 <= int(p["limit"]) <= 1000
        or (p.get("unit") != "coin" if kind == "oi" else p.get("unit", "usd") != "usd")
    ):
        raise ValueError("participation_request_scope_invalid")
    return request


def normalize_response(source, content, *, asset):
    if (
        source.source_document is None
        or hashlib.sha256(content).hexdigest() != source.source_document
    ):
        raise ValueError("participation_source_document_mismatch")
    buckets = response_buckets(source.kind, content, closed_cutoff_ms=source.closed_cutoff_ms)
    if source.kind == "oi":
        return QuantityOIInput(asset=asset, source=source, buckets=buckets)
    return TakerInput(
        asset=asset,
        product="SPOT" if source.kind == "spot" else "SWAP",
        source=source,
        buckets=buckets,
    )


def response_buckets(kind, content, *, closed_cutoff_ms):
    """Validate one response before publication without inventing a publication identity."""
    if kind not in SOURCE_PATHS or type(closed_cutoff_ms) is not int or closed_cutoff_ms % DURATION:
        raise ValueError("participation_response_scope_invalid")
    payload = decode(content)
    if (
        not isinstance(payload, dict)
        or str(payload.get("code")) != "0"
        or not isinstance(payload.get("data"), list)
        or len(payload["data"]) > 1000
    ):
        raise ValueError("participation_provider_response_invalid")
    rows = {}
    # Legacy receipts did not archive each response's receive clock. Their
    # checked_at is only an upper bound, so a later commit could cross a 4H
    # boundary. Use the published closed joint-fact witness instead. New
    # independent captures use their actual hash-bound response receive time.
    until = closed_cutoff_ms
    for row in payload["data"]:
        stamp = row.get("time") if isinstance(row, dict) else None
        if type(stamp) is not int or stamp < 1_500_000_000_000 or stamp % DURATION:
            raise ValueError("participation_provider_timestamp_invalid")
        if stamp in rows:
            raise ValueError("participation_provider_bucket_ambiguous")
        # Validate timestamp identity for all rows, but forming amounts cannot
        # poison or be included in the published closed-bar projection.
        rows[stamp] = None
        if stamp + DURATION > until:
            continue
        row_hash = digest(
            json.loads(json.dumps(row, sort_keys=True, separators=(",", ":"), default=str))
        )
        if kind == "oi":
            rows[stamp] = QuantityOIBucket(
                open_ms=stamp,
                row_sha256=row_hash,
                **{k: row[k] for k in ("open", "high", "low", "close")},
            )
        else:
            rows[stamp] = TakerBucket(
                open_ms=stamp,
                row_sha256=row_hash,
                buy_usd=row["taker_buy_volume_usd"],
                sell_usd=row["taker_sell_volume_usd"],
            )
    return tuple(rows[t] for t in sorted(rows) if rows[t] is not None)
