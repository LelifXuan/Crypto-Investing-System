"""Tenant reads and redundant amount/provenance integrity for report inputs."""

from collections import defaultdict
from decimal import Decimal

from pydantic import TypeAdapter
from sqlalchemy import func, select, tuple_

from app.db.models.execution_report_inputs import (
    ReportInputAmount,
    ReportInputEvidence,
    ReportInputFact,
    ReportInputImportRecord,
)
from app.repositories.execution_journal import JournalRepository, stored_utc
from app.schemas.execution_import import body_hash
from app.schemas.execution_report_inputs import (
    PublishedReportInput,
    ReportInput,
    ReportInputImport,
    ReportInputReceipt,
    input_clocks,
)

ADAPTER = TypeAdapter(ReportInput)


def identifier(tenant, fact):
    return "ledger-report-input:" + body_hash(
        (tenant, fact.source, fact.account_id, fact.kind, fact.input_id)
    )


def decimal_values(fact):
    """Preserve every exact decimal in a NUMERIC child, never JSON float."""
    values = {}

    def walk(item, path):
        if isinstance(item, Decimal):
            values[path] = item
        elif isinstance(item, dict):
            for key, value in item.items():
                walk(value, path + "/" + key.replace("~", "~0").replace("/", "~1"))
        elif isinstance(item, (list, tuple)):
            for index, value in enumerate(item):
                walk(value, path + "/" + str(index))

    walk(fact.model_dump(), "")
    return values


def scope_columns(fact):
    start, end = input_clocks(fact)
    return dict(
        account_id=fact.account_id,
        source=fact.source,
        kind=fact.kind,
        input_id=fact.input_id,
        effective_at=start,
        through_at=end,
    )


def checked_receipt(row, tenant):
    command = ReportInputImport.model_validate(row.request_payload)
    result = ReportInputReceipt.model_validate(row.result_payload)
    if not (
        row.tenant_id == tenant
        and str(command.request_id) == row.request_id
        and command.request_id == result.request_id
        and command.fact.account_id == row.account_id
        and body_hash(command) == body_hash(row.request_payload) == row.request_hash
        and body_hash(result) == body_hash(row.result_payload) == row.result_hash
        and result.accepted_at == stored_utc(row.known_at)
        and result.recorded_by == row.recorded_by
        and result.fact_id == identifier(tenant, command.fact)
    ):
        raise ValueError("report_input_persisted_receipt_corrupt")
    return result


class ReportInputRepository(JournalRepository):
    async def receipt(self, request_id):
        return await self.session.get(ReportInputImportRecord, (self.tenant_id, str(request_id)))

    async def input(self, fact):
        return await self.session.scalar(
            select(ReportInputFact).where(
                ReportInputFact.tenant_id == self.tenant_id,
                ReportInputFact.account_id == fact.account_id,
                ReportInputFact.source == fact.source,
                ReportInputFact.kind == fact.kind,
                ReportInputFact.input_id == fact.input_id,
            )
        )

    async def by_id(self, fact_id):
        return await self.session.scalar(
            select(ReportInputFact).where(
                ReportInputFact.tenant_id == self.tenant_id,
                ReportInputFact.fact_id == fact_id,
            )
        )

    async def latest_known(self, account_id):
        return await self.session.scalar(
            select(func.max(ReportInputImportRecord.known_at)).where(
                ReportInputImportRecord.tenant_id == self.tenant_id,
                ReportInputImportRecord.account_id == account_id,
            )
        )

    async def read_many(self, rows):
        if not rows:
            return []
        ids = [row.fact_id for row in rows]
        amounts = defaultdict(dict)
        for child in await self.session.scalars(
            select(ReportInputAmount).where(
                ReportInputAmount.fact_id.in_(ids),
            )
        ):
            amounts[child.fact_id][child.amount_path] = child.amount
        origins = {
            row.request_id: row
            for row in await self.session.scalars(
                select(ReportInputImportRecord).where(
                    ReportInputImportRecord.tenant_id == self.tenant_id,
                    ReportInputImportRecord.request_id.in_({row.origin_request_id for row in rows}),
                )
            )
        }
        commands = {}
        for request_id, origin in origins.items():
            checked_receipt(origin, self.tenant_id)
            commands[request_id] = ReportInputImport.model_validate(origin.request_payload)
        keys = [
            (
                row.fact_id,
                commands[row.origin_request_id].evidence.document_sha256,
                commands[row.origin_request_id].evidence.row_reference,
            )
            for row in rows
            if row.origin_request_id in commands
        ]
        evidence = (
            {
                (row.fact_id, row.document_sha256, row.row_reference): row
                for row in await self.session.scalars(
                    select(ReportInputEvidence).where(
                        tuple_(
                            ReportInputEvidence.fact_id,
                            ReportInputEvidence.document_sha256,
                            ReportInputEvidence.row_reference,
                        ).in_(keys),
                    )
                )
            }
            if keys
            else {}
        )
        results = []
        for row in rows:
            fact = ADAPTER.validate_python(row.payload)
            if (
                row.tenant_id != self.tenant_id
                or row.fact_id != identifier(self.tenant_id, fact)
                or body_hash(fact) != body_hash(row.payload)
                or body_hash(fact) != row.economic_hash
                or any(
                    (
                        stored_utc(getattr(row, key))
                        if key in {"effective_at", "through_at"}
                        else getattr(row, key)
                    )
                    != value
                    for key, value in scope_columns(fact).items()
                )
                or amounts[row.fact_id] != decimal_values(fact)
            ):
                raise ValueError("report_input_persisted_fact_corrupt")
            origin = origins.get(row.origin_request_id)
            if origin is None:
                raise ValueError("report_input_origin_receipt_missing")
            command = commands[row.origin_request_id]
            receipt = checked_receipt(origin, self.tenant_id)
            proof = evidence.get(
                (row.fact_id, command.evidence.document_sha256, command.evidence.row_reference)
            )
            if not (
                receipt.status == "created"
                and receipt.fact_id == row.fact_id
                and receipt.accepted_at == stored_utc(row.known_at)
                and receipt.recorded_by == row.recorded_by
                and body_hash(command.fact) == row.economic_hash
                and proof is not None
                and stored_utc(proof.known_at) == stored_utc(row.known_at)
                and proof.recorded_by == row.recorded_by
            ):
                raise ValueError("report_input_origin_provenance_corrupt")
            results.append(
                PublishedReportInput(
                    sequence=row.sequence,
                    fact_id=row.fact_id,
                    fact=fact,
                    economic_hash=row.economic_hash,
                    known_at=stored_utc(row.known_at),
                    recorded_by=row.recorded_by,
                    origin_request_id=row.origin_request_id,
                    origin_evidence=command.evidence,
                )
            )
        return results

    def scope(self, account_id, as_of, known_as_of):
        return (
            ReportInputFact.tenant_id == self.tenant_id,
            ReportInputFact.account_id == account_id,
            ReportInputFact.effective_at <= as_of,
            ReportInputFact.known_at <= known_as_of,
        )

    async def fence(self, account_id, as_of, known_as_of):
        return await self.session.scalar(
            select(func.coalesce(func.max(ReportInputFact.sequence), 0)).where(
                *self.scope(account_id, as_of, known_as_of)
            )
        )

    async def page(self, account_id, as_of, known_as_of, fence, after, limit):
        return list(
            await self.session.scalars(
                select(ReportInputFact)
                .where(
                    *self.scope(account_id, as_of, known_as_of),
                    ReportInputFact.sequence <= fence,
                    ReportInputFact.sequence > after,
                )
                .order_by(ReportInputFact.sequence)
                .limit(limit)
            )
        )
