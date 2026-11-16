"""Validate curated official text, append atomically, and replay without network."""

import asyncio
import hashlib
from datetime import UTC, datetime

from app.repositories import research_macro_import as repository
from app.repositories.research_repository import ResearchRepository, fact_identity
from app.schemas.research import EvidenceFact, ResearchHistory
from app.schemas.research_macro_import import (
    MacroReleaseImport,
    MacroReleaseReceipt,
    MacroReleaseResult,
    MacroReleaseVerification,
    MacroReleaseView,
    reference_month,
)


def imported_facts(packet, receipt):
    return tuple(
        EvidenceFact(
            family="macro",
            asset="GLOBAL",
            metric=measure.metric,
            source="bls_curated",
            source_url=packet.source_url,
            source_event_id=f"{packet.release}:{packet.reference_month}:{measure.metric}",
            revision=receipt.import_id.split(":")[1],
            event_time=packet.published_at,
            # User-supplied retrieval timestamps cannot backdate system knowledge.
            available_at=receipt.recorded_at,
            availability_basis="first_observed",
            values={"actual": measure.value},
            unit="percentage_points",
            quality="manual",
            formula_version="bls-curated-release-v1",
            metadata={
                "input_document": receipt.input_document,
                "source_document_sha256": receipt.source_document_sha256,
                "reference_month": packet.reference_month,
                "series": measure.series,
                "change": measure.change,
                "adjustment": measure.adjustment,
                "provisional": measure.provisional,
                "source_excerpt": measure.source_excerpt,
                "locator": measure.locator,
                "observed_at": packet.observed_at.isoformat(),
                "retrieval_method": packet.retrieval_method,
                "evidence_kind": packet.evidence_kind,
                "report_version": packet.report_version,
                "authenticity_check": "not_independently_verified",
                "survey_consensus_status": "source_unavailable",
                "surprise_status": "not_evaluated",
            },
        )
        for measure in sorted(packet.measures, key=lambda measure: measure.metric)
    )


class MacroReleaseImportService:
    def __init__(self, database, documents, *, clock=None):
        self.database, self.documents = database, documents
        self.clock = clock or (lambda: datetime.now(UTC))

    async def _replay(self, receipt, session):
        raw, text = await asyncio.gather(
            asyncio.to_thread(self.documents.get, receipt.input_document),
            asyncio.to_thread(self.documents.get, receipt.source_document_sha256),
        )
        packet = MacroReleaseImport.model_validate_json(raw)
        if (
            repository.import_identity(packet) != receipt.import_id
            or text != packet.source_text.encode("utf-8")
            or packet.release != receipt.release
            or packet.reference_month != receipt.reference_month
            or packet.observed_at > receipt.recorded_at
        ):
            raise ValueError("macro_release_archived_input_mismatch")
        expected = imported_facts(packet, receipt)
        if tuple(map(fact_identity, expected)) != receipt.fact_ids:
            raise ValueError("macro_release_archived_references_invalid")
        records = await repository.fact_records(session, receipt.fact_ids)
        for actual, fact in zip(records, expected, strict=True):
            if actual is None or actual.fact != fact or actual.recorded_at != receipt.recorded_at:
                raise ValueError("macro_release_archived_fact_mismatch")
        return MacroReleaseResult(receipt=receipt, facts=records)

    async def publish(self, value):
        # Revalidate even model instances: model_copy/update bypasses Pydantic checks.
        packet = MacroReleaseImport.model_validate(
            value.model_dump(mode="json") if isinstance(value, MacroReleaseImport) else value
        )
        at = ResearchHistory.aware_utc(self.clock())
        if packet.observed_at > at:
            raise ValueError("macro_release_observation_in_future")
        identity = repository.import_identity(packet)
        async with self.database.session_factory() as session:
            prior = await repository.get_receipt(session, identity)
            if prior:
                return await self._replay(prior, session)
        # Archive IO precedes the database writer gate. Quota failure never
        # publishes a dangling fact/receipt or damages an existing publication.
        raw = packet.model_dump_json().encode("utf-8")
        text = packet.source_text.encode("utf-8")
        input_hash = await asyncio.to_thread(self.documents.put, raw)
        text_hash = await asyncio.to_thread(self.documents.put, text)
        assert input_hash == hashlib.sha256(raw).hexdigest()
        receipt = MacroReleaseReceipt(
            import_id=identity,
            release=packet.release,
            reference_month=packet.reference_month,
            recorded_at=at,
            input_document=input_hash,
            source_document_sha256=text_hash,
            fact_ids=["pending"],
        )
        facts = imported_facts(packet, receipt)
        receipt = receipt.model_copy(update={"fact_ids": tuple(map(fact_identity, facts))})
        async with self.database.writer_session() as session:
            prior = await repository.get_receipt(session, identity)
            if prior:
                return await self._replay(prior, session)
            records = tuple(
                [
                    await ResearchRepository(session).append_fact(fact, recorded_at=at)
                    for fact in facts
                ]
            )
            await repository.append_receipt(session, receipt)
        return MacroReleaseResult(receipt=receipt, facts=records)

    async def read(self, identity, *, as_of=None):
        cutoff = self.cutoff(as_of)
        async with self.database.session_factory() as session:
            receipt = await repository.get_receipt(session, identity)
            if receipt is None or receipt.recorded_at > cutoff:
                return None
            return await self._replay(receipt, session)

    def cutoff(self, as_of):
        now = ResearchHistory.aware_utc(self.clock())
        cutoff = ResearchHistory.aware_utc(as_of) if as_of is not None else now
        if cutoff > now:
            raise ValueError("macro_release_as_of_in_future")
        return cutoff

    async def view(self, release, *, month=None, as_of=None):
        if release not in {"cpi", "ppi"}:
            raise ValueError("macro_release_kind_invalid")
        if month is not None:
            reference_month(month)
        cutoff, valid, invalid = self.cutoff(as_of), [], False
        async with self.database.session_factory() as session:
            for row in await repository.receipts(session, release, cutoff, month):
                try:
                    receipt = repository.receipt_record(row)
                    valid.append(await self._replay(receipt, session))
                except (ValueError, TypeError, KeyError, OSError):
                    invalid = True
        return MacroReleaseView(
            as_of=cutoff,
            release=release,
            reference_month=month,
            status=("stale" if invalid else "ready") if valid else "source_unavailable",
            publications=valid,
            error_code="macro_release_archive_invalid" if invalid else None,
        )

    async def verify(self, identity):
        result = await self.read(identity)
        if result is None:
            return None
        return MacroReleaseVerification(import_id=identity, facts=len(result.facts))
