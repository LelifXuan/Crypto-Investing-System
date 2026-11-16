"""Independent market captures sharing the legacy flow's requests and rate budget."""

import asyncio
from dataclasses import dataclass

import httpx

from app.integrations.okx_research import ResearchSourceError
from app.repositories.research_archive_lock import ResearchArchiveError
from app.schemas.research import ResearchHistory
from app.schemas.research_momentum import _epoch_ms
from app.schemas.research_participation import (
    DURATION,
    SOURCE_PATHS,
    ParticipationPublication,
    ParticipationRequestDocument,
)
from app.services.research_participation_parser import (
    MAX_SOURCE_BYTES,
    decode,
    response_buckets,
    validate_request_scope,
)

BASE = "https://open-api-v4.coinglass.com"
VERSION = "reported-okx-participation-v1"


def provider_error(status, payload):
    code = str(payload.get("code", status)) if isinstance(payload, dict) else str(status)
    message = str(payload.get("msg", "")).lower() if isinstance(payload, dict) else ""
    if status == 429 or code == "429":
        return "coinglass_rate_limited"
    if status in {401, 403} or code in {"401", "403"}:
        return (
            "coinglass_endpoint_not_entitled"
            if "upgrade" in message
            else "coinglass_authentication_failed"
        )
    if status == 400 or code == "400":
        return "coinglass_unsupported_market_or_parameter"
    return "coinglass_provider_error"


async def bound_response(client, path, parameters):
    """Archive exact bytes plus a credential-free, actual-request-bound response clock."""
    allowed = {"exchange", "symbol", "interval", "limit", "unit", "start_time", "end_time"}
    if (
        path not in SOURCE_PATHS.values()
        or not isinstance(parameters, dict)
        or not parameters
        or set(parameters) - allowed
        or any(type(v) is not str or len(v) > 200 for v in parameters.values())
    ):
        raise ValueError("participation_request_parameters_invalid")
    parameters = dict(parameters)
    references = {}
    try:
        response, received = await client._response(path, parameters, bind=True)
        received = ResearchHistory.aware_utc(received)
        body = response.content
        key = client._credential.get_secret_value().strip().encode()
        if key and key in body:
            raise ResearchSourceError("coinglass_credential_echo_rejected")
        if not body or len(body) > MAX_SOURCE_BYTES:
            raise ResearchSourceError("coinglass_participation_response_size_invalid")
        digest = await client._archive(body)
        references["participation_body_sha256"] = digest
        actual = response.request.url
        if (
            actual.scheme != "https"
            or actual.host != "open-api-v4.coinglass.com"
            or actual.port not in {None, 443}
            or actual.path != path
            or len(actual.params.multi_items()) != len(parameters)
            or dict(actual.params) != parameters
            or response.history
        ):
            raise ResearchSourceError("coinglass_request_scope_changed")
        request = ParticipationRequestDocument(
            source_url=BASE + path,
            parameters=dict(actual.params),
            received_at=received,
            status_code=response.status_code,
            body_sha256=digest,
        )
        request_hash = await client._archive(request.model_dump_json().encode())
        references["participation_request_sha256"] = request_hash
        payload = decode(body)
        if (
            not 200 <= response.status_code <= 299
            or not isinstance(payload, dict)
            or str(payload.get("code")) != "0"
        ):
            raise ResearchSourceError(provider_error(response.status_code, payload))
        return payload.get("data"), digest, received, request_hash
    except (ResearchSourceError, ValueError, KeyError, TypeError, OSError, httpx.HTTPError) as exc:
        if isinstance(exc, (ResearchSourceError, ResearchArchiveError)):
            error = exc
        else:
            error = ResearchSourceError(
                f"coinglass_unavailable:{type(exc).__name__}"
                if isinstance(exc, httpx.HTTPError)
                else "coinglass_response_schema_invalid"
            )
        error.participation_references = references
        error.archive_document_hashes = list(references.values())
        if error is exc:
            raise
        raise error from exc


@dataclass
class ParticipationCapture:
    publication: dict
    legacy: tuple | None = None
    fetched: bool = True


async def reuse_capture(client, asset, kind, payload):
    publication = ParticipationPublication.model_validate(payload)
    if publication.participation_asset != asset or publication.participation_kind != kind:
        raise ValueError("participation_reuse_scope_invalid")
    if publication.status != "ready":
        return ParticipationCapture(publication.model_dump(mode="json"), fetched=False)
    request_content = await asyncio.to_thread(
        client.documents.get, publication.participation_request_sha256
    )
    request = ParticipationRequestDocument.model_validate(decode(request_content, limit=16 * 1024))
    validate_request_scope(request, asset=asset, kind=kind)
    if (
        request.body_sha256 != publication.participation_body_sha256
        or request.received_at > publication.checked_at
    ):
        raise ValueError("participation_reuse_request_mismatch")
    body = await asyncio.to_thread(client.documents.get, request.body_sha256)
    await asyncio.to_thread(client.documents.get, publication.catalog_document_sha256)
    closed = _epoch_ms(request.received_at) // DURATION * DURATION
    buckets = await asyncio.to_thread(response_buckets, kind, body, closed_cutoff_ms=closed)
    if len(buckets) != publication.bucket_count:
        raise ValueError("participation_reuse_coverage_changed")
    capture = client._capture.get()
    if capture is not None:
        capture.extend(publication.archive_document_hashes)
    return ParticipationCapture(
        publication.model_dump(mode="json"),
        (decode(body)["data"], request.body_sha256, request.received_at),
        fetched=False,
    )


