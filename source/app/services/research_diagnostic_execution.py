"""Tracked asynchronous execution over a registered, immutable source inventory."""

import asyncio
import logging
from uuid import uuid4

from app.repositories.research_diagnostic_execution import (
    ATTEMPT_EVENT,
    BATCH_EVENT,
    REPORT_EVENT,
    TERMINAL_EVENT,
    DiagnosticExecutionRepository,
)
from app.repositories.research_diagnostic_registry import DiagnosticRegistrationRepository
from app.schemas.research_diagnostic_execution import (
    DiagnosticBatchReceipt,
    DiagnosticExecutionAttempt,
    DiagnosticExecutionPage,
    DiagnosticExecutionTerminal,
    DiagnosticExecutionView,
    DiagnosticExecutionWrite,
    DiagnosticReportReceipt,
    execution_content_id,
)
from app.schemas.research_strategy import strategy_identity, strategy_payload_hash
from app.services.research_diagnostic_artifacts import (
    MAX_RUN_BYTES,
    archive_methodology,
    bounded_batch,
    document_body,
    require_binding,
    require_current_methodology,
    verified_report,
)
from app.services.research_diagnostic_engine import DiagnosticEngine
from app.services.research_diagnostic_registry import DiagnosticRegistryError

logger = logging.getLogger(__name__)


def binding(attempt, at):
    return dict(
        execution_id=attempt.execution_id,
        registration_id=attempt.registration_id,
        tenant_id=attempt.tenant_id,
        actor_id=attempt.actor_id,
        recorded_at=at,
        source_cutoff=attempt.source_cutoff,
        protocol_hash=attempt.protocol_hash,
        input_manifest_hash=attempt.input_manifest_hash,
        implementation_document=attempt.implementation_document,
    )


