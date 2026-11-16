"""Append-only report prerequisites, separate from automatic startup metadata."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.db.models.account import Account
from app.db.models.core_entities import Tenant
from app.db.types import ExactNumeric


class ReportInputBase(DeclarativeBase):
    pass


class ReportInputFact(ReportInputBase):
    __tablename__ = "execution_report_input_facts"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('ACCOUNT_DECLARATION','SETTLEMENT_SELECTION','FX_QUOTE','MARK_QUOTE')",
            name="ck_report_input_kind",
        ),
        CheckConstraint("through_at>=effective_at", name="ck_report_input_clocks"),
        CheckConstraint("known_at>=through_at", name="ck_report_input_knowledge"),
        UniqueConstraint(
            "source", "account_id", "kind", "input_id", name="uq_report_input_identity"
        ),
        Index("ix_report_input_account_known", "tenant_id", "account_id", "known_at", "sequence"),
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
    input_id: Mapped[str] = mapped_column(String, nullable=False)
    effective_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    through_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    known_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_by: Mapped[str] = mapped_column(String, nullable=False)
    origin_request_id: Mapped[str] = mapped_column(String, nullable=False)
    economic_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)


class ReportInputAmount(ReportInputBase):
    __tablename__ = "execution_report_input_amounts"
    fact_id: Mapped[str] = mapped_column(ForeignKey(ReportInputFact.fact_id), primary_key=True)
    amount_path: Mapped[str] = mapped_column(String, primary_key=True)
    amount: Mapped[Decimal] = mapped_column(ExactNumeric(38, 18), nullable=False)


class ReportInputEvidence(ReportInputBase):
    __tablename__ = "execution_report_input_evidence"
    fact_id: Mapped[str] = mapped_column(ForeignKey(ReportInputFact.fact_id), primary_key=True)
    document_sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    row_reference: Mapped[str] = mapped_column(String, primary_key=True)
    known_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_by: Mapped[str] = mapped_column(String, nullable=False)


class ReportInputImportRecord(ReportInputBase):
    __tablename__ = "execution_report_input_imports"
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
