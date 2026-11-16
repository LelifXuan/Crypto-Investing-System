"""Immutable calculation capsules; independent of application startup metadata."""

from datetime import datetime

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


class EquityReportBase(DeclarativeBase):
    pass


class EquityReportFact(EquityReportBase):
    __tablename__ = "execution_equity_report_facts"
    __table_args__ = (
        CheckConstraint("period_end>period_start", name="ck_equity_report_period"),
        CheckConstraint(
            "known_as_of>=period_end AND published_at>=known_as_of", name="ck_equity_report_clocks"
        ),
        UniqueConstraint("account_id", "client_report_id", name="uq_equity_report_identity"),
        Index("ix_equity_report_account", "tenant_id", "account_id", "sequence"),
        {"sqlite_autoincrement": True},
    )
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True)
    report_id: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey(Tenant.__table__.c.tenant_id), nullable=False)
    account_id: Mapped[str] = mapped_column(
        ForeignKey(Account.__table__.c.account_id), nullable=False
    )
    client_report_id: Mapped[str] = mapped_column(String, nullable=False)
    formula_version: Mapped[str] = mapped_column(String, nullable=False)
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    known_as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_by: Mapped[str] = mapped_column(String, nullable=False)
    origin_request_id: Mapped[str] = mapped_column(String, nullable=False)
    economic_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    result_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    capture_payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    result_payload: Mapped[dict] = mapped_column(JSON, nullable=False)


class EquityReportAmount(EquityReportBase):
    __tablename__ = "execution_equity_report_amounts"
    report_id: Mapped[str] = mapped_column(ForeignKey(EquityReportFact.report_id), primary_key=True)
    amount_path: Mapped[str] = mapped_column(String, primary_key=True)
    # Exact ratios can exceed NUMERIC(38,18) after FX/repeating division. Store
    # their integer strings, not rounded decimals or SQLite REAL values.
    numerator: Mapped[str] = mapped_column(String(1024), nullable=False)
    denominator: Mapped[str] = mapped_column(String(1024), nullable=False)
    decimal: Mapped[str] = mapped_column(String(2048), nullable=False)


class EquityReportImport(EquityReportBase):
    __tablename__ = "execution_equity_report_imports"
    tenant_id: Mapped[str] = mapped_column(
        ForeignKey(Tenant.__table__.c.tenant_id), primary_key=True
    )
    request_id: Mapped[str] = mapped_column(String, primary_key=True)
    account_id: Mapped[str] = mapped_column(
        ForeignKey(Account.__table__.c.account_id), nullable=False
    )
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    result_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_by: Mapped[str] = mapped_column(String, nullable=False)
    request_payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    result_payload: Mapped[dict] = mapped_column(JSON, nullable=False)
