"""Raw public responses and deterministic, offline parser verification."""

import asyncio
import hashlib
import json
from decimal import Decimal

from app.integrations.research_public import (
    FUND_ADDRESS,
    HYPERLIQUID_URL,
    QUEUE_URL,
    parse_assistance_balance,
    parse_assistance_fills,
    parse_validator_queue,
)
from app.schemas.research_public import PublicEvidenceVerification, PublicSourceDocument


def encoded_facts(facts):
    return json.dumps(
        [fact.model_dump(mode="json") for fact in facts],
        sort_keys=True,
        separators=(",", ":"),
    ).encode()


def valid_public_request(source, method, url, body, parameters):
    if source == "validatorqueue":
        return (method, url, body) == ("GET", QUEUE_URL, {})
    if source != "hyperliquid" or (method, url) != ("POST", HYPERLIQUID_URL):
        return False
    start, end = parameters["start_ms"], parameters["end_ms"]
    if start < 0 or end < start or end - start > 86400000:
        return False
    candidates = [
        {"type": "spotMeta"},
        {"type": "spotClearinghouseState", "user": FUND_ADDRESS},
        {
            "type": "userFillsByTime",
            "user": FUND_ADDRESS,
            "startTime": start,
            "endTime": end,
            "aggregateByTime": False,
        },
    ]
    # JSON equality preserves bool versus integer; Python dict equality would
    # otherwise accept aggregateByTime=0 as the captured boolean false.
    return json.dumps(body, sort_keys=True) in [
        json.dumps(item, sort_keys=True) for item in candidates
    ]


class PublicEvidenceCapture:
    def __init__(self, source, documents, parameters):
        self.source, self.store, self.parameters = source, documents, parameters
        self.documents = []

    async def observe(self, source, method, url, request_body, response, received_at):
        allowed = source == self.source and valid_public_request(
            source, method, url, request_body, self.parameters
        )
        if not allowed or str(response.url) != url or len(self.documents) >= 3:
            raise ValueError("research_public_archive_request_mismatch")
        digest = await asyncio.to_thread(self.store.put, response.content)
        self.documents.append(
            PublicSourceDocument(
                source=source,
                method=method,
                source_url=url,
                request_body=request_body,
                received_at=received_at,
                status_code=response.status_code,
                content_type=response.headers.get("content-type", "")[:200],
                encoding=response.encoding or "utf-8",
                body_sha256=digest,
            )
        )

    def metadata(self):
        return {
            "parser_version": "public-research-v1",
            "parameters": self.parameters,
            "documents": [d.model_dump(mode="json") for d in self.documents],
        }


def verify_public_attempt(attempt, store):
    if (
        attempt.status != "ready"
        or not attempt.input_document
        or attempt.parser_version != "public-research-v1"
    ):
        raise ValueError("research_public_archive_not_available")
    store.get(attempt.input_document)  # Validate the expected parsed-input object too.
    documents = attempt.documents
    if not documents or any(
        d.status_code != 200
        or d.source != attempt.source
        or not valid_public_request(
            d.source, d.method, d.source_url, d.request_body, attempt.parameters
        )
        for d in documents
    ):
        raise ValueError("research_public_archive_manifest_invalid")

    def text(document):
        return store.get(document.body_sha256).decode(document.encoding, errors="replace")

    if attempt.source == "validatorqueue":
        if len(documents) != 1 or documents[0].request_body:
            raise ValueError("research_public_archive_manifest_invalid")
        facts = parse_validator_queue(
            text(documents[0]),
            received_at=documents[0].received_at,
            days=attempt.parameters["days"],
        )
    else:
        indexed = {d.request_body.get("type"): d for d in documents}
        if len(documents) != 3 or set(indexed) != {
            "spotMeta",
            "spotClearinghouseState",
            "userFillsByTime",
        }:
            raise ValueError("research_public_archive_manifest_invalid")
        meta, state, fills = (
            indexed[k] for k in ("spotMeta", "spotClearinghouseState", "userFillsByTime")
        )
        metadata = json.loads(text(meta), parse_float=Decimal)
        facts = [
            parse_assistance_balance(
                metadata,
                json.loads(text(state), parse_float=Decimal),
                received_at=max(meta.received_at, state.received_at),
            ),
            *parse_assistance_fills(
                metadata,
                json.loads(text(fills), parse_float=Decimal),
                received_at=max(meta.received_at, fills.received_at),
            ),
        ]
    from app.repositories.research_repository import fact_identity

    digest = hashlib.sha256(encoded_facts(facts)).hexdigest()
    return PublicEvidenceVerification(
        attempt_id=attempt.attempt_id,
        parser_version=attempt.parser_version,
        matched=digest == attempt.input_document
        and tuple(map(fact_identity, facts)) == attempt.fact_ids,
        expected_sha256=attempt.input_document,
        calculated_sha256=digest,
        parsed_facts=len(facts),
        referenced_documents=len(documents),
    )
