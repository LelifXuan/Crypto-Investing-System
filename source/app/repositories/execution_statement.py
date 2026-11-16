"""Bounded tenant-scoped statement reads; caller owns the transaction."""

from sqlalchemy import func, select

from app.db.models.execution_statement import (
    StatementAccountBinding,
    StatementDocument,
    StatementImportRecord,
    StatementObservation,
)
from app.repositories.execution_journal import JournalRepository, stored_utc
from app.schemas.execution_import import body_hash
from app.schemas.execution_statement import StatementObservationRead, StrategyStatementRow

AMOUNT_FIELDS = {
    "fee_rate": "fee_rate_reported",
    "fee": "fee_reported",
    "quantity": "quantity_reported",
    "balance_before": "balance_before_reported",
    "balance_after": "balance_after_reported",
    "balance_change": "balance_change_reported",
}


def observation_id(tenant_id, account_id, source_sha256, source_record_number):
    return "statement:" + body_hash((tenant_id, account_id, source_sha256, source_record_number))


class StatementRepository:
    def __init__(self, session, tenant_id):
        self.session, self.tenant_id = session, tenant_id

    async def account(self, account_id):
        return await JournalRepository(self.session, self.tenant_id).account(account_id)

    async def binding(self, account_id):
        return await self.session.get(StatementAccountBinding, (self.tenant_id, account_id))

    async def document(self, source_sha256):
        return await self.session.get(StatementDocument, (self.tenant_id, source_sha256))

    async def receipt(self, request_id):
        return await self.session.get(StatementImportRecord, (self.tenant_id, str(request_id)))

    async def latest_known(self, account_id):
        return await self.session.scalar(
            select(func.max(StatementImportRecord.known_at)).where(
                StatementImportRecord.tenant_id == self.tenant_id,
                StatementImportRecord.account_id == account_id,
            )
        )

    async def existing_rows(self, source_sha256, numbers):
        result = {}
        # Keep bind counts below even older SQLite limits for a 1000-row batch.
        for offset in range(0, len(numbers), 400):
            rows = await self.session.scalars(
                select(StatementObservation).where(
                    StatementObservation.tenant_id == self.tenant_id,
                    StatementObservation.source_sha256 == source_sha256,
                    StatementObservation.source_record_number.in_(numbers[offset : offset + 400]),
                )
            )
            result.update((row.source_record_number, row) for row in rows)
        return result

    async def fact(self, fact_id):
        return await self.session.scalar(
            select(StatementObservation).where(
                StatementObservation.tenant_id == self.tenant_id,
                StatementObservation.fact_id == fact_id,
            )
        )

    def scope(self, account_id, as_of, known_as_of):
        return (
            StatementObservation.tenant_id == self.tenant_id,
            StatementObservation.account_id == account_id,
            StatementObservation.observed_at <= as_of,
            StatementObservation.known_at <= known_as_of,
        )

    async def fence(self, account_id, as_of, known_as_of):
        return await self.session.scalar(
            select(func.coalesce(func.max(StatementObservation.sequence), 0)).where(
                *self.scope(account_id, as_of, known_as_of)
            )
        )

    async def page(self, account_id, as_of, known_as_of, fence, after, limit):
        return list(
            await self.session.scalars(
                select(StatementObservation)
                .where(
                    *self.scope(account_id, as_of, known_as_of),
                    StatementObservation.sequence <= fence,
                    StatementObservation.sequence > after,
                )
                .order_by(StatementObservation.sequence)
                .limit(limit)
            )
        )

    def read_observation(self, row):
        payload = StrategyStatementRow.model_validate(row.payload)
        valid = (
            row.tenant_id == self.tenant_id
            and payload.source_sha256 == row.source_sha256
            and payload.source_record_number == row.source_record_number
            and payload.account_metadata_sha256 == row.account_metadata_sha256
            and payload.currency == row.currency
            and payload.symbol_reported == row.symbol_reported
            and payload.observed_at == stored_utc(row.observed_at)
            and row.fact_id
            == observation_id(
                self.tenant_id, row.account_id, row.source_sha256, row.source_record_number
            )
            and all(
                getattr(payload, public) == getattr(row, stored)
                for stored, public in AMOUNT_FIELDS.items()
            )
        )
        if not valid:
            raise ValueError("statement_persisted_observation_corrupt")
        return StatementObservationRead(
            fact_id=row.fact_id,
            sequence=row.sequence,
            account_id=row.account_id,
            known_at=stored_utc(row.known_at),
            recorded_by=row.recorded_by,
            row_body_hash=row.row_body_hash,
            row_payload_hash=row.row_payload_hash,
            row=payload,
        )
