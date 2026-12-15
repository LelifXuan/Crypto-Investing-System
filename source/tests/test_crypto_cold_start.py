"""Gate Crypto workspace identity and cold-write regressions."""

from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from test_precompute import precompute_db as precompute_db

from app.api.v1.endpoints import bootstrap, trading_workspace
from app.core.config import settings
from app.core.db import db_manager
from app.db.models.instrument import Instrument
from app.db.models.market import MarketCandle
from app.integrations.gateio import GateIOPublicClient
from app.repositories.market_repository import MarketRepository
from app.services.market_candle_refresh import (
    CandleRefreshUnavailable,
    apply_candle_refresh,
    prepare_candle_refresh,
)
from app.services.trading_workspace.input_refresh import refresh_workspace_candles
from app.services.trading_workspace.profiles import map_catalog_instrument

SPECS = {
    "btc-usdt-perp": (1574035200, "0.1", "1", "0.0001"),
    "eth-usdt-perp": (1574208000, "0.01", "0.1", "0.01"),
    "hype-usdt-perp": (1734608840, "0.001", "1", "0.1"),
    "okb-usdt-perp": (1582502400, "0.01", "1", "0.1"),
}


@pytest.fixture
async def fresh_gate_catalog(precompute_db, monkeypatch):
    monkeypatch.setattr(settings, "research_external_reads_enabled", True)
    async with db_manager.writer_session() as session:
        # The common fixture already inserted a non-seeded BTC row.
        await session.delete(await session.get(Instrument, "btc-usdt-perp"))
        await session.flush()
        await bootstrap.seed_demo_data(session)


@pytest.mark.parametrize("iid", SPECS)
async def test_new_catalog_and_exact_old_template_resolve_the_same_contract(
    fresh_gate_catalog, iid
):
    async with db_manager.session() as session:
        row = await session.get(Instrument, iid)
        mapped = map_catalog_instrument(row).instrument
        ts, tick, lot, mult = SPECS[iid]
        assert mapped.valid_from == datetime.fromtimestamp(ts, UTC)
        assert mapped.calendar_id == "crypto-24x7" and mapped.product == "perp"
        assert (mapped.tick_size, mapped.lot_size, mapped.multiplier) == tuple(
            map(Decimal, (tick, lot, mult))
        )
        versions = await trading_workspace.read_workspace_versions(
            market="crypto", instrument_id=iid, session=session
        )
        assert versions["instruments"]["crypto"] == list(SPECS)
        cap = versions["capabilities"]["crypto"]
        assert all(cap[k] for k in ("weekly", "daily", "h4"))
        assert cap["structure_source"] == "unconfirmed"
        assert not versions["capabilities"]["traditional"]["weekly"]
        row.metadata_json = {k: v for k, v in row.metadata_json.items() if k != "trading_workspace"}
        row.tick_size, row.lot_size, row.contract_multiplier = map(Decimal, ("0.1", "0.001", "1"))
        meta = deepcopy(row.metadata_json)
        assert map_catalog_instrument(row).instrument == mapped
        assert meta == row.metadata_json and row.contract_multiplier == Decimal("1")
        assert map_catalog_instrument(row, overrides={"valid_from": None}).instrument is None
        for change in (
            {"valid_from": None},
            {"calendar_id": "custom"},
            {"seeded": False},
            {"trading_workspace": {}},
            {"gateio": {**meta["gateio"], "contract": "SOL_USDT"}},
        ):
            row.metadata_json = {**meta, **change}
            assert map_catalog_instrument(row).instrument is None
        row.metadata_json = meta
        row.tick_size = Decimal("0.2")
        assert map_catalog_instrument(row).instrument is None
        row.metadata_json = {
            **meta,
            "trading_workspace": {"calendar_id": "custom", "valid_from": "2020-11-03T00:00:00Z"},
        }
        custom = map_catalog_instrument(row).instrument
        assert custom.tick_size == Decimal("0.2") and custom.valid_from.year == 2020
        assert custom.calendar_id == "custom" and custom.multiplier == Decimal("1")
        await session.rollback()