class DiagnosticExecutionService:
    def __init__(self, registry, jobs):
        self.registry, self.jobs, self.database = registry, jobs, registry.database
        self.documents = registry.publications.documents
        self._start_lock = asyncio.Lock()
        self._compute_limit = asyncio.Semaphore(1)

    def _retry(self, value, digest, at):
        if value.request_hash != digest:
            raise DiagnosticRegistryError("diagnostic_execution_idempotency_conflict", 409)
        if value.recorded_at > at:
            raise DiagnosticRegistryError("diagnostic_execution_clock_regression", 409)

    async def start(self, request, *, tenant_id, actor_id):
        request = DiagnosticExecutionWrite.model_validate(request)
        identity = "research-diagnostic-execution:" + strategy_identity(
            tenant_id, request.request_id
        )
        digest = strategy_payload_hash(request)
        async with self._start_lock:
            registration = await self.registry.get(request.registration_id, tenant_id=tenant_id)
            async with self.database.session_factory() as session:
                old = await DiagnosticExecutionRepository(session, tenant_id).record(
                    identity, ATTEMPT_EVENT
                )
            if old is not None:
                self._retry(old, digest, self.registry.cutoff())
                return await self.get(identity, tenant_id=tenant_id)
            # Read/archive the methodology outside the writer. An abandoned
            # document is a reviewable orphan, never a successful publication.
            implementation, _ = await asyncio.to_thread(archive_methodology, self.documents)
            ready, accepted, attempt = asyncio.Event(), False, None

            async def operation():
                await ready.wait()
                if not accepted:
                    raise DiagnosticRegistryError("diagnostic_execution_registration_aborted")
                return await self._execute(attempt)

            try:
                async with self.database.writer_session() as session:
                    repo, at = (
                        DiagnosticExecutionRepository(session, tenant_id),
                        self.registry.cutoff(),
                    )
                    # Another service handle may have committed this UUID
                    # while methodology bytes were archived outside the lock.
                    old = await repo.record(identity, ATTEMPT_EVENT)
                    if old is not None:
                        self._retry(old, digest, at)
                        # This path enqueues nothing. End the read transaction
                        # before loading the view below.
                        attempt = old
                    else:
                        attempt = await self._append_attempt(
                            session,
                            repo,
                            at,
                            registration,
                            request,
                            identity,
                            digest,
                            implementation,
                            actor_id,
                            operation,
                        )
                accepted = old is None
            finally:
                ready.set()
            return await self.get(identity, tenant_id=tenant_id)

    async def _append_attempt(
        self,
        session,
        repo,
        at,
        registration,
        request,
        identity,
        digest,
        implementation,
        actor_id,
        operation,
    ):
        tenant_id = repo.tenant_id
        actual = await DiagnosticRegistrationRepository(session, tenant_id).record(
            registration.registration_id, as_of=at
        )
        if actual != registration:
            raise DiagnosticRegistryError("diagnostic_execution_registration_changed", 409)
        heads = await repo.attempts(registration.registration_id, as_of=at, limit=1)
        previous = heads[0] if heads else None
        count = await repo.count(ATTEMPT_EVENT, registration.registration_id)
        if request.expected_execution_id != (previous.execution_id if previous else None):
            raise DiagnosticRegistryError("diagnostic_execution_head_conflict", 409)
        if count != (previous.execution_number if previous else 0):
            raise DiagnosticRegistryError("diagnostic_execution_attempt_chain_incomplete", 409)
        if previous:
            if previous.recorded_at > at:
                raise DiagnosticRegistryError("diagnostic_execution_clock_regression", 409)
            terminal = await repo.record(
                execution_content_id("terminal", previous.execution_id), TERMINAL_EVENT
            )
            if terminal is None:
                status = self.jobs.status(previous.job_id)
                if status.status in {"queued", "running"}:
                    raise DiagnosticRegistryError("diagnostic_execution_still_active", 409)
                await repo.append(
                    DiagnosticExecutionTerminal(
                        **(binding(previous, at) | {"actor_id": actor_id}),
                        terminal_id=execution_content_id("terminal", previous.execution_id),
                        status="interrupted",
                        reason="diagnostic_previous_job_interrupted",
                    ),
                    TERMINAL_EVENT,
                )
        # The barrier prevents work before commit. The queue nonce
        # prevents reuse of an abandoned job after a DB rollback;
        # accepted UUID retries use the durable attempt's job ID.
        receipt = self.jobs.enqueue(
            scope="historical_diagnostic",
            dedupe_key=f"diagnostic:{identity}:{uuid4().hex}",
            operation=operation,
        )
        attempt = DiagnosticExecutionAttempt(
            execution_id=identity,
            registration_id=registration.registration_id,
            tenant_id=tenant_id,
            actor_id=actor_id,
            recorded_at=at,
            source_cutoff=registration.source_cutoff,
            protocol_hash=registration.protocol_hash,
            input_manifest_hash=registration.input_manifest_hash,
            implementation_document=implementation,
            previous_execution_id=previous.execution_id if previous else None,
            execution_number=count + 1,
            request=request,
            request_hash=digest,
            job_id=receipt.job_id,
        )
        await repo.append(attempt, ATTEMPT_EVENT)
        return attempt

    async def history_page(
        self, registration_id, *, tenant_id, as_of=None, limit=50, cursor=None, snapshot_id=None
    ):
        if (
            type(limit) is not int
            or not 1 <= limit <= 50
            or (cursor is not None and snapshot_id is None)
        ):
            raise DiagnosticRegistryError("diagnostic_execution_history_bounds_invalid")
        at = self.registry.cutoff(as_of)
        await self.registry.get(registration_id, tenant_id=tenant_id, as_of=at)
        async with self.database.session_factory() as session:
            repo = DiagnosticExecutionRepository(session, tenant_id)
            if snapshot_id is None:
                heads = await repo.attempts(registration_id, as_of=at, limit=1)
                anchor = heads[0] if heads else None
            else:
                anchor = await repo.record(snapshot_id, ATTEMPT_EVENT, as_of=at)
                if anchor is None or anchor.registration_id != registration_id:
                    raise DiagnosticRegistryError("diagnostic_execution_history_anchor_invalid")
            maximum, before = anchor.execution_number if anchor else 0, None
            if cursor is not None:
                value = await repo.record(cursor, ATTEMPT_EVENT, as_of=at)
                if (
                    value is None
                    or value.registration_id != registration_id
                    or value.execution_number > maximum
                ):
                    raise DiagnosticRegistryError("diagnostic_execution_history_cursor_invalid")
                before = value.execution_number
            values = await repo.attempts(
                registration_id,
                as_of=at,
                maximum_number=maximum,
                before_number=before,
                limit=limit + 1,
            )
            count = await repo.count(
                ATTEMPT_EVENT, registration_id, as_of=at, maximum_number=maximum
            )
            if count != maximum:
                raise DiagnosticRegistryError("diagnostic_execution_attempt_chain_incomplete", 503)
        return DiagnosticExecutionPage(
            registration_id=registration_id,
            as_of=at,
            snapshot_execution_id=anchor.execution_id if anchor else None,
            total_attempts=count,
            next_cursor=values[limit - 1].execution_id if len(values) > limit else None,
            items=values[:limit],
        )

    async def get(self, identity, *, tenant_id):
        at = self.registry.cutoff()
        async with self.database.session_factory() as session:
            repo = DiagnosticExecutionRepository(session, tenant_id)
            attempt = await repo.record(identity, ATTEMPT_EVENT, as_of=at)
            if attempt is None:
                raise DiagnosticRegistryError("diagnostic_execution_not_found", 404)
            terminal = await repo.record(
                execution_content_id("terminal", identity), TERMINAL_EVENT, as_of=at
            )
            batches = await repo.batches(identity, as_of=at)
            position, dataset, total = 0, None, None
            for batch in batches:
                require_binding(batch, attempt)
                if batch.offset != position or (
                    dataset is not None
                    and (batch.dataset_hash != dataset or batch.total_candidates != total)
                ):
                    raise DiagnosticRegistryError("diagnostic_status_batch_inventory_invalid", 503)
                position += batch.candidate_count
                dataset, total = batch.dataset_hash, batch.total_candidates
            if terminal is not None:
                require_binding(terminal, attempt)
            if terminal is not None and terminal.status == "published":
                report = await repo.record(terminal.report_id, REPORT_EVENT, as_of=at)
                if report is None or report.execution_id != identity:
                    raise DiagnosticRegistryError(
                        "diagnostic_published_report_receipt_missing", 503
                    )
                require_binding(report, attempt)
                if (
                    report.recorded_at != terminal.recorded_at
                    or report.dataset_hash != dataset
                    or report.total_candidates != position
                    or report.total_candidates != total
                    or report.batch_ids != tuple(batch.batch_id for batch in batches)
                ):
                    raise DiagnosticRegistryError(
                        "diagnostic_status_publication_inventory_invalid", 503
                    )
        job = self.jobs.status(attempt.job_id)
        status = (
            terminal.status
            if terminal
            else job.status
            if job.status in {"queued", "running"}
            else "interrupted"
        )
        return DiagnosticExecutionView(
            attempt=attempt,
            terminal=terminal,
            job=job,
            status=status,
            checked_at=at,
            published_batches=len(batches),
            published_candidates=sum(value.candidate_count for value in batches),
        )

    async def _guard(self, repo, attempt, at):
        terminal = await repo.record(
            execution_content_id("terminal", attempt.execution_id), TERMINAL_EVENT
        )
        if terminal is not None:
            raise DiagnosticRegistryError("diagnostic_execution_already_terminal", 409)
        heads = await repo.attempts(attempt.registration_id, as_of=at, limit=1)
        if not heads or heads[0] != attempt:
            raise DiagnosticRegistryError("diagnostic_execution_superseded", 409)
        if at < attempt.recorded_at:
            raise DiagnosticRegistryError("diagnostic_execution_clock_regression", 409)

    async def _terminal(self, attempt, status, reason):
        async with self.database.writer_session() as session:
            repo, at = (
                DiagnosticExecutionRepository(session, attempt.tenant_id),
                self.registry.cutoff(),
            )
            old = await repo.record(
                execution_content_id("terminal", attempt.execution_id), TERMINAL_EVENT
            )
            if old is None:
                await repo.append(
                    DiagnosticExecutionTerminal(
                        **binding(attempt, at),
                        terminal_id=execution_content_id("terminal", attempt.execution_id),
                        status=status,
                        reason=reason,
                    ),
                    TERMINAL_EVENT,
                )

    async def _engine(self, registration):
        inputs = await self.registry.frozen_sources(registration)
        return await asyncio.to_thread(
            DiagnosticEngine,
            registration.request.protocol,
            inputs.sources,
            evaluated_at=registration.source_cutoff,
            source_errors=inputs.errors,
            source_references=inputs.references,
        )

    async def _execute(self, attempt):
        try:
            async with self._compute_limit:
                self.jobs.report(attempt.job_id, phase="verifying_frozen_sources", progress=2)
                registration = await self.registry.get(
                    attempt.registration_id, tenant_id=attempt.tenant_id
                )
                await asyncio.to_thread(
                    require_current_methodology, self.documents, attempt.implementation_document
                )
                engine = await self._engine(registration)
                size = len(
                    await asyncio.to_thread(self.documents.get, attempt.implementation_document)
                )
                offset = 0
                while offset < engine.total:
                    batch, body = await asyncio.to_thread(bounded_batch, engine, offset)
                    size += len(body)
                    if size > MAX_RUN_BYTES:
                        raise ValueError("diagnostic_execution_storage_budget_exceeded")
                    digest = await asyncio.to_thread(self.documents.put, body)
                    async with self.database.writer_session() as session:
                        repo, at = (
                            DiagnosticExecutionRepository(session, attempt.tenant_id),
                            self.registry.cutoff(),
                        )
                        await self._guard(repo, attempt, at)
                        await repo.append(
                            DiagnosticBatchReceipt(
                                **binding(attempt, at),
                                batch_id=execution_content_id(
                                    "batch", attempt.execution_id, offset
                                ),
                                offset=offset,
                                candidate_count=len(batch.candidates),
                                total_candidates=engine.total,
                                dataset_hash=engine.dataset_hash,
                                candidate_document=digest,
                                document_bytes=len(body),
                            ),
                            BATCH_EVENT,
                        )
                    offset += len(batch.candidates)
                    self.jobs.report(
                        attempt.job_id,
                        phase="publishing_candidate_batches",
                        progress=5 + offset * 65 // engine.total,
                    )
                self.jobs.report(
                    attempt.job_id, phase="rebuilding_published_candidates", progress=75
                )
                # Re-read the original frozen sources and rebuild stored output
                # before publishing a trusted report. No replay runs under a writer.
                del batch, body, engine
                verification_engine = await self._engine(registration)
                async with self.database.session_factory() as session:
                    receipts = await DiagnosticExecutionRepository(
                        session, attempt.tenant_id
                    ).batches(attempt.execution_id, as_of=self.registry.cutoff())
                report = await asyncio.to_thread(
                    verified_report, verification_engine, receipts, self.documents, attempt
                )
                await asyncio.to_thread(
                    require_current_methodology, self.documents, attempt.implementation_document
                )
                body = document_body(report)
                size += len(body)
                if size > MAX_RUN_BYTES:
                    raise ValueError("diagnostic_execution_storage_budget_exceeded")
                digest = await asyncio.to_thread(self.documents.put, body)
                self.jobs.report(attempt.job_id, phase="publishing_verified_report", progress=95)
                async with self.database.writer_session() as session:
                    repo, at = (
                        DiagnosticExecutionRepository(session, attempt.tenant_id),
                        self.registry.cutoff(),
                    )
                    await self._guard(repo, attempt, at)
                    current_registration = await DiagnosticRegistrationRepository(
                        session, attempt.tenant_id
                    ).record(attempt.registration_id, as_of=at)
                    if (
                        current_registration != registration
                        or await repo.batches(attempt.execution_id, as_of=at) != receipts
                    ):
                        raise DiagnosticRegistryError(
                            "diagnostic_verified_inputs_or_batches_changed", 409
                        )
                    record = DiagnosticReportReceipt(
                        **binding(attempt, at),
                        report_id=execution_content_id("report", attempt.execution_id, digest),
                        dataset_hash=verification_engine.dataset_hash,
                        report_document=digest,
                        batch_ids=tuple(value.batch_id for value in receipts),
                        total_candidates=verification_engine.total,
                        document_bytes=len(body),
                    )
                    await repo.append(record, REPORT_EVENT)
                    await repo.append(
                        DiagnosticExecutionTerminal(
                            **binding(attempt, at),
                            terminal_id=execution_content_id("terminal", attempt.execution_id),
                            status="published",
                            report_id=record.report_id,
                        ),
                        TERMINAL_EVENT,
                    )
                return {"snapshot_id": record.report_id}
        except asyncio.CancelledError:
            await self._terminal(attempt, "interrupted", "diagnostic_execution_cancelled")
            raise
        except Exception as error:
            code = str(error)
            if (
                not code.startswith("diagnostic_")
                or not code.isascii()
                or not code.replace("_", "").isalnum()
                or len(code) > 120
            ):
                code = "diagnostic_execution_failed"
            logger.warning(
                "diagnostic execution failed id=%s code=%s type=%s",
                attempt.execution_id,
                code,
                type(error).__name__,
            )
            await self._terminal(attempt, "failed", code)
            raise DiagnosticRegistryError(code, 503) from error
