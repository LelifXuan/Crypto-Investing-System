from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
    literal,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class EventStore(Base):
    __tablename__ = "event_store"

    event_id: Mapped[str] = mapped_column(Text, primary_key=True)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    partition_key: Mapped[str] = mapped_column(Text, nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    ts_event: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ts_ingest: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    trace_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    span_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


def indexed_event_text(key: str):
    """Fixed JSON paths must match the expression index, values remain bound.

    A bound JSON path hides the expression from SQLite's planner. Only these
    code-owned keys can be literalized; never pass request data as a path.
    """
    if key not in {"asset", "metric"}:
        raise ValueError("unsupported_indexed_event_path")
    return EventStore.payload[
        literal(key, type_=JSON.JSONStrIndexType, literal_execute=True)
    ].as_string()


RESEARCH_QUERY_INDEXES = (
    Index(
        "ix_research_event_partition_known",
        EventStore.event_type,
        EventStore.partition_key,
        EventStore.ts_ingest.desc(),
        EventStore.event_id,
    ),
    Index(
        "ix_research_metric_event_known",
        EventStore.event_type,
        EventStore.source,
        indexed_event_text("asset"),
        indexed_event_text("metric"),
        EventStore.ts_event.desc(),
        EventStore.ts_ingest.desc(),
        EventStore.event_id,
        sqlite_where=EventStore.event_type == "research.evidence.v1",
        postgresql_where=EventStore.event_type == "research.evidence.v1",
    ),
)


class EventOutbox(Base):
    __tablename__ = "event_outbox"

    outbox_id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(
        ForeignKey("event_store.event_id", ondelete="CASCADE"), nullable=False, unique=True
    )
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="PENDING")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class IdempotencyKeyRecord(Base):
    __tablename__ = "idempotency_keys"
    __table_args__ = (
        UniqueConstraint("idempotency_key", "request_path", name="uq_idempotency_keys_path_key"),
    )

    key_id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    request_path: Mapped[str] = mapped_column(Text, nullable=False)
    request_hash: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False, default="PROCESSING")
    response_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    response_body: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
