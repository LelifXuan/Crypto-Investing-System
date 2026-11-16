"""Macro publication dates, actual releases and survey expectations are separate facts."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.db import db_manager
from app.core.macro_provenance import safe_event_values
from app.db.models.market import IndicatorDefinition, IndicatorObservation, MacroEventCalendar
from app.repositories.market_repository import MarketRepository
from app.services.indicator_monitoring import IndicatorMonitoringService
from app.services.macro_calendar import official_calendar_events
from app.services.macro_overview import _event_window


@pytest.fixture
async def calendar_db(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_url", f"sqlite+aiosqlite:///{tmp_path / 'calendar.db'}")
    await db_manager.disconnect()
    await db_manager.connect()
    await db_manager.create_schema()
    try:
        yield
    finally:
        await db_manager.disconnect()


def event(**overrides):
    values = dict(
        event_id="legacy-cpi",
        provider_key="bls",
        event_key="us_cpi",
        country_code="US",
        title="CPI",
        scheduled_at=datetime(2026, 9, 15, 13, 30, tzinfo=UTC),
        actual_value_num=Decimal("3.1"),
        consensus_value_num=Decimal("2.9"),
        previous_value_num=Decimal("2.8"),
        surprise_num=Decimal("0.2"),
        importance="high",
        status="released",
        source_ref="bls:us_cpi",
        payload_json={},
    )
    values.update(overrides)
    return MacroEventCalendar(**values)


def test_official_seed_has_no_fabricated_release_or_consensus():
    rows = official_calendar_events()
    assert {"us_cpi", "us_ppi", "us_nfp", "fomc"} <= {row.event_key for row in rows}
    assert all(row.actual_value_num is None for row in rows)
    assert all(row.consensus_value_num is None for row in rows)
    assert all(row.surprise_num is None for row in rows)
    assert all(row.status != "released" for row in rows)
    assert all(row.payload_json["provenance"]["schedule_verified"] for row in rows)


def test_bls_publication_dates_and_dst_are_not_guessed_from_month_weekday():
    rows = {
        row.payload_json["local_date"]: row
        for row in official_calendar_events()
        if row.event_key == "us_nfp"
    }
    assert rows["2027-01-08"].scheduled_at == datetime(2027, 1, 8, 13, 30, tzinfo=UTC)
    assert rows["2027-04-02"].scheduled_at == datetime(2027, 4, 2, 12, 30, tzinfo=UTC)


def test_date_only_fomc_is_not_an_intraday_event_window():
    rows = [row for row in official_calendar_events() if row.event_key == "fomc"]
    now = rows[0].scheduled_at - timedelta(hours=1)
    _, _, next_event = _event_window(rows, now)
    assert next_event is None


def test_original_release_requires_independently_verified_survey_expectation():
    row = event()
    assert safe_event_values(row)["actual_value_num"] is None
    assert safe_event_values(row)["surprise_num"] is None
    row.payload_json = {
        "provenance": {
            "actual": {
                "verified": True,
                "kind": "release_first_print",
                "source": "https://www.bls.gov/news.release/cpi.htm",
                "available_at": "2026-09-15T13:30:00Z",
            },
        }
    }
    values = safe_event_values(row)
    assert values["actual_value_num"] == Decimal("3.1")
    assert values["consensus_value_num"] is None
    assert values["surprise_num"] is None
    row.payload_json["provenance"]["consensus"] = {
        "verified": True,
        "source": "survey-provider",
        "available_at": "2026-09-15T12:00:00Z",
    }
    assert safe_event_values(row)["surprise_num"] == Decimal("0.2")
    row.payload_json["provenance"]["actual"]["kind"] = "revised_series_observation"
    assert safe_event_values(row)["surprise_num"] is None


@pytest.mark.asyncio
async def test_seed_is_local_idempotent_and_does_not_modify_legacy_facts(calendar_db, monkeypatch):
    import httpx

    async def fail_network(*args, **kwargs):
        raise AssertionError("seeding under the writer lock must not contact upstream")

    monkeypatch.setattr(httpx.AsyncClient, "request", fail_network)
    async with db_manager.writer_session() as session:
        legacy = event()
        session.add(legacy)
        await session.flush()
        repository = MarketRepository(session)
        service = IndicatorMonitoringService(repository)
        await service.seed_defaults()
        await service.ensure_macro_calendar()
        displayed = await repository.list_macro_events(limit=500)
        assert all(row.event_id != legacy.event_id for row in displayed)
        assert legacy.actual_value_num == Decimal("3.1")
        assert legacy.payload_json == {}
        assert await repository.latest_macro_event("us_cpi", released_only=True) is None
        audit = await repository.list_macro_events(limit=500, include_unverified=True)
        assert len(audit) == len(official_calendar_events()) + 1


@pytest.mark.asyncio
async def test_calendar_projection_never_dirties_stored_values(calendar_db):
    row = official_calendar_events()[0]
    row.actual_value_num = Decimal("999")
    row.consensus_value_num = Decimal("888")
    row.status = "released"
    async with db_manager.writer_session() as session:
        session.add(row)
        await session.flush()
        values = await MarketRepository(session).list_macro_events(limit=500)
        assert values[0].actual_value_num is None
        assert values[0].consensus_value_num is None
        assert row.actual_value_num == Decimal("999")
        assert row not in session.dirty


@pytest.mark.asyncio
async def test_schedule_refresh_preserves_verified_release_and_quarantines_old_stub(calendar_db):
    row = official_calendar_events()[0]
    row.actual_value_num = Decimal("3.1")
    row.consensus_value_num = Decimal("777")
    row.payload_json["provenance"]["actual"] = {
        "verified": True,
        "kind": "release_first_print",
        "source": "bls",
        "available_at": "2026-09-15T13:30:00Z",
    }
    async with db_manager.writer_session() as session:
        repository = MarketRepository(session)
        await repository.upsert_macro_event(row)
        await repository.upsert_macro_event(official_calendar_events()[0])
        stored = (await session.execute(select(MacroEventCalendar))).scalar_one()
        assert stored.actual_value_num == Decimal("3.1")
        assert stored.consensus_value_num is None
        assert stored.surprise_num is None
        assert stored.payload_json["legacy_quarantine"]["original_values"] == {
            "consensus_value_num": "777"
        }


@pytest.mark.asyncio
async def test_latest_observation_excludes_old_stub_before_ranking(calendar_db):
    now = datetime.now(UTC)
    base = dict(
        indicator_key="us_cpi",
        category="macro",
        timeframe="event",
        signal_state="neutral",
        source_provider="bls",
        source_granularity="event",
        run_id="test",
    )
    async with db_manager.writer_session() as session:
        session.add(
            IndicatorDefinition(
                indicator_key="us_cpi",
                display_name="CPI",
                category="macro",
                family="inflation",
                source_provider="bls",
                source_kind="release_series",
                calc_engine="raw",
            )
        )
        await session.flush()
        session.add_all(
            [
                IndicatorObservation(
                    **base,
                    observation_id="true",
                    dedupe_key="true",
                    observation_ts=now - timedelta(days=1),
                    effective_start_ts=now - timedelta(days=1),
                    value_num=Decimal("3.1"),
                    source_ref="bls:series:CUSR0000SA0",
                    value_json={"source_document": "official"},
                ),
                IndicatorObservation(
                    **base,
                    observation_id="stub",
                    dedupe_key="stub",
                    observation_ts=now,
                    effective_start_ts=now,
                    value_num=Decimal("9.9"),
                    source_ref="us_cpi",
                    value_json={
                        "actual": "9.9",
                        "consensus": "9.8",
                        "previous": "9.7",
                        "surprise": "0.1",
                    },
                ),
            ]
        )
        await session.flush()
        repository = MarketRepository(session)
        latest = await repository.list_latest_observations_by_key(category="macro")
        assert [item.observation_id for item in latest] == ["true"]
        history = await repository.list_indicator_observations(category="macro")
        assert [item.observation_id for item in history] == ["true"]
        assert (await repository.latest_observation("us_cpi")).observation_id == "true"
        assert len((await session.execute(select(IndicatorObservation))).scalars().all()) == 2


def test_calendar_ui_missing_forecast_is_not_zero_or_a_market_direction():
    path = Path(__file__).resolve().parents[1] / "app/static/pages/macro_calendar.js"
    source = path.read_text(encoding="utf-8")
    function = source[
        source.index("function diffDirection(item) {") : source.index(
            "\nfunction renderMacroValue("
        )
    ]
    script = (
        function
        + """
const missing=diffDirection({status:'released',actual_value_num:'3.1',consensus_value_num:null});
if(missing.diff!==null || missing.kind==='bearish') throw Error('missing forecast became a signal');
const known=diffDirection({status:'released',actual_value_num:'3.1',
  consensus_value_num:'2.9',surprise_num:'0.2'});
if(known.label!=='高于预期' || known.kind!=='event') {
  throw Error('surprise became a market direction');
}
"""
    )
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
