import subprocess
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.supply_provenance import verified_supply_schedule
from app.db.models.market import SupplyEventCalendarNode
from app.repositories.market_repository import MarketRepository


def node(**changes):
    return SimpleNamespace(
        node_id=changes.pop("node_id", "verified:plan"),
        payload_json={
            "provenance": {
                "schedule_verified": True,
                "source_url": "https://example.org/published-plan",
                "verified_at": "2026-10-18T00:00:00Z",
                "document_sha256": "a" * 64,
                **changes,
            }
        },
    )


def test_supply_plan_requires_original_document_and_aware_verification():
    now = datetime(2026, 10, 19, tzinfo=timezone.utc)
    assert verified_supply_schedule(node(), now=now)
    assert not verified_supply_schedule(node(document_sha256=None), now=now)
    assert not verified_supply_schedule(node(verified_at="2026-10-18"), now=now)
    assert not verified_supply_schedule(node(verified_at="2026-10-20T00:00:00Z"), now=now)
    assert not verified_supply_schedule(node(source_url="http://example.org/plan"), now=now)
    assert not verified_supply_schedule(node(node_id="node:hype-whitepaper-20261106"), now=now)


@pytest.mark.asyncio
async def test_legacy_supply_is_kept_for_audit_and_cannot_hide_a_verified_plan(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'supply.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(SupplyEventCalendarNode.__table__.create)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    at = datetime.now(timezone.utc)
    async with sessions() as session:
        for index in range(105):
            metadata = node(document_sha256=None).payload_json
            identifier = f"invalid:{index:04d}"
            if index == 0:
                identifier = "node:hype-whitepaper-20261106"
            if index == 104:
                identifier = "verified:plan"
                metadata = node().payload_json
            session.add(
                SupplyEventCalendarNode(
                    node_id=identifier,
                    event_id=identifier,
                    instrument_id="hype-usdt-perp",
                    asset="HYPE",
                    node_type="scheduled_unlock",
                    event_at=at,
                    source="publisher",
                    payload_json={**metadata, "nominal_unlock_qty": "9920000"},
                )
            )
        await session.commit()
        repository = MarketRepository(session)
        items = await repository.list_supply_calendar_nodes(limit=1)
        assert [item.node_id for item in items] == ["verified:plan"]
        assert (
            len(await repository.list_supply_calendar_nodes(limit=500, include_unverified=True))
            == 105
        )
        assert (
            await session.scalar(select(func.count()).select_from(SupplyEventCalendarNode)) == 105
        )
    await engine.dispose()


def test_calendar_missing_values_do_not_become_zero_market_value():
    path = Path(__file__).resolve().parents[1] / "app/static/pages/market_events.js"
    source = path.read_text(encoding="utf-8")
    functions = source[
        source.index("function compactNumber(") : source.index("function supplyCalendarListHtml(")
    ]
    result = subprocess.run(
        [
            "node",
            "-e",
            functions
            + """
if(usdValueLabel(null)!=='价值待确认') throw Error('missing value became zero');
if(markPriceLabel(null)!=='现价待确认') throw Error('missing price became zero');
if(compactNumber(null)!=='-') throw Error('missing quantity became zero');
if(usdValueLabel('0')!=='US$0') throw Error('real zero was lost');
""",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=10,
    )
    assert result.returncode == 0, result.stderr


def test_date_only_fixed_schedule_is_stable_in_negative_utc_offset():
    path = Path(__file__).resolve().parents[1] / "app/static/pages/market_events.js"
    source = path.read_text(encoding="utf-8")
    function = source[
        source.index("function supplyCalendarDateParts(") : source.index(
            "function supplyInstrumentLabel("
        )
    ]
    result = subprocess.run(
        [
            "node",
            "-e",
            function
            + """
process.env.TZ='America/Los_Angeles';
const day=supplyCalendarDateParts('2026-11-06T00:00:00Z','day');
if(day.year!=='2026'||day.monthDay!=='11/06') throw Error('fixed date shifted');
const timestamp=supplyCalendarDateParts('2026-11-06T00:00:00Z');
if(timestamp.monthDay!=='11/05') throw Error('timestamp display changed');
""",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
