"""Lossless compressed strategy evidence, mixed with legacy JSON text."""

import json
import sqlite3
from datetime import UTC, datetime

import pytest
from sqlalchemy import JSON, Column, Integer, MetaData, Table, create_engine, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from app.db.compact_json import MAGIC, CompactStrategyJSON, decode_json_text, encode_json_text
from app.db.models.market import StrategyDecision
from app.repositories.market_repository import MarketRepository


def test_original_json_bytes_round_trip_including_whitespace_and_unicode():
    text = (
        '{  "证明" : ["保留顺序", "precision 0.000000000000000001"], "x": "' + "重复" * 1200 + '" }'
    )
    stored = encode_json_text(text)
    assert isinstance(stored, bytes) and stored.startswith(MAGIC)
    assert len(stored) < len(text.encode("utf-8"))
    assert decode_json_text(stored).encode("utf-8") == text.encode("utf-8")
    assert encode_json_text('{"x": 1}') == '{"x": 1}'


@pytest.mark.parametrize("corruption", ["truncated", "digest", "tail", "body"])
def test_corrupt_compressed_document_is_never_silently_read(corruption):
    blob = encode_json_text(json.dumps({"evidence": "x" * 10000}))
    assert isinstance(blob, bytes)
    if corruption == "truncated":
        blob = blob[: len(MAGIC) + 2]
    elif corruption == "digest":
        data = bytearray(blob)
        data[len(MAGIC) + 8] ^= 1
        blob = bytes(data)
    elif corruption == "tail":
        blob += b"extra"
    else:
        data = bytearray(blob)
        data[-2] ^= 1
        blob = bytes(data)
    with pytest.raises(ValueError, match="strategy_json_"):
        decode_json_text(blob)


def test_json_null_remains_json_text_not_sql_null():
    engine = create_engine("sqlite://")
    metadata = MetaData()
    documents = Table(
        "documents",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("value", CompactStrategyJSON(), nullable=False),
    )
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(documents.insert(), [{"value": None}, {"value": JSON.NULL}])
        raw = connection.exec_driver_sql("SELECT typeof(value), value FROM documents").all()
        assert raw == [("text", "null"), ("text", "null")]
        assert connection.execute(select(documents.c.value)).scalars().all() == [None, None]
    engine.dispose()


def test_legacy_json_serializer_accepts_escaped_lone_surrogates():
    engine = create_engine("sqlite://")
    metadata = MetaData()
    documents = Table(
        "documents",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("value", CompactStrategyJSON(), nullable=False),
    )
    metadata.create_all(engine)
    value = {"observation": "\ud800" * 1000}
    with engine.begin() as connection:
        connection.execute(documents.insert(), {"value": value})
        assert connection.execute(select(documents.c.value)).scalar_one() == value
    engine.dispose()


def test_sqlite_orm_reads_legacy_text_and_new_compressed_rows(tmp_path):
    path = tmp_path / "strategy.db"
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    StrategyDecision.__table__.create(engine)
    old_json = '{ "旧字段" : [1, 2], "price": "0.000000000000000001" }'
    with sqlite3.connect(path) as connection:
        connection.execute(
            """INSERT INTO strategy_decision
            (decision_id,instrument_id,timeframe,decision_ts,action,direction,model_version,
             config_version,input_hash,evidence_json,conflict_json,action_plan_json,payload_json)
             VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                "old",
                "test",
                "1h",
                "2026-01-01 00:00:00",
                "observe",
                "neutral",
                "v1",
                "v1",
                "old-hash",
                old_json,
                "[]",
                "{}",
                old_json,
            ),
        )
        connection.commit()
    new_payload = {"items": [{"说明": "历史证据" * 1000, "price": "1.000000000000000001"}]}
    with Session(engine) as session:
        session.add(
            StrategyDecision(
                decision_id="new",
                instrument_id="test",
                timeframe="1h",
                decision_ts=datetime.now(UTC),
                action="observe",
                direction="neutral",
                model_version="v2",
                config_version="v2",
                input_hash="new-hash",
                evidence_json=[new_payload],
                conflict_json=[],
                action_plan_json={},
                payload_json=new_payload,
            )
        )
        session.commit()
    with sqlite3.connect(path) as connection:
        rows = connection.execute(
            "SELECT decision_id,typeof(evidence_json),evidence_json "
            "FROM strategy_decision ORDER BY id"
        ).fetchall()
    assert rows[0][1] == "text" and rows[0][2] == old_json
    assert rows[1][1] == "blob" and rows[1][2].startswith(MAGIC)
    with Session(engine) as session:
        rows = list(session.scalars(select(StrategyDecision).order_by(StrategyDecision.id)))
        assert rows[0].evidence_json == json.loads(old_json)
        assert rows[1].evidence_json == [new_payload]
        assert rows[1].payload_json == new_payload
    engine.dispose()


@pytest.mark.asyncio
async def test_compressed_decision_insert_remains_idempotent(tmp_path):
    path = tmp_path / "audit.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{path.as_posix()}")
    async with engine.begin() as connection:
        await connection.run_sync(StrategyDecision.__table__.create)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    def decision(sequence):
        return StrategyDecision(
            decision_id="stable",
            instrument_id="test",
            timeframe="1h",
            decision_ts=datetime.now(UTC),
            action="observe",
            direction="neutral",
            model_version="v1",
            config_version="v1",
            input_hash="same-input",
            evidence_json=[{"text": "证据" * 1000, "sequence": sequence}],
            conflict_json=[],
            action_plan_json={},
            payload_json={"text": "证据" * 1000, "sequence": sequence},
        )

    async with sessions.begin() as session:
        repo = MarketRepository(session)
        first = await repo.add_strategy_decision(decision(1))
        duplicate = await repo.add_strategy_decision(decision(2))
        assert first.id == duplicate.id
        assert duplicate.payload_json["sequence"] == 1
    await engine.dispose()
    with sqlite3.connect(path) as connection:
        assert connection.execute(
            "SELECT count(*),min(typeof(payload_json)) FROM strategy_decision"
        ).fetchone() == (1, "blob")
