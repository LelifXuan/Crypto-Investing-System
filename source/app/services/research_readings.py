"""Capture a displayed reading and its rule graph without a server JS runtime.

The receipt attests immutable input identities/clocks. Browser output is an
observed artifact, not a server-validated market conclusion. Replay recomputes
the archived pure rule graph in a disposable browser worker and compares it.
"""

import asyncio
import hashlib
import json
from datetime import datetime, timezone

from app.repositories.research_readings import ReadingRepository
from app.schemas.research_reading import ReadingArtifact, ReadingDetail, ReadingPage, ReadingReceipt
from app.services.research_compression_capture import compression_dependencies
from app.services.research_divergence_evolution_capture import evolution_dependencies
from app.services.research_fomc_capture import fomc_dependencies, prior_request
from app.services.research_macro_capture import macro_dependencies
from app.services.research_participation_capture import participation_dependencies
from app.services.research_reading_inputs import ReadingError, need, verify_inputs
from app.services.research_reading_rules import (
    canonical_bytes,
    condition_dependencies,
    content_hash,
    current_rules,
    historical_dependencies,
    validate_artifact,
)


class ReadingService:
    def __init__(self, publications, *, clock=None):
        self.publications = publications
        self.database = publications.database
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._limit = asyncio.Semaphore(3)

    async def capture(self, request, *, tenant_id, actor_id):
        identity = (
            "research-reading:"
            + hashlib.sha256(f"{tenant_id}:{request.request_id}".encode()).hexdigest()
        )
        digest = content_hash(request.model_dump(mode="json"))
        async with self.database.session_factory() as session:
            existing = await ReadingRepository(session, tenant_id).get(identity)
        if existing:
            need(existing.request_hash == digest, "idempotency_conflict")
            return existing
        now = self.clock()
        async with self._limit:
            rules = await asyncio.to_thread(current_rules)
            need(
                request.rule_digest == rules.rule_digest
                and request.output.get("version") == rules.reader_version,
                "rules_changed_refresh_page",
            )
            asset, product, cutoff, prices, facts = await verify_inputs(
                self.publications,
                request,
                now,
                **(
                    {"tenant_id": tenant_id}
                    if rules.reader_version
                    in {
                        "research-reading-v25",
                        "research-reading-v26",
                        "research-reading-v27",
                        "research-reading-v28",
                    }
                    else {}
                ),
            )
            artifact = ReadingArtifact(rules=rules, request=request)
            document = await asyncio.to_thread(
                self.publications.documents.put, canonical_bytes(artifact.model_dump(mode="json"))
            )
        prior = prior_request(request)
        context_snapshots, context_attempts = condition_dependencies(prior)
        historical = historical_dependencies(prior)
        macro = macro_dependencies(prior)
        fomc = fomc_dependencies(request)
        macro["macro_price_snapshot_ids"] = tuple(
            sorted(set(macro["macro_price_snapshot_ids"]) | set(fomc["prices"]))
        )
        receipt = ReadingReceipt(
            reading_id=identity,
            tenant_id=tenant_id,
            actor_id=actor_id,
            request_hash=digest,
            asset=asset,
            product=product,
            recorded_at=now,
            as_of=cutoff,
            reader_version=rules.reader_version,
            rule_digest=rules.rule_digest,
            reading_document=document,
            price_snapshot_ids=prices,
            context_snapshot_ids=context_snapshots,
            context_attempt_ids=tuple(sorted(set(context_attempts) | set(historical["attempts"]))),
            context_fact_ids=historical["facts"],
            context_forecast_ids=historical["forecasts"],
            context_calendar_ids=historical["calendars"],
            fact_ids=facts,
            **macro,
            **evolution_dependencies(prior),
            **compression_dependencies(prior),
            **participation_dependencies(prior),
            title=request.output["title"],
            availability=request.output["availability"],
        )
        async with self.database.writer_session() as session:
            repo = ReadingRepository(session, tenant_id)
            existing = await repo.get(identity)
            if existing:
                need(existing.request_hash == digest, "idempotency_conflict")
                return existing
            await repo.append(receipt)
        return receipt

    async def get(self, reading_id, tenant_id):
        async with self.database.session_factory() as session:
            receipt = await ReadingRepository(session, tenant_id).get(reading_id)
        if receipt is None:
            raise ReadingError("research_reading_not_found", 404)
        try:
            content = await asyncio.to_thread(
                self.publications.documents.get, receipt.reading_document
            )
            artifact = validate_artifact(json.loads(content), receipt)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            raise ReadingError("research_reading_archive_unavailable", 503) from exc
        return ReadingDetail(receipt=receipt, artifact=artifact)

    async def page(self, *, tenant_id, asset, product, cursor=None, limit=20):
        need(1 <= limit <= 50, "limit_invalid")
        async with self.database.session_factory() as session:
            repo = ReadingRepository(session, tenant_id)
            after = await repo.get(cursor) if cursor else None
            need(
                not cursor
                or after is not None
                and (after.asset, after.product) == (asset, product),
                "cursor_invalid",
            )
            items = await repo.page(asset, product, after=after, limit=limit + 1)
        return ReadingPage(
            items=items[:limit],
            next_cursor=items[limit - 1].reading_id if len(items) > limit else None,
        )
