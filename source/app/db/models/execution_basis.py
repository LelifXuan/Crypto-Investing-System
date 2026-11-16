"""Independent append-only basis tables; ordinary application Base is untouched."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.db.models.account import Account
from app.db.models.core_entities import Tenant
from app.db.models.execution import SpecificationFact
from app.db.types import ExactNumeric


class BasisBase(DeclarativeBase):
    pass


class BasisFact(BasisBase):
    __tablename__ = "execution_basis_facts"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('WALLET_OPENING','POSITION_OPENING','COVERAGE_DECLARATION')",
            name="ck_basis_kind",
        ),
        CheckConstraint(
            "complete_currency_set IS NULL OR complete_currency_set IN (FALSE,TRUE)",
            name="ck_basis_complete_bool",
        ),
        CheckConstraint(
            "(kind='WALLET_OPENING' AND spec_id IS NULL AND currency IS NULL AND "
            "through_at IS NULL AND complete_currency_set IS NOT NULL) OR "
            "(kind='POSITION_OPENING' AND spec_id IS NOT NULL AND currency IS NULL AND "
            "through_at IS NULL AND complete_currency_set IS NULL) OR "
            "(kind='COVERAGE_DECLARATION' AND through_at IS NOT NULL AND "
            "through_at>=effective_at AND complete_currency_set IS NULL AND ((spec_id "
            "IS NOT NULL AND currency IS NULL) OR (spec_id IS NULL AND currency IS NOT "
            "NULL)))",
            name="ck_basis_scope_shape",
        ),
        UniqueConstraint(
            "source",
            "account_id",
            "kind",
            "identity_key",
            name="uq_basis_source_account_kind_identity",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "spec_id"], [SpecificationFact.tenant_id, SpecificationFact.spec_id]
        ),
        Index("ix_basis_account_known", "tenant_id", "account_id", "known_at", "sequence"),
        {"sqlite_autoincrement": True},
    )
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True)
    fact_id: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey(Tenant.__table__.c.tenant_id), nullable=False)
    account_id: Mapped[str] = mapped_column(
        ForeignKey(Account.__table__.c.account_id), nullable=False
    )
    source: Mapped[str] = mapped_column(String, nullable=False)
    kind: Mapped[str] = mapped_column(String, nullable=False)
    identity_key: Mapped[str] = mapped_column(String, nullable=False)
    effective_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    through_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    known_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_by: Mapped[str] = mapped_column(String, nullable=False)
    # The creator receipt is committed atomically. Readback checks this link;
    # avoiding a circular FK keeps the fact/receipt migration deterministic.
    origin_request_id: Mapped[str] = mapped_column(String, nullable=False)
    spec_id: Mapped[str | None] = mapped_column(String)
    currency: Mapped[str | None] = mapped_column(String)
    complete_currency_set: Mapped[bool | None] = mapped_column(Boolean)
    economic_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)


class WalletBalance(BasisBase):
    __tablename__ = "execution_basis_wallet_balances"
    fact_id: Mapped[str] = mapped_column(ForeignKey(BasisFact.fact_id), primary_key=True)
    currency: Mapped[str] = mapped_column(String, primary_key=True)
    amount: Mapped[Decimal] = mapped_column(ExactNumeric(38, 18), nullable=False)


class PositionLot(BasisBase):
    __tablename__ = "execution_basis_position_lots"
    __table_args__ = (
        UniqueConstraint("fact_id", "lot_id", name="uq_basis_lot_identity"),
        CheckConstraint("fifo_order>=0", name="ck_basis_fifo_order"),
    )
    fact_id: Mapped[str] = mapped_column(ForeignKey(BasisFact.fact_id), primary_key=True)
    fifo_order: Mapped[int] = mapped_column(Integer, primary_key=True)
    lot_id: Mapped[str] = mapped_column(String, nullable=False)
    signed_quantity: Mapped[Decimal] = mapped_column(ExactNumeric(38, 18), nullable=False)
    entry_price: Mapped[Decimal] = mapped_column(ExactNumeric(38, 18), nullable=False)


class BasisEvidence(BasisBase):
    __tablename__ = "execution_basis_evidence"
    fact_id: Mapped[str] = mapped_column(ForeignKey(BasisFact.fact_id), primary_key=True)
    document_sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    row_reference: Mapped[str] = mapped_column(String, primary_key=True)
    known_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_by: Mapped[str] = mapped_column(String, nullable=False)


class BasisImportRecord(BasisBase):
    __tablename__ = "execution_basis_imports"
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
