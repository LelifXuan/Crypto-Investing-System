"""Read published documents only; no jobs, source fetches, repair or replay."""

import asyncio

from app.repositories.research_diagnostic_execution import (
    ATTEMPT_EVENT,
    REPORT_EVENT,
    TERMINAL_EVENT,
    DiagnosticExecutionRepository,
)
from app.schemas.research_diagnostic import DiagnosticBatch
from app.schemas.research_diagnostic_execution import (
    DiagnosticCandidateDetail,
    DiagnosticCandidatePage,
    DiagnosticReportRead,
    execution_content_id,
)
from app.services.research_diagnostic_artifacts import (
    read_model,
    read_report,
    require_binding,
    summary,
)
from app.services.research_diagnostic_registry import DiagnosticRegistryError

MAX_PAGE_READ_BYTES = 32 * 1024 * 1024


class DiagnosticResultReader:
    def __init__(self, registry):
        self.registry, self.database = registry, registry.database
        self.documents = registry.publications.documents

    async def publication(self, identity, *, tenant_id):
        at = self.registry.cutoff()
        async with self.database.session_factory() as session:
            repo = DiagnosticExecutionRepository(session, tenant_id)
            attempt = await repo.record(identity, ATTEMPT_EVENT, as_of=at)
            if attempt is None:
                raise DiagnosticRegistryError("diagnostic_execution_not_found", 404)
            terminal = await repo.record(
                execution_content_id("terminal", identity), TERMINAL_EVENT, as_of=at
            )
            if terminal is None or terminal.status != "published":
                raise DiagnosticRegistryError("diagnostic_result_not_published", 409)
            require_binding(terminal, attempt)
            receipt = await repo.record(terminal.report_id, REPORT_EVENT, as_of=at)
            if receipt is None:
                raise DiagnosticRegistryError("diagnostic_published_report_receipt_missing", 503)
            require_binding(receipt, attempt)
            if receipt.recorded_at != terminal.recorded_at:
                raise DiagnosticRegistryError(
                    "diagnostic_report_terminal_publication_clock_mismatch", 503
                )
        return attempt, receipt

    async def report(self, identity, *, tenant_id):
        attempt, receipt = await self.publication(identity, tenant_id=tenant_id)
        value = await asyncio.to_thread(read_report, self.documents, receipt)
        return DiagnosticReportRead(
            execution_id=identity,
            registration_id=attempt.registration_id,
            report_id=receipt.report_id,
            published_at=receipt.recorded_at,
            implementation_document=receipt.implementation_document,
            report=value,
        )

    async def _batch(self, attempt, report, offset):
        async with self.database.session_factory() as session:
            receipt = await DiagnosticExecutionRepository(session, attempt.tenant_id).batch_at(
                attempt.execution_id, offset, as_of=report.recorded_at
            )
        if receipt is None or receipt.batch_id not in report.batch_ids:
            raise DiagnosticRegistryError("diagnostic_published_candidate_batch_missing", 503)
        require_binding(receipt, attempt)
        if (
            receipt.dataset_hash != report.dataset_hash
            or receipt.total_candidates != report.total_candidates
        ):
            raise DiagnosticRegistryError("diagnostic_candidate_dataset_binding_invalid", 503)
        value, size = await asyncio.to_thread(
            read_model, self.documents, receipt.candidate_document, DiagnosticBatch
        )
        if (
            value.protocol_hash != attempt.protocol_hash
            or value.dataset_hash != report.dataset_hash
            or value.evaluated_at != attempt.source_cutoff
            or value.offset != receipt.offset
            or value.total_candidates != report.total_candidates
            or len(value.candidates) != receipt.candidate_count
            or size != receipt.document_bytes
        ):
            raise DiagnosticRegistryError("diagnostic_candidate_document_binding_invalid", 503)
        return value, size

    async def candidates(self, identity, *, tenant_id, offset=0, limit=64):
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 128:
            raise DiagnosticRegistryError("diagnostic_candidate_page_bounds_invalid")
        attempt, report = await self.publication(identity, tenant_id=tenant_id)
        if offset > report.total_candidates:
            raise DiagnosticRegistryError("diagnostic_candidate_page_bounds_invalid")
        end, position, size, values = min(report.total_candidates, offset + limit), offset, 0, []
        while position < end:
            batch, read_bytes = await self._batch(attempt, report, position)
            size += read_bytes
            if size > MAX_PAGE_READ_BYTES:
                raise DiagnosticRegistryError(
                    "diagnostic_candidate_page_byte_budget_reduce_limit", 413
                )
            part = batch.candidates[
                position - batch.offset : min(len(batch.candidates), end - batch.offset)
            ]
            values.extend(summary(candidate) for candidate in part)
            position += len(part)
        return DiagnosticCandidatePage(
            execution_id=identity,
            registration_id=attempt.registration_id,
            report_id=report.report_id,
            dataset_hash=report.dataset_hash,
            source_cutoff=attempt.source_cutoff,
            published_at=report.recorded_at,
            offset=offset,
            total_candidates=report.total_candidates,
            next_offset=end if end < report.total_candidates else None,
            items=tuple(values),
        )

    async def detail(self, identity, offset, *, tenant_id):
        if type(offset) is not int or offset < 0:
            raise DiagnosticRegistryError("diagnostic_candidate_offset_invalid")
        attempt, report = await self.publication(identity, tenant_id=tenant_id)
        if offset >= report.total_candidates:
            raise DiagnosticRegistryError("diagnostic_candidate_not_found", 404)
        batch, _ = await self._batch(attempt, report, offset)
        return DiagnosticCandidateDetail(
            execution_id=identity,
            registration_id=attempt.registration_id,
            report_id=report.report_id,
            dataset_hash=report.dataset_hash,
            published_at=report.recorded_at,
            candidate=batch.candidates[offset - batch.offset],
        )
