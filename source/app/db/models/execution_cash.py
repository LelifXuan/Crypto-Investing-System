"""Append-only cash tables; metadata used only by owned candidate fixtures."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    DDL,
    JSON,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    event,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.db.models.account import Account
from app.db.models.core_entities import Tenant
from app.db.models.execution import FillFact
from app.db.models.instrument import Instrument
from app.db.types import ExactNumeric


class CashBase(DeclarativeBase):
    pass


class CashFact(CashBase):
    __tablename__ = "execution_cash_facts"
    __table_args__ = (
        UniqueConstraint("source", "account_id", "event_id", name="uq_cash_source_account_event"),
        Index("ix_cash_account_known", "tenant_id", "account_id", "known_at", "sequence"),
        {"sqlite_autoincrement": True},
    )
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True)
    fact_id: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey(Tenant.__table__.c.tenant_id), nullable=False)
    account_id: Mapped[str] = mapped_column(
        ForeignKey(Account.__table__.c.account_id), nullable=False
    )
    source: Mapped[str] = mapped_column(String, nullable=False)
    event_id: Mapped[str] = mapped_column(String, nullable=False)
    effective_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    known_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_by: Mapped[str] = mapped_column(String, nullable=False)
    currency: Mapped[str] = mapped_column(String, nullable=False)
    wallet_delta: Mapped[Decimal] = mapped_column(ExactNumeric(38, 18), nullable=False)
    instrument_id: Mapped[str | None] = mapped_column(
        ForeignKey(Instrument.__table__.c.instrument_id)
    )
    fill_fact_id: Mapped[str | None] = mapped_column(ForeignKey(FillFact.fact_id))
    economic_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)


class CashEvidence(CashBase):
    __tablename__ = "execution_cash_evidence"
    fact_id: Mapped[str] = mapped_column(ForeignKey(CashFact.fact_id), primary_key=True)
    document_sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    row_reference: Mapped[str] = mapped_column(String, primary_key=True)
    known_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_by: Mapped[str] = mapped_column(String, nullable=False)


class CashImportRecord(CashBase):
    __tablename__ = "execution_cash_imports"
    tenant_id: Mapped[str] = mapped_column(
        ForeignKey(Tenant.__table__.c.tenant_id), primary_key=True
    )
    request_id: Mapped[str] = mapped_column(String, primary_key=True)
    account_id: Mapped[str] = mapped_column(
        ForeignKey(Account.__table__.c.account_id), nullable=False
    )
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    result_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    known_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_by: Mapped[str] = mapped_column(String, nullable=False)
    request_payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    result_payload: Mapped[dict] = mapped_column(JSON, nullable=False)


for table in CashBase.metadata.tables.values():
    for operation in ("UPDATE", "DELETE"):
        event.listen(
            table,
            "after_create",
            DDL(
                f"CREATE TRIGGER {table.name}_no_{operation.lower()} "
                f"BEFORE {operation} ON {table.name} "
                "BEGIN SELECT RAISE(ABORT, 'execution_cash_append_only'); END"
            ).execute_if(dialect="sqlite"),
        )
