"""A subsequently verified statement time does not rewrite research history."""

from copy import deepcopy
from datetime import UTC, datetime

import pytest

from app.schemas.market import MacroEventCalendarRead
from app.services.macro_calendar import official_calendar_events
from app.services.macro_calendar_display import TIME_SOURCE, calendar_display


def records():
    return [
        MacroEventCalendarRead.model_validate(row).model_dump(mode="json")
        for row in official_calendar_events()
        if row.event_key == "fomc"
    ]


def test_current_calendar_time_is_dst_aware_without_mutating_original_records():
    items = records()
    original = deepcopy(items)
    view = calendar_display(items, now=datetime(2026, 10, 22, tzinfo=UTC))
    dates = {row["payload_json"]["local_date"]: row for row in view}
    assert dates["2026-10-28"]["scheduled_at"] == "2026-10-28T18:00:00+00:00"
    assert dates["2026-12-09"]["scheduled_at"] == "2026-12-09T19:00:00+00:00"
    assert items == original
    assert all(row["payload_json"]["provenance"]["time_precision"] == "date" for row in items)
    assert all(
        row["actual_value_num"] is None and row["consensus_value_num"] is None for row in view
    )
    assert all(row["status"] != "released" for row in view)
    assert view[0]["event_id"] == items[0]["event_id"]
    assert view[0]["payload_json"]["display_schedule"]["time_source"] == TIME_SOURCE


def test_naive_sqlite_utc_timestamp_is_never_interpreted_as_browser_local_time():
    row = {"scheduled_at": "2026-11-06T13:30:00", "event_key": "us_nfp"}
    assert calendar_display([row])[0]["scheduled_at"] == "2026-11-06T13:30:00+00:00"
    assert row["scheduled_at"] == "2026-11-06T13:30:00"


@pytest.mark.parametrize(
    "defect", ["before_known", "unverified", "unknown_date", "already_precise"]
)
def test_unverified_or_not_yet_known_schedule_does_not_gain_a_time(defect):
    row = records()[0]
    now = datetime(2026, 10, 22, tzinfo=UTC)
    if defect == "before_known":
        now = datetime(2026, 10, 20, tzinfo=UTC)
    elif defect == "unverified":
        row["payload_json"]["provenance"]["schedule_verified"] = False
    elif defect == "unknown_date":
        row["payload_json"]["local_date"] = "2030-01-01"
    else:
        row["payload_json"]["provenance"]["time_precision"] = "minute"
    projected = calendar_display([row], now=now)[0]
    assert datetime.fromisoformat(projected.pop("scheduled_at")) == datetime.fromisoformat(
        row["scheduled_at"].replace("Z", "+00:00")
    )
    assert projected == {key: value for key, value in row.items() if key != "scheduled_at"}


@pytest.mark.asyncio
async def test_calendar_rest_adds_display_time_without_rewriting_date_only_row(
    tmp_path, monkeypatch
):
    import httpx

    from app.cache.shared_query_cache import shared_query_cache
    from app.core.config import settings
    from app.core.db import db_manager
    from app.main import create_app
    from app.repositories.market_repository import MarketRepository

    monkeypatch.setattr(settings, "database_url", f"sqlite+aiosqlite:///{tmp_path / 'calendar.db'}")
    await db_manager.disconnect()
    await db_manager.connect()
    await db_manager.create_schema()
    try:
        row = next(
            item
            for item in official_calendar_events()
            if item.event_key == "fomc" and item.payload_json["local_date"] == "2026-10-28"
        )
        original_time = row.scheduled_at
        async with db_manager.writer_session() as session:
            await MarketRepository(session).upsert_macro_event(row)
            bls = next(
                item
                for item in official_calendar_events()
                if item.event_key == "us_nfp" and item.payload_json["local_date"] == "2026-11-06"
            )
            await MarketRepository(session).upsert_macro_event(bls)
        await shared_query_cache.invalidate_prefix("monitoring:macro_calendar:")
        transport = httpx.ASGITransport(app=create_app(enable_lifespan=False))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/api/v1/macro/calendar?limit=73")
        assert response.status_code == 200
        value = next(item for item in response.json() if item["event_id"] == row.event_id)
        assert datetime.fromisoformat(value["scheduled_at"]) == datetime(
            2026, 10, 28, 18, tzinfo=UTC
        )
        assert value["payload_json"]["provenance"]["time_precision"] == "minute"
        bls_value = next(item for item in response.json() if item["event_id"] == bls.event_id)
        assert datetime.fromisoformat(bls_value["scheduled_at"]) == datetime(
            2026, 11, 6, 13, 30, tzinfo=UTC
        )
        async with db_manager.session() as session:
            stored = next(
                item
                for item in await MarketRepository(session).list_macro_events(limit=73)
                if item.event_id == row.event_id
            )
            assert stored.scheduled_at.replace(tzinfo=UTC) == original_time
            assert stored.payload_json["provenance"]["time_precision"] == "date"
    finally:
        await db_manager.disconnect()


@pytest.mark.asyncio
async def test_calendar_filter_runs_after_verified_display_time_projection(monkeypatch):
    from app.api.v1.endpoints.monitoring import list_macro_calendar
    from app.cache.shared_query_cache import shared_query_cache
    from app.services import macro_calendar_display as display

    row = next(
        item
        for item in official_calendar_events()
        if item.event_key == "fomc" and item.payload_json["local_date"] == "2026-10-28"
    )
    row.status = "awaiting_release"
    calls = []

    async def read(self, **kwargs):
        calls.append(kwargs)
        return [row]

    original = display.calendar_display
    monkeypatch.setattr(
        "app.repositories.market_repository.MarketRepository.list_macro_events", read
    )
    monkeypatch.setattr(
        display,
        "calendar_display",
        lambda rows: original(rows, now=datetime(2026, 10, 28, 8, tzinfo=UTC)),
    )
    await shared_query_cache.invalidate_prefix("monitoring:macro_calendar:")
    result = await list_macro_calendar(event_key="fomc", status="scheduled", limit=71, session=None)
    assert len(result) == 1 and result[0].status == "scheduled"
    assert calls[0]["status"] is None
