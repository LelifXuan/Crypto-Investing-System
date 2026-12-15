"""The two OKX workspace instruments must work from a new local catalog."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from test_precompute import precompute_db as precompute_db

from app.api.v1.endpoints import bootstrap, trading_workspace
from app.core.config import settings
from app.core.db import db_manager
from app.db.models.instrument import Instrument
from app.services.trading_workspace.profiles import map_catalog_instrument


@pytest.fixture
async def local_catalog(precompute_db):
    async with db_manager.writer_session() as session:
        await bootstrap.seed_demo_data(session)


async def capability(session, instrument_id):
    payload = await trading_workspace.read_workspace_versions(
        market="traditional", instrument_id=instrument_id, session=session
    )
    assert not payload["capabilities"]["crypto"]["daily"]
    return payload["capabilities"]["traditional"]


@pytest.mark.parametrize(
    ("iid", "listed_at_ms", "tick"),
    [
        ("xqqq-usdt", 1784178000000, "0.01"),
        ("xaut-usdt", 1658200770000, "0.1"),
    ],
)
async def test_default_catalog_permits_cold_acquisition_without_candles(
    local_catalog, monkeypatch, iid, listed_at_ms, tick
):
    monkeypatch.setattr(settings, "research_external_reads_enabled", True)
    async with db_manager.session() as session:
        row = await session.get(Instrument, iid)
        mapped = map_catalog_instrument(row)
        assert mapped.instrument.valid_from == datetime.fromtimestamp(listed_at_ms // 1000, UTC)
        assert mapped.instrument.tick_size == Decimal(tick)
        assert mapped.instrument.lot_size == Decimal("0.000001")
        assert await capability(session, iid) == {"daily": True, "weekly": True}
        assert not await trading_workspace._load_candles(session, iid, "1d", 1)
        assert not await trading_workspace._load_candles(session, iid, "1w", 1)


async def test_legacy_seed_only_recovers_exact_missing_listing_without_editing_the_row(
    local_catalog,
):
    async with db_manager.session() as session:
        row = await session.get(Instrument, "xaut-usdt")
        expected = map_catalog_instrument(row).instrument.valid_from
        row.metadata_json["trading_workspace"].pop("valid_from")
        before = deepcopy(row.metadata_json)
        assert map_catalog_instrument(row).instrument.valid_from == expected
        assert row.metadata_json == before
        for meta in (
            {"seeded": False},
            {"okx": {"product_type": "spot", "instId": "XQQQ-USDT"}},
            {"valid_from": "not-a-clock"},
            {"valid_from": None},
        ):
            row.metadata_json = {**before, **meta}
            assert "valid_from" in map_catalog_instrument(row).missing_fields
        row.metadata_json = {**before, "valid_from": "2025-01-01T00:00:00Z"}
        assert map_catalog_instrument(row).instrument.valid_from.year == 2025
        await session.rollback()


@pytest.mark.parametrize("period", ["1d", "1w", None])
async def test_offline_view_looks_only_at_its_own_period(local_catalog, monkeypatch, period):
    monkeypatch.setattr(settings, "research_external_reads_enabled", False)

    async def archive(session, instrument_id, interval, limit):
        if interval != period:
            return []
        end = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        if interval == "1w":
            end -= timedelta(days=end.weekday())
        return [
            dict(
                ts_open=end - timedelta(days=7 if interval == "1w" else 1),
                created_at=end,
                source="okx:history-candles",
            )
        ]

    monkeypatch.setattr(trading_workspace, "_load_candles", archive)
    async with db_manager.session() as session:
        caps = await capability(session, "xqqq-usdt")
        assert caps["weekly"] is (period == "1w")
        assert caps["daily"] is (period == "1d")
        assert caps["reason"] == "no_closed_candles"


async def test_offline_known_head_is_reachable_even_if_archive_is_empty(local_catalog, monkeypatch):
    monkeypatch.setattr(settings, "research_external_reads_enabled", False)

    async def head(view_key):
        return view_key == "xqqq-usdt|weekly|traditional_weekly"

    monkeypatch.setattr(trading_workspace, "_published_head_exists", head)
    async with db_manager.session() as session:
        caps = await capability(session, "xqqq-usdt")
        assert caps["weekly"] and not caps["daily"]


async def test_symbol_conflict_never_enables_external_recovery(local_catalog, monkeypatch):
    monkeypatch.setattr(settings, "research_external_reads_enabled", True)
    async with db_manager.writer_session() as session:
        row = await session.get(Instrument, "xaut-usdt")
        row.metadata_json = {
            **row.metadata_json,
            "okx": {"instId": "XQQQ-USDT", "product_type": "spot"},
        }
    async with db_manager.session() as session:
        caps = await capability(session, "xaut-usdt")
        assert not caps["daily"] and not caps["weekly"]