def fixture_bar(opened):
    return GateIOPublicClient.parse_futures_candle(
        {"t": int(opened.timestamp()), "o": "101", "h": "110", "l": "99", "c": "109.125", "v": "5"}
    )


@pytest.mark.parametrize("change", [None, "open", "high", "low", "close", "volume"])
async def test_cold_gate_workspace_and_chart_overlap_without_archiving_open_tail(
    fresh_gate_catalog, monkeypatch, change
):
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)

    async def get(*args, **kwargs):
        return [fixture_bar(today - timedelta(days=1)), fixture_bar(today)]

    monkeypatch.setattr(GateIOPublicClient, "get_futures_candles", get)
    iid = "btc-usdt-perp"
    async with db_manager.session() as session:
        instr = map_catalog_instrument(await session.get(Instrument, iid)).instrument
        prepared = await prepare_candle_refresh(MarketRepository(session), iid, "1d", 500)
    assert not prepared.prior and len(prepared.candles) == 2
    await refresh_workspace_candles(db_manager, instr, interval="1d", limit=240)
    async with db_manager.session() as session:
        rows = await MarketRepository(session).list_candles(iid, "1d")
        assert len(rows) == 1 and rows[0].close == Decimal("109.125")
        first = rows[0].created_at, rows[0].closed_confirmed_at
    async with db_manager.writer_session() as session:
        repo = MarketRepository(session)
        if change:
            bar = prepared.candles[0]
            setattr(bar, change, getattr(bar, change) + Decimal("0.01"))
            with pytest.raises(CandleRefreshUnavailable, match="candles_changed_during_refresh"):
                await apply_candle_refresh(repo, prepared)
        else:
            await apply_candle_refresh(repo, prepared)
    async with db_manager.session() as session:
        rows = await MarketRepository(session).list_candles(iid, "1d")
        assert len(rows) == (1 if change else 2)
        assert (rows[0].created_at, rows[0].closed_confirmed_at) == first
        if not change:
            assert rows[-1].closed_confirmed_at is None


@pytest.mark.parametrize("prior_close", [None, "109.125", "107"])
async def test_gate_request_started_before_close_cannot_confirm_after_close(
    precompute_db, monkeypatch, prior_close
):
    end = datetime(2025, 1, 1, tzinfo=UTC)
    if prior_close is not None:
        bar = fixture_bar(end - timedelta(days=1))
        async with db_manager.writer_session() as session:
            session.add(
                MarketCandle(
                    instrument_id="btc-usdt-perp",
                    timeframe="1d",
                    ts_open=bar.ts_open,
                    open=bar.open,
                    high=bar.high,
                    low=bar.low,
                    close=Decimal(prior_close),
                    volume=bar.volume,
                    source=bar.source,
                    created_at=end - timedelta(minutes=1),
                )
            )

    async def get(*args, **kwargs):
        return [fixture_bar(end - timedelta(days=1))]

    monkeypatch.setattr(GateIOPublicClient, "get_futures_candles", get)
    async with db_manager.session() as session:
        prepared = await prepare_candle_refresh(
            MarketRepository(session), "btc-usdt-perp", "1d", 240
        )
    async with db_manager.writer_session() as session:
        repo = MarketRepository(session)
        with pytest.raises(CandleRefreshUnavailable, match="candles_changed_during_refresh"):
            await apply_candle_refresh(
                repo, replace(prepared, fetched_after=end - timedelta(seconds=1))
            )
        stored = await repo.list_candles("btc-usdt-perp", "1d")
        if prior_close is None:
            assert not stored
        else:
            assert stored[0].close == Decimal(prior_close)
            assert stored[0].closed_confirmed_at is None
        assert len(await apply_candle_refresh(repo, replace(prepared, fetched_after=end))) == 1
    async with db_manager.session() as session:
        stored = await MarketRepository(session).list_candles("btc-usdt-perp", "1d")
        assert stored[0].closed_confirmed_at is not None
        assert stored[0].close == Decimal("109.125")
