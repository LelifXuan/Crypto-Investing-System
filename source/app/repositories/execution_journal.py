"""Candidate append/read repository; caller owns full writer transaction."""

from datetime import UTC

from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.db.models.account import Account
from app.db.models.execution import FillEvidence, FillFact, ImportReceipt, SpecificationFact
from app.db.models.instrument import Instrument
from app.schemas.execution_import import FillInput, SpecificationInput, StoredFill, body_hash


def stored_utc(value):
    # SQLite's DateTime binding loses the zone for values stored by this UTC-only
    # service; this is a storage adapter, never normalization of request clocks.
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class JournalRepository:
    def __init__(self, session, tenant_id):
        self.session, self.tenant_id = session, tenant_id

    async def account(self, account_id):
        account = await self.session.scalar(
            select(Account).where(
                Account.account_id == account_id, Account.tenant_id == self.tenant_id
            )
        )
        if account is None:
            raise ValueError("ledger_account_unavailable")
        return account

    async def instrument(self, instrument_id):
        if await self.session.get(Instrument, instrument_id) is None:
            raise ValueError("ledger_instrument_unavailable")

    async def insert_once(self, model, values, key_columns):
        dialect = self.session.bind.dialect.name
        factory = {"sqlite": sqlite_insert, "postgresql": pg_insert}.get(dialect)
        if factory is None:
            raise ValueError("ledger_database_unsupported")
        result = await self.session.execute(
            factory(model).values(**values).on_conflict_do_nothing(index_elements=key_columns)
        )
        return result.rowcount == 1

    async def receipt(self, request_id):
        return await self.session.get(ImportReceipt, (self.tenant_id, str(request_id)))

    async def specification(self, spec_id):
        return await self.session.get(SpecificationFact, (self.tenant_id, spec_id))

    async def fill(self, source, account_id, fill_id):
        return await self.session.scalar(
            select(FillFact).where(
                FillFact.tenant_id == self.tenant_id,
                FillFact.source == source,
                FillFact.account_id == account_id,
                FillFact.fill_id == fill_id,
            )
        )

    async def fact(self, fact_id):
        return await self.session.scalar(
            select(FillFact).where(
                FillFact.fact_id == fact_id, FillFact.tenant_id == self.tenant_id
            )
        )

    @staticmethod
    def read_fact(row):
        fill = FillInput.model_validate(row.payload["fill"])
        spec = SpecificationInput.model_validate(row.payload["specification"])
        valid = (
            body_hash(row.payload) == row.economic_hash
            and row.fact_id
            == "ledger-fill:" + body_hash((row.tenant_id, row.source, row.account_id, row.fill_id))
            and fill.account_id == row.account_id
            and fill.source == row.source
            and fill.fill_id == row.fill_id
            and spec.spec_id == row.spec_id
            and fill.executed_at == stored_utc(row.executed_at)
            and fill.price == row.price
            and fill.signed_quantity == row.signed_quantity
        )
        if not valid:
            raise ValueError("ledger_persisted_fact_corrupt")
        return StoredFill(
            sequence=row.sequence,
            fact_id=row.fact_id,
            fill=fill,
            specification=spec,
            known_at=stored_utc(row.known_at),
            economic_hash=row.economic_hash,
        )

    async def fence(self, account_id, as_of):
        await self.account(account_id)
        return await self.session.scalar(
            select(func.coalesce(func.max(FillFact.sequence), 0)).where(
                FillFact.tenant_id == self.tenant_id,
                FillFact.account_id == account_id,
                FillFact.known_at <= as_of,
            )
        )

    async def list_fills(self, account_id, as_of, limit, after=None, fence=None):
        await self.account(account_id)
        query = select(FillFact).where(
            FillFact.tenant_id == self.tenant_id,
            FillFact.account_id == account_id,
            FillFact.known_at <= as_of,
        )
        if fence is not None:
            query = query.where(FillFact.sequence <= fence)
        if after:
            stamp, fact_id = after
            query = query.where(
                or_(
                    FillFact.known_at > stamp,
                    and_(FillFact.known_at == stamp, FillFact.fact_id > fact_id),
                )
            )
        rows = (
            await self.session.scalars(
                query.order_by(FillFact.known_at, FillFact.fact_id).limit(limit)
            )
        ).all()
        return tuple(self.read_fact(row) for row in rows)

    async def attach_evidence(self, fact_id, evidence, known_at):
        await self.insert_once(
            FillEvidence,
            dict(
                fact_id=fact_id,
                document_sha256=evidence.document_sha256,
                row_reference=evidence.row_reference,
                known_at=known_at,
            ),
            ["fact_id", "document_sha256", "row_reference"],
        )
