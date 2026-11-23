"""OKX catalog acquisition, optimistic writes, and source calendar regression."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from test_precompute import precompute_db as precompute_db

from app.core.db import db_manager
from app.db.models.instrument import Instrument
from app.integrations.okx_research import OKXResearchClient, ResearchSourceError
from app.repositories.market_repository import MarketRepository
from app.services.analysis_bundle import AnalysisBundleService
from app.services.data_freshness import bar_close_freshness, expected_closed_bar_ts
from app.services.market_candle_refresh import (
    CandleRefreshUnavailable,
    apply_candle_refresh,
    prepare_candle_refresh,
)
from app.services.okx_market_candles import fetch_okx_spot_candles
from app.services.structure import StructureSnapshotService
from app.services.trading_workspace.history_assembly import (
    HistoryAssemblyError,
    closed_rows_for_workspace,
)


@pytest.fixture
async def okx_catalog(precompute_db):
    async with db_manager.writer_session() as session:
        session.add(
            Instrument(
                instrument_id="xaut-usdt",
                venue="OKX",
                symbol="XAUT-USDT",
                asset_class="SPOT",
                base_ccy="XAUT",
                quote_ccy="USDT",
                settle_ccy="USDT",
                tick_size=Decimal("0.1"),
                lot_size=Decimal("0.001"),
                metadata_json={"okx": {"product_type": "spot", "instId": "XAUT-USDT"}},
            )
        )


def raw_rows(timeframe, count=240):
    duration = timedelta(days=7 if timeframe == "1w" else 1)
    end = expected_closed_bar_ts(timeframe, now=datetime.now(UTC) + timedelta(hours=8)) - timedelta(
        hours=8
    )
    return [
        [
            str(int((end - duration * i).timestamp() * 1000)),
            "3700",
            "3900",
            "3600",
            "3722.123456789123456789",
            "12.123456789123456789",
            "0",
            "42000",
            "1" if i else "0",
        ]
        for i in range(count + 1)
    ]


@pytest.mark.parametrize("timeframe,bar", [("1w", "1W"), ("1d", "1D")])
async def test_native_source_reaches_both_published_readers(
    okx_catalog, monkeypatch, timeframe, bar
):
    requests = []

    async def get(self, path, params):
        requests.append(params)
        assert params["instId"] == "XAUT-USDT" and params["bar"] == bar
        return {"code": "0", "data": raw_rows(timeframe) if "after" not in params else []}

    monkeypatch.setattr(OKXResearchClient, "_get", get)
    async with db_manager.session() as session:
        repo = MarketRepository(session)
        prepared = await prepare_candle_refresh(repo, "xaut-usdt", timeframe, 220)
        assert not await repo.list_candles("xaut-usdt", timeframe)
        assert len(prepared.candles) == 240
        assert {row.source for row in prepared.candles} == {"okx:history-candles"}
        assert prepared.candles[-1].close == Decimal("3722.123456789123456789")
        assert prepared.candles[-1].ts_open.hour == 16
    async with db_manager.writer_session() as session:
        bundle = await StructureSnapshotService(MarketRepository(session)).persist_bundle_cache(
            "xaut-usdt",
            timeframe,
            candles_limit=220,
            prepared_inputs=prepared,
        )
        assert bundle.snapshot is not None and bundle.freshness_state == "fresh"
    # Reacquire against the committed identities before another publication.
    async with db_manager.session() as session:
        prepared = await AnalysisBundleService(MarketRepository(session)).prepare_inputs(
            "xaut-usdt", timeframe
        )
    async with db_manager.writer_session() as session:
        await AnalysisBundleService(MarketRepository(session)).refresh_bundle(
            "xaut-usdt",
            timeframe,
            sync_inputs=True,
            prepared_inputs=prepared,
        )
    async with db_manager.session() as session:
        repo = MarketRepository(session)
        analysis = await AnalysisBundleService(repo).get_bundle("xaut-usdt", timeframe)
        assert analysis.freshness_state == "fresh"
        assert analysis.candles[-1].close == Decimal("3722.123456789123456789")
        assert analysis.core_indicator_series
        structure = await StructureSnapshotService(repo).get_bundle(
            "xaut-usdt", timeframe, candles_limit=220
        )
        assert structure.snapshot.instrument_id == "xaut-usdt"
        assert structure.freshness_state == "fresh"
    assert len(requests) >= 2


async def test_mapping_change_between_fetch_and_commit_is_rejected(okx_catalog, monkeypatch):
    async def get(self, path, params):
        return {"code": "0", "data": raw_rows("1w")}

    monkeypatch.setattr(OKXResearchClient, "_get", get)
    async with db_manager.session() as session:
        prepared = await prepare_candle_refresh(MarketRepository(session), "xaut-usdt", "1w", 220)
    async with db_manager.writer_session() as session:
        instrument = await MarketRepository(session).get_instrument("xaut-usdt")
        instrument.metadata_json = {"okx": {"product_type": "spot", "instId": "XQQQ-USDT"}}
    async with db_manager.writer_session() as session:
        with pytest.raises(CandleRefreshUnavailable, match="instrument_mapping_changed"):
            await apply_candle_refresh(MarketRepository(session), prepared)
        assert not await MarketRepository(session).list_candles("xaut-usdt", "1w")


async def test_bad_page_and_source_failure_do_not_write(okx_catalog, monkeypatch):
    async def get(self, path, params):
        return {"code": "0", "data": [["broken"]]}

    monkeypatch.setattr(OKXResearchClient, "_get", get)
    async with db_manager.session() as session:
        with pytest.raises(CandleRefreshUnavailable, match="provider_refresh_unavailable"):
            await prepare_candle_refresh(MarketRepository(session), "xaut-usdt", "1w", 220)
        assert not await MarketRepository(session).list_candles("xaut-usdt", "1w")


async def test_pagination_cannot_loop_or_mix_conflicting_closed_facts(okx_catalog, monkeypatch):
    rows = raw_rows("1w", 2)

    async def get(self, path, params):
        return {"code": "0", "data": rows}

    monkeypatch.setattr(OKXResearchClient, "_get", get)
    async with db_manager.session() as session:
        instrument = await MarketRepository(session).get_instrument("xaut-usdt")
        with pytest.raises(ResearchSourceError, match="pagination_no_progress"):
            await fetch_okx_spot_candles(instrument, "1w", 10)
        rows.append([*rows[-1]])
        rows[-1][4] = "3800"
        with pytest.raises(ResearchSourceError, match="conflicting_closed_candle"):
            await fetch_okx_spot_candles(instrument, "1w", 10)


@pytest.mark.parametrize(
    "timeframe,close,now",
    [
        ("1w", "2026-11-15T16:00:00Z", "2026-11-19T05:00:00Z"),
        ("1d", "2026-11-18T16:00:00Z", "2026-11-19T05:00:00Z"),
    ],
)
def test_native_okx_calendar_does_not_relabel_current_bars_stale(timeframe, close, now):
    current = datetime.fromisoformat(now)
    state = bar_close_freshness(timeframe, close, now=current, source="okx:history-candles")
    assert state.freshness_state == "fresh"
    assert state.expected_closed_bar_ts == datetime.fromisoformat(close)
    assert state.next_refresh_after.hour == 16 and state.next_refresh_after.minute == 1
    assert bar_close_freshness(timeframe, close, now=current).freshness_state == "due"


def test_native_market_day_preserves_clock_without_entering_utc_research_series():
    from types import SimpleNamespace

    from app.api.v1.endpoints.trading_workspace import _structure_input

    row = {
        "ts_open": datetime(2026, 11, 17, 16, tzinfo=UTC),
        "open": Decimal("3700"),
        "high": Decimal("3900"),
        "low": Decimal("3600"),
        "close": Decimal("3722"),
        "volume": Decimal("12"),
        "source": "okx:history-candles",
    }
    now = datetime(2026, 11, 19, 5, tzinfo=UTC)
    bars = closed_rows_for_workspace([row], bar_interval="1d", now=now)
    assert bars[0]["ts_open"] == row["ts_open"]
    assert bars[0]["closed_at"] == datetime(2026, 11, 18, 16, tzinfo=UTC)
    with pytest.raises(HistoryAssemblyError) as failure:
        _structure_input(
            instrument=SimpleNamespace(
                instrument_id="xaut-usdt",
                asset="XAUT",
                product="spot",
                quote_currency="USDT",
                venue="OKX",
            ),
            profile=None,
            interval="1d",
            rows=[row],
            now=now,
        )
    assert failure.value.code == "series_bar_calendar_not_supported"
    with pytest.raises(HistoryAssemblyError, match="registered open phase"):
        closed_rows_for_workspace([{**row, "source": "other"}], bar_interval="1d", now=now)


def test_utc_okx_day_keeps_utc_freshness_boundary():
    state = bar_close_freshness(
        "1d",
        "2026-11-19T00:00:00Z",
        source="okx:history-candles",
        now=datetime(2026, 11, 19, 17, tzinfo=UTC),
    )
    assert state.freshness_state == "fresh"
    assert state.expected_closed_bar_ts == datetime(2026, 11, 19, tzinfo=UTC)
