"""Statement observations are independent of fills and the application baseline.

No registration in canonical Base.metadata. Creating these tables is an explicit
migration operation; importing this module never creates or adopts a schema.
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


class StatementBase(DeclarativeBase):
    pass


class StatementAccountBinding(StatementBase):
    __tablename__ = "execution_statement_accounts"
    __table_args__ = (UniqueConstraint("tenant_id", "account_id", "account_metadata_sha256"),)
    tenant_id: Mapped[str] = mapped_column(
        ForeignKey(Tenant.__table__.c.tenant_id), primary_key=True
    )
    account_id: Mapped[str] = mapped_column(
        ForeignKey(Account.__table__.c.account_id), primary_key=True
    )
    account_metadata_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    known_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_by: Mapped[str] = mapped_column(String, nullable=False)


class StatementDocument(StatementBase):
    __tablename__ = "execution_statement_documents"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "account_id", "account_metadata_sha256"],
            [
                "execution_statement_accounts.tenant_id",
                "execution_statement_accounts.account_id",
                "execution_statement_accounts.account_metadata_sha256",
            ],
        ),
        UniqueConstraint("tenant_id", "source_sha256", "account_id"),
    )
    tenant_id: Mapped[str] = mapped_column(String, primary_key=True)
    source_sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[str] = mapped_column(String, nullable=False)
    account_metadata_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    known_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_by: Mapped[str] = mapped_column(String, nullable=False)


class StatementObservation(StatementBase):
    __tablename__ = "execution_statement_observations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "source_sha256", "account_id"],
            [
                "execution_statement_documents.tenant_id",
                "execution_statement_documents.source_sha256",
                "execution_statement_documents.account_id",
            ],
        ),
        ForeignKeyConstraint(
            ["tenant_id", "account_id", "account_metadata_sha256"],
            [
                "execution_statement_accounts.tenant_id",
                "execution_statement_accounts.account_id",
                "execution_statement_accounts.account_metadata_sha256",
            ],
        ),
        UniqueConstraint("tenant_id", "source_sha256", "source_record_number"),
        Index("ix_statement_account_sequence", "tenant_id", "account_id", "sequence"),
        Index("ix_statement_account_known", "tenant_id", "account_id", "known_at", "sequence"),
        {"sqlite_autoincrement": True},
    )
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    fact_id: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    tenant_id: Mapped[str] = mapped_column(String, nullable=False)
    account_id: Mapped[str] = mapped_column(String, nullable=False)
    source_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    source_record_number: Mapped[int] = mapped_column(Integer, nullable=False)
    account_metadata_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    known_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_by: Mapped[str] = mapped_column(String, nullable=False)
    row_body_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    row_payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    currency: Mapped[str] = mapped_column(String(200), nullable=False)
    symbol_reported: Mapped[str] = mapped_column(String(200), nullable=False)
    fee_rate: Mapped[Decimal] = mapped_column(ExactNumeric(38, 18), nullable=False)
    fee: Mapped[Decimal] = mapped_column(ExactNumeric(38, 18), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(ExactNumeric(38, 18), nullable=False)
    balance_before: Mapped[Decimal] = mapped_column(ExactNumeric(38, 18), nullable=False)
    balance_after: Mapped[Decimal] = mapped_column(ExactNumeric(38, 18), nullable=False)
    balance_change: Mapped[Decimal] = mapped_column(ExactNumeric(38, 18), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)


class StatementImportRecord(StatementBase):
    __tablename__ = "execution_statement_imports"
    __table_args__ = (
        Index("ix_statement_import_account_known", "tenant_id", "account_id", "known_at"),
    )
    tenant_id: Mapped[str] = mapped_column(
        ForeignKey(Tenant.__table__.c.tenant_id), primary_key=True
    )
    request_id: Mapped[str] = mapped_column(String, primary_key=True)
    account_id: Mapped[str] = mapped_column(
        ForeignKey(Account.__table__.c.account_id), nullable=False
    )
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    result_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    recorded_by: Mapped[str] = mapped_column(String, nullable=False)
    known_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    request_payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    result_payload: Mapped[dict] = mapped_column(JSON, nullable=False)


for table in StatementBase.metadata.tables.values():
    for operation in ("UPDATE", "DELETE"):
        guard = DDL(
            f"CREATE TRIGGER {table.name}_no_{operation.lower()} BEFORE {operation} "
            f"ON {table.name} BEGIN SELECT RAISE(ABORT, 'execution_statements_append_only'); END"
        ).execute_if(dialect="sqlite")
        event.listen(table, "after_create", guard)
