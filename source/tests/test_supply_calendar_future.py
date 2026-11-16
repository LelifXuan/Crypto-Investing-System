"""The upcoming supply calendar must advance without deleting history."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1.endpoints import market_events
from app.db.models.market import SupplyEventCalendarNode
from app.repositories.market_repository import MarketRepository
from app.services.research_supply_schedule import BUILTIN_HYPE_SCHEDULE

UTC = timezone.utc


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("as_of", "expected_first"),
    [
        (datetime(2026, 11, 6, 18, tzinfo=UTC), "2026-11-06"),
        (datetime(2026, 11, 7, 0, tzinfo=UTC), "2026-12-06"),
        (datetime(2027, 11, 7, 0, tzinfo=UTC), None),
    ],
)
async def test_date_only_schedule_remains_through_its_day_but_not_after(
    monkeypatch, as_of, expected_first
):
    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return as_of.astimezone(tz) if tz else as_of.replace(tzinfo=None)

    class EmptyRepository:
        def __init__(self, session):
            pass

        async def list_supply_calendar_nodes(self, limit, **kwargs):
            return []

        async def latest_mark(self, instrument_id):
            return None

    monkeypatch.setattr(market_events, "datetime", FrozenDateTime)
    monkeypatch.setattr(market_events, "MarketRepository", EmptyRepository)
    response = await market_events.list_supply_event_calendar(limit=100, session=None, _=None)
    hype = [item for item in response.items if item.asset == "HYPE"]
    assert (hype[0].event_at.date().isoformat() if hype else None) == expected_first
    assert len(BUILTIN_HYPE_SCHEDULE.nodes) == 13  # historical source remains intact


@pytest.mark.asyncio
async def test_old_events_do_not_consume_limit_or_remove_stored_history(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'supply.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(SupplyEventCalendarNode.__table__.create)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    now = datetime(2026, 11, 7, 12, tzinfo=UTC)
    provenance = {
        "schedule_verified": True,
        "source_url": "https://example.org/schedule",
        "verified_at": "2026-10-18T00:00:00Z",
        "document_sha256": "a" * 64,
    }
    async with sessions() as session:
        for index in range(105):
            session.add(
                SupplyEventCalendarNode(
                    node_id=f"past:{index:03d}",
                    event_id=f"past:{index:03d}",
                    instrument_id="btc-usdt-perp",
                    asset="BTC",
                    node_type="scheduled_unlock",
                    event_at=now - timedelta(minutes=105 - index),
                    source="publisher",
                    payload_json={"provenance": provenance},
                )
            )
        for node_id, at, precision in (
            ("today", now.replace(hour=0), "day"),
            ("future", now + timedelta(hours=1), "timestamp"),
        ):
            session.add(
                SupplyEventCalendarNode(
                    node_id=node_id,
                    event_id=node_id,
                    instrument_id="btc-usdt-perp",
                    asset="BTC",
                    node_type="scheduled_unlock",
                    event_at=at,
                    source="publisher",
                    payload_json={"provenance": provenance, "event_time_precision": precision},
                )
            )
        await session.commit()
        repository = MarketRepository(session)
        upcoming = await repository.list_supply_calendar_nodes(limit=2, as_of=now)
        assert [item.node_id for item in upcoming] == ["today", "future"]
        assert (
            await session.scalar(select(func.count()).select_from(SupplyEventCalendarNode)) == 107
        )
    await engine.dispose()
