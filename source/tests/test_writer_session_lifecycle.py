"""SQLite writer ownership must be cleared on setup failure and cancellation."""

import asyncio
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.core.db import DatabaseManager
from app.db.models.market import MarketEvent


def assert_released(manager):
    assert not manager._write_lock.locked()
    assert manager._write_lock_holder is None
    assert manager._writer_owner is None
    assert manager._ambient_writer_session is None
    assert manager._writer_depth == 0


def event(event_id):
    return MarketEvent(
        event_id=event_id,
        category="news",
        title="fixture",
        source="test",
        reliability="high",
        ts_event=datetime.now(UTC),
    )


@pytest.mark.asyncio
async def test_failed_close_keeps_lock_until_cleanup_and_releases_owner():
    manager = DatabaseManager()

    class FailingCloseSession:
        async def commit(self):
            pass

        async def close(self):
            assert manager._write_lock.locked()
            assert manager._write_lock_holder is not None
            raise RuntimeError("close failed")

    manager._session_factory = FailingCloseSession
    with pytest.raises(RuntimeError, match="close failed"):
        async with manager.writer_session():
            pass
    assert_released(manager)


@pytest.mark.asyncio
async def test_failed_session_initialization_releases_owner_and_later_writer_works(
    tmp_path, monkeypatch
):
    manager = DatabaseManager()
    with pytest.raises(RuntimeError, match="Session factory has not been initialized"):
        async with manager.writer_session():
            raise AssertionError("uninitialized session must not be yielded")
    assert_released(manager)

    monkeypatch.setattr(
        settings, "database_url", f"sqlite+aiosqlite:///{(tmp_path / 'writer.db').as_posix()}"
    )
    await manager.connect()
    await manager.create_schema()
    try:
        factory = manager._session_factory

        def unavailable_factory():
            raise RuntimeError("session setup failed")

        manager._session_factory = unavailable_factory
        with pytest.raises(RuntimeError, match="session setup failed"):
            async with manager.writer_session():
                raise AssertionError("failed factory must not yield")
        assert_released(manager)
        manager._session_factory = factory
        async with manager.writer_session() as session:
            session.add(event("recovered"))
        async with manager.session() as session:
            assert await session.scalar(select(func.count()).select_from(MarketEvent)) == 1
        assert_released(manager)
    finally:
        await manager.disconnect()


@pytest.mark.asyncio
async def test_cancelled_writer_rolls_back_and_next_transaction_commits(tmp_path, monkeypatch):
    monkeypatch.setattr(
        settings, "database_url", f"sqlite+aiosqlite:///{(tmp_path / 'writer.db').as_posix()}"
    )
    manager = DatabaseManager()
    await manager.connect()
    await manager.create_schema()
    entered = asyncio.Event()
    try:

        async def interrupted():
            async with manager.writer_session() as session:
                session.add(event("cancelled"))
                await session.flush()
                entered.set()
                await asyncio.Event().wait()

        task = asyncio.create_task(interrupted())
        await asyncio.wait_for(entered.wait(), timeout=3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert_released(manager)
        async with manager.session() as session:
            assert await session.scalar(select(func.count()).select_from(MarketEvent)) == 0
        async with manager.writer_session() as session:
            session.add(event("committed"))
        async with manager.session() as session:
            assert await session.scalar(select(func.count()).select_from(MarketEvent)) == 1
        assert_released(manager)
    finally:
        await manager.disconnect()
