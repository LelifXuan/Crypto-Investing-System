"""Isolated candidate tables; no registration in canonical Base.metadata.

SQLite append-only guards are created only with these tables. A checked forward
migration, PostgreSQL trigger installation and application wiring remain future
integration work; these listeners do not migrate the user's database.
"""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    DDL,
    JSON,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    event,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.db.models.account import Account
from app.db.models.core_entities import Tenant
from app.db.types import ExactNumeric


class LedgerBase(DeclarativeBase):
    pass


class FillFact(LedgerBase):
    __tablename__ = "execution_fill_facts"
    __table_args__ = (
        UniqueConstraint(
            "source", "account_id", "fill_id", name="uq_execution_source_account_fill"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "spec_id"],
            ["execution_specification_facts.tenant_id", "execution_specification_facts.spec_id"],
        ),
        Index("ix_execution_fill_account_known", "tenant_id", "account_id", "known_at", "fact_id"),
    )
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    fact_id: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey(Tenant.__table__.c.tenant_id), nullable=False)
    account_id: Mapped[str] = mapped_column(
        ForeignKey(Account.__table__.c.account_id), nullable=False
    )
    source: Mapped[str] = mapped_column(String, nullable=False)
    fill_id: Mapped[str] = mapped_column(String, nullable=False)
    spec_id: Mapped[str] = mapped_column(String, nullable=False)
    executed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    known_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    signed_quantity: Mapped[Decimal] = mapped_column(ExactNumeric(38, 18), nullable=False)
    price: Mapped[Decimal] = mapped_column(ExactNumeric(38, 18), nullable=False)
    economic_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)


class SpecificationFact(LedgerBase):
    __tablename__ = "execution_specification_facts"
    tenant_id: Mapped[str] = mapped_column(
        ForeignKey(Tenant.__table__.c.tenant_id), primary_key=True
    )
    spec_id: Mapped[str] = mapped_column(String, primary_key=True)
    body_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    known_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)


class ImportReceipt(LedgerBase):
    __tablename__ = "execution_import_receipts"
    tenant_id: Mapped[str] = mapped_column(
        ForeignKey(Tenant.__table__.c.tenant_id), primary_key=True
    )
    request_id: Mapped[str] = mapped_column(String, primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    recorded_by: Mapped[str] = mapped_column(String, nullable=False)
    request_payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    result_payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    known_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class FillEvidence(LedgerBase):
    __tablename__ = "execution_fill_evidence"
    fact_id: Mapped[str] = mapped_column(ForeignKey(FillFact.fact_id), primary_key=True)
    document_sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    row_reference: Mapped[str] = mapped_column(String, primary_key=True)
    known_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


for table in LedgerBase.metadata.tables.values():
    for operation in ("UPDATE", "DELETE"):
        trigger = f"{table.name}_no_{operation.lower()}"
        guard = DDL(
            f"CREATE TRIGGER {trigger} BEFORE {operation} ON {table.name} "
            "BEGIN SELECT RAISE(ABORT, 'execution_facts_append_only'); END"
        ).execute_if(dialect="sqlite")
        event.listen(table, "after_create", guard)