async def collect_participation(client, asset, *, prior=None, force=False):
    """A catalog or endpoint failure affects only its market; never erase other captures."""
    if asset not in {"BTC", "ETH", "HYPE", "OKB"}:
        raise ValueError("unsupported_research_asset")
    from app.services.coinglass_research import source_due

    captures, catalogs, errors = {}, {}, {}
    for kind, previous in (prior or {}).items():
        if kind not in SOURCE_PATHS:
            raise ValueError("participation_prior_scope_invalid")
        if not force and not source_due(kind, previous, client.clock()):
            try:
                captures[kind] = await reuse_capture(client, asset, kind, previous)
            except (ResearchSourceError, ValueError, KeyError, TypeError, OSError):
                pass  # A damaged referenced archive needs real repair, not a fresh check clock.
    needs_swap = "swap" not in captures or "oi" not in captures
    needs_spot = "spot" not in captures
    if needs_swap:
        try:
            await client._pair(asset)
            catalogs["swap"] = client._pair_document
        except (ResearchSourceError, ValueError, KeyError, TypeError, OSError) as exc:
            errors["swap"] = exc
    if needs_spot:
        try:
            data, document, _ = await client._get("/api/spot/supported-exchange-pairs", {})
            if not isinstance(data, dict) or not isinstance(data.get("OKX"), list):
                raise ResearchSourceError("coinglass_spot_pair_catalog_changed")
            if not any(
                isinstance(row, dict)
                and row.get("instrument_id") == f"{asset}-USDT"
                and row.get("base_asset") == asset
                and row.get("quote_asset") == "USDT"
                for row in data["OKX"]
            ):
                raise ResearchSourceError("coinglass_okx_spot_not_supported")
            catalogs["spot"] = document
        except (ResearchSourceError, ValueError, KeyError, TypeError, OSError) as exc:
            errors["spot"] = exc
    for kind, path in SOURCE_PATHS.items():
        if kind in captures:
            continue
        catalog_kind = "spot" if kind == "spot" else "swap"
        references = {}
        catalog = catalogs.get(catalog_kind)
        if catalog:
            references["catalog_document_sha256"] = catalog
        publication = dict(
            participation_version=VERSION, participation_asset=asset, participation_kind=kind
        )
        try:
            if catalog_kind in errors:
                raise errors[catalog_kind]
            parameters = dict(
                exchange="OKX",
                symbol=f"{asset}-USDT" if kind == "spot" else f"{asset}-USDT-SWAP",
                interval="4h",
                limit="180",
            )
            if kind == "oi":
                parameters["unit"] = "coin"
            rows, body_hash, received, request_hash = await client._get_bound(path, parameters)
            references.update(
                participation_body_sha256=body_hash, participation_request_sha256=request_hash
            )
            content = await asyncio.to_thread(client.documents.get, body_hash)
            closed = _epoch_ms(received) // DURATION * DURATION
            buckets = await asyncio.to_thread(
                response_buckets, kind, content, closed_cutoff_ms=closed
            )
            if not buckets:
                raise ResearchSourceError("coinglass_participation_no_closed_buckets")
            publication.update(status="ready", error_code=None, bucket_count=len(buckets))
            legacy = rows, body_hash, received
        except (ResearchSourceError, ValueError, KeyError, TypeError, OSError) as exc:
            references.update(getattr(exc, "participation_references", {}))
            publication.update(
                status="source_unavailable",
                error_code=str(exc)
                if isinstance(exc, (ResearchSourceError, ResearchArchiveError))
                else "coinglass_response_schema_invalid",
                bucket_count=None,
            )
            legacy = None
        checked = ResearchHistory.aware_utc(client.clock())
        if legacy is not None and legacy[2] > checked:
            publication.update(
                status="source_unavailable",
                error_code="coinglass_capture_clock_invalid",
                bucket_count=None,
            )
            legacy = None
        publication.update(
            **references,
            archive_document_hashes=list(dict.fromkeys(references.values())),
            checked_at=checked.isoformat(),
        )
        captures[kind] = ParticipationCapture(publication, legacy)
    return captures
