"""Tenant-bound cash queries; caller owns writer transaction."""

from sqlalchemy import func, select

from app.db.models.execution_cash import CashFact, CashImportRecord
from app.repositories.execution_journal import JournalRepository, stored_utc
from app.schemas.execution_cash import CashEventInput, StoredCashEvent
from app.schemas.execution_import import body_hash


def fact_id(tenant, item):
    return "ledger-cash:" + body_hash((tenant, item.source, item.account_id, item.event_id))


class CashRepository(JournalRepository):
    async def receipt(self, request_id):
        return await self.session.get(CashImportRecord, (self.tenant_id, str(request_id)))

    async def event(self, item):
        return await self.session.scalar(
            select(CashFact).where(
                CashFact.tenant_id == self.tenant_id,
                CashFact.account_id == item.account_id,
                CashFact.source == item.source,
                CashFact.event_id == item.event_id,
            )
        )

    async def cash_fact(self, identifier):
        return await self.session.scalar(
            select(CashFact).where(
                CashFact.tenant_id == self.tenant_id, CashFact.fact_id == identifier
            )
        )

    async def latest_known(self, account_id):
        return await self.session.scalar(
            select(func.max(CashImportRecord.known_at)).where(
                CashImportRecord.tenant_id == self.tenant_id,
                CashImportRecord.account_id == account_id,
            )
        )

    def read(self, row):
        item = CashEventInput.model_validate(row.payload)
        if not (
            row.tenant_id == self.tenant_id
            and row.fact_id == fact_id(self.tenant_id, item)
            and row.source == item.source
            and row.account_id == item.account_id
            and row.event_id == item.event_id
            and row.currency == item.currency
            and row.wallet_delta == item.wallet_delta
            and stored_utc(row.effective_at) == item.effective_at
            and row.instrument_id == item.instrument_id
            and row.fill_fact_id == item.fill_fact_id
            and body_hash(item) == row.economic_hash
        ):
            raise ValueError("cash_persisted_fact_corrupt")
        return StoredCashEvent(
            fact_id=row.fact_id,
            sequence=row.sequence,
            event=item,
            known_at=stored_utc(row.known_at),
            recorded_by=row.recorded_by,
            economic_hash=row.economic_hash,
        )

    def scope(self, account_id, as_of, known_as_of):
        return (
            CashFact.tenant_id == self.tenant_id,
            CashFact.account_id == account_id,
            CashFact.effective_at <= as_of,
            CashFact.known_at <= known_as_of,
        )

    async def fence(self, account_id, as_of, known_as_of):
        return await self.session.scalar(
            select(func.coalesce(func.max(CashFact.sequence), 0)).where(
                *self.scope(account_id, as_of, known_as_of)
            )
        )

    async def page(self, account_id, as_of, known_as_of, fence, after, limit):
        return list(
            await self.session.scalars(
                select(CashFact)
                .where(
                    *self.scope(account_id, as_of, known_as_of),
                    CashFact.sequence <= fence,
                    CashFact.sequence > after,
                )
                .order_by(CashFact.sequence)
                .limit(limit)
            )
        )
