"""OKX catalog acquisition, optimistic writes, and source calendar regression."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_precompute import precompute_db as precompute_db

from app.core.db import db_manager
from app.db.models.instrument import Instrument
from app.db.models.market import MarketCandle
from app.integrations.okx_research import OKXResearchClient, ResearchSourceError
from app.repositories.market_repository import MarketRepository, candle_is_verified_close
from app.services.analysis_bundle import AnalysisBundleService
from app.services.data_freshness import bar_close_freshness, expected_closed_bar_ts
from app.services.market_candle_refresh import (
    CandleRefreshUnavailable,
    apply_candle_refresh,
    prepare_candle_refresh,
)
from app.services.market_data_bundle import MarketDataBundleService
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


async def test_native_month_uses_complete_utc_calendar_bars(monkeypatch):
    instrument = Instrument(
        instrument_id="xaut-usdt",
        venue="OKX",
        symbol="XAUT-USDT",
        asset_class="SPOT",
        base_ccy="XAUT",
        quote_ccy="USDT",
        settle_ccy="USDT",
        metadata_json={"okx": {"product_type": "spot", "instId": "XAUT-USDT"}},
    )
    current = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    def bar(opened, confirmed):
        return [
            str(int(opened.timestamp() * 1000)),
            "99",
            "101",
            "98",
            "100",
            "10",
            "0",
            "1000",
            confirmed,
        ]

    async def get(self, path, params):
        assert params["bar"] == "1Mutc"
        return {"data": [bar(current, "1"), bar(datetime(2024, 2, 1, tzinfo=UTC), "1")]}

    monkeypatch.setattr(OKXResearchClient, "_get", get)
    rows = await fetch_okx_spot_candles(instrument, "30d", 1)
    assert len(rows) == 1 and rows[0].ts_open == datetime(2024, 2, 1, tzinfo=UTC)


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


@pytest.mark.parametrize("timeframe,bar", [("1h", "1H"), ("15m", "15m")])
async def test_okx_history_follows_short_pages_inside_inclusive_range(
    okx_catalog, monkeypatch, timeframe, bar
):
    start = int(datetime(2025, 9, 1, tzinfo=UTC).timestamp())
    step = 3600 if timeframe == "1h" else 900
    stamps = [(start + step * i) * 1000 for i in range(12)]
    cursors = []

    async def get(self, path, params):
        assert params["bar"] == bar
        cursor = int(params["after"])
        cursors.append(cursor)
        # An exchange may return fewer rows than the requested page size.
        page = [stamp for stamp in reversed(stamps) if stamp < cursor][:2]
        return {
            "data": [
                [
                    str(stamp),
                    "10",
                    "11",
                    "9",
                    "10",
                    "1",
                    "1",
                    "10",
                    "0" if stamp == stamps[7] else "1",
                ]
                for stamp in page
            ]
        }

    monkeypatch.setattr(OKXResearchClient, "_get", get)
    async with db_manager.session() as session:
        instrument = await MarketRepository(session).get_instrument("xaut-usdt")
        rows = await fetch_okx_spot_candles(
            instrument, timeframe, 20, from_ts=start + 2 * step, to_ts=start + 9 * step
        )
    assert cursors == [stamps[9] + 1, stamps[8], stamps[6], stamps[4]]
    assert [int(row.ts_open.timestamp() * 1000) for row in rows] == [
        stamp for stamp in stamps[2:10] if stamp != stamps[7]
    ]


async def test_legacy_forming_bar_does_not_displace_oldest_write_baseline(okx_catalog, monkeypatch):
    newest = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    times = [newest - timedelta(hours=i) for i in range(121)]
    async with db_manager.writer_session() as session:
        session.add_all(
            [
                MarketCandle(
                    instrument_id="xaut-usdt",
                    timeframe="1h",
                    ts_open=t,
                    open=10,
                    high=11,
                    low=9,
                    close=10,
                    volume=1,
                    source="okx:history-candles",
                )
                for t in times
            ]
        )

    async def get(self, path, params):
        return {
            "data": [
                [
                    str(int(t.timestamp()) * 1000),
                    "10",
                    "11",
                    "9",
                    "10",
                    "1",
                    "1",
                    "10",
                    "0" if t == newest else "1",
                ]
                for t in times
            ]
        }

    monkeypatch.setattr(OKXResearchClient, "_get", get)
    async with db_manager.session() as session:
        prepared = await prepare_candle_refresh(MarketRepository(session), "xaut-usdt", "1h", 120)
    async with db_manager.writer_session() as session:
        assert len(await apply_candle_refresh(MarketRepository(session), prepared)) == 120


@pytest.mark.parametrize("month", [1, 2, 4, 12])
def test_archive_verifies_okx_month_at_actual_utc_boundary(month):
    opened = datetime(2024, month, 1, tzinfo=UTC)
    closed = datetime(2025, 1, 1, tzinfo=UTC) if month == 12 else opened.replace(month=month + 1)
    params = dict(
        timeframe="30d", ts_open=opened, source="okx:history-candles", closed_confirmed_at=None
    )
    assert candle_is_verified_close(**params, now=closed, created_at=closed)
    assert not candle_is_verified_close(
        **params, now=closed, created_at=closed - timedelta(seconds=1)
    )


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


async def test_workspace_daily_fetch_and_read_pin_the_same_calendar(okx_catalog, monkeypatch):
    from app.api.v1.endpoints.trading_workspace import _load_candles
    from app.services.trading_workspace.input_refresh import refresh_workspace_candles

    async def get(self, path, params):
        rows = raw_rows("1d")
        if params["bar"] == "1Dutc":
            for row in rows:
                row[0] = str(int(row[0]) - 16 * 3_600_000)
        else:
            assert params["bar"] == "1D"
        return {"code": "0", "data": rows}

    monkeypatch.setattr(OKXResearchClient, "_get", get)
    async with db_manager.session() as session:
        repo = MarketRepository(session)
        instrument = await repo.get_instrument("xaut-usdt")
        native = await prepare_candle_refresh(repo, "xaut-usdt", "1d", 240)
    async with db_manager.writer_session() as session:
        await apply_candle_refresh(MarketRepository(session), native)
    from app.core.config import settings

    monkeypatch.setattr(settings, "research_external_reads_enabled", True)
    for _ in range(2):
        await refresh_workspace_candles(db_manager, instrument, interval="1d", limit=240)
    async with db_manager.session() as session:
        rows = await _load_candles(session, "xaut-usdt", "1d", 240)
        assert len(rows) == 240 and {row.ts_open.hour for row in rows} == {0}
        native_rows = await MarketRepository(session).list_candles_filtered(
            "xaut-usdt", "1d", 240, open_hour_utc=16
        )
        assert len(native_rows) == 240
        reference_rows = await MarketRepository(session).list_candles(
            "xaut-usdt", "1d", 240, verified_only=True
        )
        assert len(reference_rows) == 240 and {row.ts_open.hour for row in reference_rows} == {16}


@pytest.mark.parametrize("changed", [None, "open", "high", "low", "close", "volume"])
async def test_workspace_and_analysis_racing_for_the_first_confirmed_week(
    okx_catalog, monkeypatch, changed
):
    async def get(self, path, params):
        return {"code": "0", "data": raw_rows("1w", 5) if "after" not in params else []}

    monkeypatch.setattr(OKXResearchClient, "_get", get)
    async with db_manager.session() as session:
        repo = MarketRepository(session)
        workspace = await prepare_candle_refresh(repo, "xaut-usdt", "1w", 220)
        analysis = await prepare_candle_refresh(repo, "xaut-usdt", "1w", 500)
    assert not workspace.prior and not analysis.prior
    if changed:
        row = workspace.candles[-1]
        setattr(row, changed, getattr(row, changed) + Decimal("0.001"))
    async with db_manager.writer_session() as session:
        await apply_candle_refresh(MarketRepository(session), workspace)

    async def read():
        async with db_manager.session() as session:
            rows = await MarketRepository(session).list_candles("xaut-usdt", "1w", limit=10)
            return [
                (
                    r.ts_open,
                    r.open,
                    r.high,
                    r.low,
                    r.close,
                    r.volume,
                    r.created_at,
                    r.closed_confirmed_at,
                )
                for r in rows
            ]

    first = await read()
    assert len(first) == 5
    async with db_manager.writer_session() as session:
        if changed:
            with pytest.raises(CandleRefreshUnavailable, match="candles_changed_during_refresh"):
                await apply_candle_refresh(MarketRepository(session), analysis)
        else:
            assert len(await apply_candle_refresh(MarketRepository(session), analysis)) == 5
    assert await read() == first


async def _seed_close_days(*dates, source="okx:history-candles"):
    async with db_manager.writer_session() as session:
        for opened in dates:
            session.add(
                MarketCandle(
                    instrument_id="xaut-usdt",
                    timeframe="1d",
                    ts_open=opened,
                    created_at=opened + timedelta(days=1),
                    open=Decimal("3700"),
                    high=Decimal("3900"),
                    low=Decimal("3600"),
                    close=Decimal("3722.123456789123456789"),
                    volume=Decimal("12.123456789123456789"),
                    source=source,
                )
            )


async def _tick_close(worker, fired, pending, *, cold=False):
    async with db_manager.session() as session:
        await worker._enqueue_close_aligned_refresh(
            MarketRepository(session), fired=fired, pending=pending, cold_start=cold
        )


async def test_dual_days_fetch_both_calendars_and_restart_from_committed_rows(
    okx_catalog, monkeypatch
):
    from app.api.v1.endpoints.trading_workspace import _load_candles
    from app.workers.precompute_worker import PrecomputeWorker, last_closed_bar_open_ms

    calls = []
    now = int(datetime.now(UTC).timestamp() * 1000)
    targets = {
        bar: last_closed_bar_open_ms("1d", now_ms=now, anchor_ms=hour * 3600000)
        for bar, hour in (("1D", 16), ("1Dutc", 0))
    }

    def opened(bar):
        return datetime.fromtimestamp(targets[bar] // 1000, UTC)

    async def get(self, path, params):
        bar = params["bar"]
        if "after" in params:
            return {"code": "0", "data": []}
        calls.append(bar)
        row = raw_rows("1d", 1)[1]
        row[0] = str(targets[bar])
        row[4] = "3750" if bar == "1D" else "3740"
        return {"code": "0", "data": [row]}

    monkeypatch.setattr(OKXResearchClient, "_get", get)
    await _seed_close_days(*(opened(bar) - timedelta(days=2) for bar in targets))
    # A different feed at the exact same open must not satisfy the OKX read.
    await _seed_close_days(opened("1Dutc"), source="other")
    for _ in range(2):
        fired, pending = set(), set()
        await _tick_close(PrecomputeWorker(), fired, pending, cold=True)
        assert sorted(calls) == ["1D", "1Dutc"]
        assert fired == {("xaut-usdt", "1d", target) for target in targets.values()}
        assert not pending
    async with db_manager.session() as session:
        workspace = await _load_candles(session, "xaut-usdt", "1d", 10)
        chart = await MarketRepository(session).list_candles(
            "xaut-usdt", "1d", 10, verified_only=True
        )
        for rows, hour, close in ((workspace, 0, "3740"), (chart, 16, "3750")):
            assert len(rows) == 2 and {row.ts_open.hour for row in rows} == {hour}
            assert rows[-1].close == Decimal(close)

    from app.workers.trading_judgment_tracker import TradingJudgmentTrackerWorker

    bars = await TradingJudgmentTrackerWorker()._load_bars(
        "xaut-usdt", "1d", None, now=datetime.now(UTC)
    )
    assert len(bars) == 2
    assert all(bar.source == "okx:history-candles" for bar in bars)


@pytest.mark.parametrize("hour", [0, 16])
async def test_daily_older_calendar_is_due_and_retries_alone(okx_catalog, monkeypatch, hour):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.workers import precompute_worker as module

    close = datetime(2026, 11, 25, hour, tzinfo=UTC)
    now = close + timedelta(minutes=1)
    other = close.replace(hour=16 - hour)
    await _seed_close_days(close - timedelta(days=5), other - timedelta(days=3))
    monkeypatch.setattr(module, "time", SimpleNamespace(time=lambda: now.timestamp()))
    worker = module.PrecomputeWorker()
    fetch = AsyncMock(side_effect=[False, RuntimeError("source delayed"), True])
    monkeypatch.setattr(worker, "_refresh_one_close_aligned", fetch)
    fired, pending = set(), set()
    key = ("xaut-usdt", "1d", int((close - timedelta(days=1)).timestamp() * 1000))
    await _tick_close(worker, fired, pending)
    assert pending == {key} and not fired
    now += timedelta(hours=1)
    await _tick_close(worker, fired, pending)
    assert pending == {key} and not fired
    now += timedelta(days=1)
    await _tick_close(worker, fired, pending)
    assert not pending and fired == {(*key[:2], key[2] + 86400000)}
    assert [c.kwargs["target"] for c in fetch.await_args_list] == [
        key[2],
        key[2],
        key[2] + 86400000,
    ]


async def test_daily_does_not_launch_uncovered_or_invalid_calendars(okx_catalog, monkeypatch):
    from unittest.mock import AsyncMock

    from app.workers.precompute_worker import PrecomputeWorker

    start = datetime(2026, 11, 1, tzinfo=UTC)
    await _seed_close_days(start, source="other")
    await _seed_close_days(start.replace(hour=8), start.replace(minute=1))
    worker = PrecomputeWorker()
    fetch = AsyncMock(return_value=True)
    monkeypatch.setattr(worker, "_refresh_one_close_aligned", fetch)
    await _tick_close(worker, set(), set(), cold=True)
    fetch.assert_not_awaited()
    await _seed_close_days(start.replace(hour=16))
    await _tick_close(worker, set(), set(), cold=True)
    fetch.assert_awaited_once()
    assert fetch.await_args.kwargs["target"] % 86400000 == 16 * 3600000


@pytest.mark.parametrize("utc_daily", [False, True])
async def test_provider_cannot_publish_the_other_day(okx_catalog, monkeypatch, utc_daily):
    async def get(self, path, params):
        row = raw_rows("1d", 1)[1]
        if not utc_daily:
            row[0] = str(int(row[0]) - 16 * 3600_000)
        return {"code": "0", "data": [row]}

    monkeypatch.setattr(OKXResearchClient, "_get", get)
    async with db_manager.session() as session:
        instrument = await MarketRepository(session).get_instrument("xaut-usdt")
        with pytest.raises(ResearchSourceError, match="okx_unexpected_daily_phase"):
            await fetch_okx_spot_candles(instrument, "1d", 1, utc_daily=utc_daily)


async def test_local_indicator_inputs_follow_chart_fallback_without_mixing(okx_catalog):
    from app.services.indicators import IndicatorService

    start = datetime(2026, 9, 1, tzinfo=UTC)
    await _seed_close_days(*(start + timedelta(days=i) for i in range(40)))

    async def local():
        async with db_manager.writer_session() as session:
            service = IndicatorService(MarketRepository(session))
            results = await service.calculate_all(
                instrument_id="xaut-usdt",
                timeframe="1d",
                source_preference="local",
                **service.default_parameters(),
            )
            rsi = next(row for row in results if row.indicator_name == "RSI")
            return rsi.ts_value.hour, rsi.value_json["input_hash"]

    utc_only = await local()
    assert utc_only[0] == 0
    await _seed_close_days(*(start + timedelta(days=i, hours=16) for i in range(40)))
    native = await local()
    assert native[0] == 16 and native[1] != utc_only[1]
    await _seed_close_days(start + timedelta(days=40))
    assert await local() == native


async def test_chart_calendar_switch_requires_a_verified_native_close(okx_catalog):
    start = datetime(2026, 9, 1, tzinfo=UTC)
    native = start + timedelta(hours=16)
    await _seed_close_days(start, native, native + timedelta(days=1))
    async with db_manager.writer_session() as session:
        repo = MarketRepository(session)
        rows = await repo.list_candles_filtered("xaut-usdt", "1d", open_hour_utc=16)
        for row in rows:
            row.created_at = row.ts_open + timedelta(days=1) - timedelta(microseconds=1)
        await session.flush()

        async def chart():
            return await repo.list_candles("xaut-usdt", "1d", 1, verified_only=True)

        assert [row.ts_open.hour for row in await chart()] == [0]
        rows[0].closed_confirmed_at = native + timedelta(days=1)
        await session.flush()
        # The newer unverified row must not consume the only slot.
        assert [row.candle_id for row in await chart()] == [rows[0].candle_id]


@pytest.mark.parametrize("refresh", [True, False])
async def test_daily_market_cache_checks_the_whole_window_before_slicing(
    okx_catalog, monkeypatch, refresh
):
    from app.schemas.market import CandleRead
    from app.services import market_data_bundle

    start = datetime(2026, 9, 1, tzinfo=UTC)
    await _seed_close_days(start, start + timedelta(hours=16), start + timedelta(days=1, hours=16))
    async with db_manager.session() as session:
        repo = MarketRepository(session)
        rows = await repo.list_candles("xaut-usdt", "1d", 10)
        mixed = [CandleRead.model_validate(row).model_dump(mode="json") for row in rows]
        # A clean tail must not allow a mixed prefix to pass as a valid cache hit.
        mixed[-1]["close"] = "3800"
        tail = mixed[-1]["ts_open"]
        cache = SimpleNamespace(
            payload_json={"candles": mixed, "source_max_ts": tail, "verified_max_ts": tail}
        )
        monkeypatch.setattr(market_data_bundle, "dataset_cache_status", lambda _: "fresh")
        repo.get_computed_dataset_cache = AsyncMock(return_value=cache)
        market = MarketDataBundleService(repo)
        market.market_service.sync_candles_from_provider = AsyncMock(return_value=[])
        result = await market.get_bundle("xaut-usdt", "1d", 1, refresh=refresh, persist_cache=False)
        assert Decimal(result["candles"][-1]["close"]) == rows[-1].close
        assert bool(result.get("refresh_error")) is refresh
        assert mixed[-1]["close"] == "3800"


async def test_old_utc_publications_cannot_supply_native_curves_or_geometry(okx_catalog):
    from app.schemas.market import CandleRead

    start = datetime(2026, 9, 1, tzinfo=UTC)
    await _seed_close_days(start, start + timedelta(hours=16), start + timedelta(days=1, hours=16))
    async with db_manager.session() as session:
        repo = MarketRepository(session)
        utc_rows = await repo.list_candles_filtered("xaut-usdt", "1d", open_hour_utc=0)
        bars = [CandleRead.model_validate(row).model_dump(mode="json") for row in utc_rows]
        cache = SimpleNamespace(
            cache_state="stale",
            payload_json={"candles": bars, "snapshot": {"instrument_id": "xaut-usdt"}},
        )
        repo.get_page_snapshot_cache = AsyncMock(return_value=cache)
        analysis = await AnalysisBundleService(repo).get_bundle("xaut-usdt", "1d")
        structure = await StructureSnapshotService(repo).get_bundle("xaut-usdt", "1d")
        assert not analysis.core_indicator_series and analysis.data_origin == "stored_candles"
        assert structure.snapshot is None
        for page in (analysis, structure):
            assert [bar.ts_open.hour for bar in page.candles] == [16, 16]
        assert cache.payload_json["candles"] == bars


async def test_structure_day_error_never_interleaves_clocks_or_republishes_lkg(okx_catalog):
    start = datetime(2026, 9, 1, tzinfo=UTC)
    await _seed_close_days(start, start + timedelta(hours=16), start + timedelta(days=1))
    async with db_manager.session() as session:
        service = StructureSnapshotService(MarketRepository(session))
        service.market_data.get_bundle = AsyncMock(side_effect=TimeoutError)
        bars = await service._load_candles("xaut-usdt", "1d", 10, force_refresh=True)
        assert [bar.ts_open.hour for bar in bars] == [16]
        service.market_data.get_bundle = AsyncMock(
            return_value={"candles": bars, "refresh_error": "provider_refresh_unavailable"}
        )
        assert not await service._load_candles("xaut-usdt", "1d", 10, force_refresh=True)
