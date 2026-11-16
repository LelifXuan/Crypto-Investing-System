"""Publish and replay server-computed reports under one complete writer transaction."""

import json
import logging
from datetime import UTC, datetime

from app.core.execution_equity_report_readiness import require_equity_report_storage
from app.db.models.execution_equity_reports import (
    EquityReportAmount,
    EquityReportFact,
    EquityReportImport,
)
from app.domain.execution.contracts import identity, utc
from app.repositories.execution_equity_reports import (
    EquityReportRepository,
    checked_receipt,
    payload,
    ratio_values,
    report_economic_hash,
    report_identifier,
)
from app.repositories.execution_journal import stored_utc
from app.schemas.execution_equity_reports import (
    EquityReportPublication,
    EquityReportReceipt,
    EquityReportReplay,
)
from app.schemas.execution_import import body_hash
from app.services.execution_equity import VERSION
from app.services.execution_equity_reader import (
    ReportedEquityReader,
    calculate_capture,
    equity_period_view,
)

logger = logging.getLogger(__name__)
MAX_CAPSULE_BYTES = 32 * 1024 * 1024


class EquityReportService:
    def __init__(self, manager, tenant_id, *, actor_id, clock=None):
        identity(tenant_id)
        identity(actor_id)
        self.manager, self.tenant_id, self.actor_id = manager, tenant_id, actor_id
        self.clock = clock or (lambda: datetime.now(UTC))

    async def publish(self, command):
        if not isinstance(command, EquityReportPublication):
            raise ValueError("equity_publication_contract_required")
        command = EquityReportPublication.model_validate(payload(command))
        request_hash = body_hash(payload(command))
        async with self.manager.writer_session() as session:
            await require_equity_report_storage(session)
            repo = EquityReportRepository(session, self.tenant_id)
            await repo.account(command.selection.account_id)
            prior = await repo.receipt(command.request_id)
            if prior is not None:
                _, receipt = checked_receipt(prior, self.tenant_id)
                if prior.request_hash != request_hash:
                    raise ValueError("equity_report_request_conflict")
                return receipt
            now = self.clock()
            utc(now)
            latest = await repo.latest_acceptance(command.selection.account_id)
            if latest is not None and stored_utc(latest) > now:
                raise ValueError("equity_report_ingestion_clock_regressed")
            if command.selection.known_as_of > now:
                raise ValueError("equity_future_knowledge_cutoff")
            economic_hash = report_economic_hash(
                command.client_report_id, command.selection, VERSION
            )
            old = await repo.named(command.selection.account_id, command.client_report_id)
            if old is not None:
                await repo.read(old)
                status = "duplicate" if old.economic_hash == economic_hash else "conflict"
            else:
                reader = ReportedEquityReader(self.manager, self.tenant_id, clock=lambda: now)
                capture = await reader.capture(command.selection, session=session)
                result = equity_period_view(calculate_capture(capture))
                inputs, values = payload(capture), payload(result)
                if (
                    len(json.dumps((inputs, values), ensure_ascii=True).encode())
                    > MAX_CAPSULE_BYTES
                ):
                    raise ValueError("equity_report_capsule_budget_exceeded")
                old = EquityReportFact(
                    report_id=report_identifier(
                        self.tenant_id, command.selection.account_id, command.client_report_id
                    ),
                    tenant_id=self.tenant_id,
                    account_id=command.selection.account_id,
                    client_report_id=command.client_report_id,
                    formula_version=VERSION,
                    period_start=command.selection.period_start,
                    period_end=command.selection.period_end,
                    known_as_of=command.selection.known_as_of,
                    published_at=now,
                    recorded_by=self.actor_id,
                    origin_request_id=str(command.request_id),
                    economic_hash=economic_hash,
                    input_hash=body_hash(inputs),
                    result_hash=body_hash(values),
                    capture_payload=inputs,
                    result_payload=values,
                )
                session.add(old)
                await session.flush()
                session.add_all(
                    EquityReportAmount(
                        report_id=old.report_id,
                        amount_path=path,
                        numerator=amount[0],
                        denominator=amount[1],
                        decimal=amount[2],
                    )
                    for path, amount in ratio_values(values).items()
                )
                await session.flush()
                status = "created"
            receipt = EquityReportReceipt(
                request_id=command.request_id,
                status=status,
                report_id=old.report_id,
                published_at=stored_utc(old.published_at),
                accepted_at=now,
                recorded_by=self.actor_id,
            )
            session.add(
                EquityReportImport(
                    tenant_id=self.tenant_id,
                    request_id=str(command.request_id),
                    account_id=command.selection.account_id,
                    request_hash=request_hash,
                    result_hash=body_hash(payload(receipt)),
                    accepted_at=now,
                    recorded_by=self.actor_id,
                    request_payload=payload(command),
                    result_payload=payload(receipt),
                )
            )
            await session.flush()
        logger.info("equity report publication: status=%s", status)
        return receipt

    async def _read(self, report_id):
        identity(report_id)
        async with self.manager.session() as session:
            await require_equity_report_storage(session)
            repo = EquityReportRepository(session, self.tenant_id)
            row = await repo.by_id(report_id)
            if row is None:
                raise ValueError("equity_report_unavailable")
            await repo.account(row.account_id)
            return await repo.read(row)

    async def get(self, report_id):
        report, _ = await self._read(report_id)
        return report

    async def receipt(self, request_id):
        async with self.manager.session() as session:
            await require_equity_report_storage(session)
            repo = EquityReportRepository(session, self.tenant_id)
            row = await repo.receipt(request_id)
            if row is None:
                raise ValueError("equity_receipt_unavailable")
            await repo.account(row.account_id)
            _, result = checked_receipt(row, self.tenant_id)
            return result

    async def replay(self, report_id):
        report, capture = await self._read(report_id)
        if report.formula_version != VERSION:
            raise ValueError("equity_replay_formula_unsupported")
        result = equity_period_view(calculate_capture(capture))
        if result != report.result or body_hash(payload(result)) != report.result_hash:
            raise ValueError("equity_replay_result_mismatch")
        return EquityReportReplay(
            report_id=report.report_id,
            formula_version=report.formula_version,
            input_hash=report.input_hash,
            result_hash=report.result_hash,
            result=result,
        )
