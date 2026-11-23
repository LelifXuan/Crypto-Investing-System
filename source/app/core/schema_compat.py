from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.research_schema import ensure_research_indexes
from app.db.base import Base
from app.db.models.market import (
    ComputedDatasetCache,
    VolatilityFeatureObservation,
    VolatilityResearchSnapshot,
)

VOLATILITY_RESEARCH_TABLES = [
    VolatilityResearchSnapshot.__table__,
    VolatilityFeatureObservation.__table__,
]

PAGE_SNAPSHOT_COLUMNS = {
    "cache_state": "VARCHAR NOT NULL DEFAULT 'missing'",
    "data_ts": "DATETIME",
    "source_version": "VARCHAR NOT NULL DEFAULT 'v1'",
    "cost_ms": "INTEGER",
}

# 2026-11-20（Codex 复核 T03）：market_candles 增加「收盘后确认时刻」。
#
# 为什么不复用 created_at：created_at 的语义是**首次**入库时刻，是「这份字节版本
# 何时开始存在」的唯一证据，不能被后续确认覆盖。但 provider 响应含形成中的那根，
# 盘中入库只有半根；收盘后若来源返回**完全相同的值**，按「值未变不写」跳过，该根
# 就永远拿不到「收盘后才确认」的证据，被 verified_closed_row 永久排除（Codex 用
# 内存库复现：收盘前写入 → 收盘后同值 upsert → 仍返回 False）。加这一列既保住
# 首次入库语义，又能记录可核验的收盘后确认。
MARKET_CANDLE_COLUMNS = {
    "closed_confirmed_at": "DATETIME",
}


async def ensure_schema_compatibility(engine: AsyncEngine) -> None:
    url = str(engine.url)
    if url.startswith("sqlite"):
        await _ensure_sqlite_schema_compatibility(engine)
    else:
        await _ensure_postgres_schema_compatibility(engine)


async def _ensure_sqlite_schema_compatibility(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        # Compatibility is installed before workers; commit the complete schema
        # transaction before any application request or background writer runs.
        await conn.run_sync(ensure_research_indexes)
        await conn.run_sync(
            lambda sync_conn: Base.metadata.create_all(
                sync_conn,
                tables=[ComputedDatasetCache.__table__, *VOLATILITY_RESEARCH_TABLES],
            )
        )
        rows = await conn.execute(text("PRAGMA table_info(page_snapshot_cache)"))
        columns = {row[1] for row in rows.fetchall()}
        for name, ddl in PAGE_SNAPSHOT_COLUMNS.items():
            if name not in columns:
                await conn.execute(text(f"ALTER TABLE page_snapshot_cache ADD COLUMN {name} {ddl}"))

        # 2026-11-20（Codex 复核 T03）：market_candles.closed_confirmed_at。
        # 老库缺该列；新库由 ORM metadata 建表时已含。历史行保持 NULL——那表示
        # 「这次升级之前没有记录收盘后确认」，不是「已确认」。不改写既有事实。
        rows = await conn.execute(
            text("SELECT name FROM sqlite_master WHERE type='table' AND name='market_candles'")
        )
        if rows.fetchone() is not None:
            rows = await conn.execute(text("PRAGMA table_info(market_candles)"))
            columns = {row[1] for row in rows.fetchall()}
            for name, ddl in MARKET_CANDLE_COLUMNS.items():
                if name not in columns:
                    await conn.execute(text(f"ALTER TABLE market_candles ADD COLUMN {name} {ddl}"))

        await conn.execute(
            text(
                """
                UPDATE page_snapshot_cache
                   SET cache_state = COALESCE(NULLIF(status, ''), 'missing')
                 WHERE cache_state IS NULL OR cache_state = '' OR cache_state = 'missing'
                """
            )
        )
        await conn.execute(
            text(
                """
                UPDATE page_snapshot_cache
                   SET source_version = COALESCE(NULLIF(source_version, ''), 'v1')
                 WHERE source_version IS NULL OR source_version = ''
                """
            )
        )
        await conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS idx_page_snapshot_cache_state_v2 "
                "ON page_snapshot_cache(cache_state)"
            )
        )
        await conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS idx_page_snapshot_cache_data_ts "
                "ON page_snapshot_cache(data_ts)"
            )
        )
        await conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS idx_page_snapshot_cache_source_version "
                "ON page_snapshot_cache(source_version)"
            )
        )
        # 2026-08-11: 市场事件冻结标记（仅当表存在时执行）
        rows = await conn.execute(
            text("SELECT name FROM sqlite_master WHERE type='table' AND name='market_events'")
        )
        if rows.fetchone() is not None:
            rows = await conn.execute(text("PRAGMA table_info(market_events)"))
            columns = {row[1] for row in rows.fetchall()}
            if "is_frozen" not in columns:
                await conn.execute(
                    text(
                        "ALTER TABLE market_events ADD COLUMN is_frozen BOOLEAN NOT NULL DEFAULT 0"
                    )
                )
            await conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS idx_market_events_is_frozen "
                    "ON market_events(is_frozen)"
                )
            )


async def _ensure_postgres_schema_compatibility(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.run_sync(
            lambda sync_conn: Base.metadata.create_all(
                sync_conn,
                tables=[ComputedDatasetCache.__table__, *VOLATILITY_RESEARCH_TABLES],
            )
        )
        await conn.execute(
            text(
                """
                ALTER TABLE page_snapshot_cache
                ADD COLUMN IF NOT EXISTS cache_state VARCHAR NOT NULL DEFAULT 'missing',
                ADD COLUMN IF NOT EXISTS data_ts TIMESTAMP WITH TIME ZONE NULL,
                ADD COLUMN IF NOT EXISTS source_version VARCHAR NOT NULL DEFAULT 'v1',
                ADD COLUMN IF NOT EXISTS cost_ms INTEGER NULL
                """
            )
        )
        await conn.execute(
            text(
                """
                UPDATE page_snapshot_cache
                   SET cache_state = COALESCE(NULLIF(status, ''), 'missing')
                 WHERE cache_state IS NULL OR cache_state = '' OR cache_state = 'missing'
                """
            )
        )
        await conn.execute(
            text(
                """
                UPDATE page_snapshot_cache
                   SET source_version = COALESCE(NULLIF(source_version, ''), 'v1')
                 WHERE source_version IS NULL OR source_version = ''
                """
            )
        )
        await conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS idx_page_snapshot_cache_state_v2 "
                "ON page_snapshot_cache(cache_state)"
            )
        )
        await conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS idx_page_snapshot_cache_data_ts "
                "ON page_snapshot_cache(data_ts)"
            )
        )
        await conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS idx_page_snapshot_cache_source_version "
                "ON page_snapshot_cache(source_version)"
            )
        )
        # 2026-08-11: 市场事件冻结标记
        await conn.execute(
            text(
                """
                ALTER TABLE market_events
                ADD COLUMN IF NOT EXISTS is_frozen BOOLEAN NOT NULL DEFAULT FALSE
                """
            )
        )
        # 2026-11-20: market_candles 收盘后确认列（与 SQLite 侧同口径）。
        await conn.execute(
            text(
                "ALTER TABLE market_candles "
                "ADD COLUMN IF NOT EXISTS closed_confirmed_at TIMESTAMP WITH TIME ZONE NULL"
            )
        )
        await conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS idx_market_events_is_frozen ON market_events(is_frozen)"
            )
        )
