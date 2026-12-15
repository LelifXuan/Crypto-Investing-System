"""Compare real session boundaries without mixing venues or looking ahead."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints import analysis
from app.schemas.equity_flow import EquityPriceDay, SourceState
from app.schemas.market import CandleRead
from app.services import equity_sessions as gaps

HOUR = timedelta(hours=1)
IID = "xmu-usdt"
FRIDAY = datetime(2026, 11, 27, 18, tzinfo=UTC)


def hours(start, count):
    return [
        CandleRead(
            candle_id=n + 1,
            instrument_id=IID,
            timeframe="1h",
            ts_open=start + (n - 1) * HOUR,
            open=100 + n,
            high=100 + n,
            low=100 + n,
            close=100 + n,
            volume=1,
            source="okx:history-candles",
        )
        for n in range(count + 1)
    ]


def stocks():
    return [
        EquityPriceDay(day=day, open=49, close=50, low=49, high=50, volume=5)
        for day in ("2026-11-27", "2026-11-30")
    ]


@pytest.mark.parametrize(
    ("anchor", "midnight", "length", "count"),
    [
        (datetime(2026, 3, 6, 21, tzinfo=UTC), 8, 47, 64),
        (datetime(2026, 10, 30, 20, tzinfo=UTC), 8, 49, 66),
        (FRIDAY, 11, 48, 68),
    ],
)
def test_weekend_clock_and_last_complete_hour(anchor, midnight, length, count):
    row = gaps.session_gaps(IID, hours(anchor, count + 1), [], anchor + (count + 1) * HOUR)[0]
    assert row.weekend and row.early_close == (anchor == FRIDAY)
    assert row.next_open_at - row.through == timedelta(minutes=30)
    assert row.weekend_start_at == anchor + midnight * HOUR
    assert row.weekend_end_at == row.weekend_start_at + length * HOUR
    incomplete = gaps.session_gaps(
        IID, hours(anchor, midnight + 1), [], anchor + (midnight + 1) * HOUR
    )[0]
    assert incomplete.weekend_end_at == row.weekend_end_at and incomplete.weekend_pct is None
    assert row.token_pct == count == row.traded_hours == len(row.hourly_pct)
    with localcontext() as ctx:
        ctx.prec = 48
        assert row.weekend_pct == Decimal(length) * 100 / (100 + midnight)


def test_long_weekend_keeps_calendar_boundaries_without_a_traded_anchor():
    # Thursday half-day before Christmas. The Monday open falls 92.5 hours later.
    start = datetime(2026, 12, 24, 18, tzinfo=UTC)
    candles = hours(start, 92)
    candles[0].volume = Decimal(0)
    row = gaps.session_gaps(IID, candles, [], start + 92 * HOUR)[0]
    assert row.early_close and row.weekend and row.token_pct is None
    assert row.weekend_start_at == start + 35 * HOUR
    assert row.weekend_end_at == start + 83 * HOUR
    assert row.traded_hours == 92 and row.hourly_pct == [None] * 92
    with localcontext() as ctx:
        ctx.prec = 48
        assert row.weekend_pct == Decimal(48) * 100 / 135


def test_original_open_needs_finished_daily_bar_and_no_unclosed_token_hour():
    candles = hours(FRIDAY, 76)
    cutoff = FRIDAY + 75 * HOUR
    before = gaps.session_gaps(IID, candles, stocks(), cutoff - timedelta(seconds=1))
    assert len(before) == 1 and before[0].stock_close == 50 and before[0].stock_open is None
    friday, monday = gaps.session_gaps(IID, candles, stocks(), cutoff)
    assert friday.stock_gap_pct == -2 and friday.token_pct == 68
    assert monday.traded_hours == 0 and monday.token_pct is None
    assert monday.through == cutoff and monday.stock_open is None


def test_missing_hours_are_not_trades_or_bridges():
    candles = hours(FRIDAY, 68)
    end = FRIDAY + 68 * HOUR
    for n in (11, 68):
        candles[n].volume = Decimal(0)
    row = gaps.session_gaps(IID, candles, [], end)[0]
    assert row.traded_hours == 66 and row.weekend_pct is row.token_pct is None
    assert row.hourly_pct[10] is row.hourly_pct[-1] is None
    assert not gaps.session_gaps(IID, candles, [], end + HOUR)
    assert not gaps.session_gaps("xamd-usdt", candles, [], end)
    assert not gaps.session_gaps(IID, candles[:6] + candles[7:], [], end)
    candles[-1].source = "swap"
    assert not gaps.session_gaps(IID, candles, [], end)


def test_holiday_and_outside_registered_calendar():
    wednesday = FRIDAY - 45 * HOUR
    row = gaps.session_gaps(IID, hours(wednesday, 40), [], wednesday + 40 * HOUR)[0]
    assert row.next_day == FRIDAY.date() and not row.weekend
    assert row.weekend_start_at is row.weekend_end_at is row.weekend_pct is None
    unknown = datetime(2034, 12, 1, tzinfo=UTC)
    assert not gaps.session_gaps(IID, hours(unknown, 100), [], unknown + 100 * HOUR)


def bundle(state="fresh"):
    return SimpleNamespace(
        instrument_id=IID,
        timeframe="1h",
        view_window="default",
        cache_state=state,
        freshness_state="fresh",
        refresh_task_key=f"analysis:{IID}:1h:720",
        candles=hours(FRIDAY, 75),
    )


async def test_valid_token_can_stand_alone_without_price_receipt(monkeypatch):
    now = FRIDAY + 75 * HOUR
    monkeypatch.setattr(
        gaps, "datetime", type("Clock", (datetime,), {"now": staticmethod(lambda zone: now)})
    )
    prices = stocks()
    receipt = SourceState(
        source="prices", status="ready", fetched_at=now, count=2, through=prices[-1].day
    )
    read = AsyncMock(return_value=(receipt, prices))
    monkeypatch.setattr(gaps, "read_series", read)
    output = await gaps.read_session_gaps(IID, bundle())
    assert output.rows[0].stock_gap_pct == -2 and output.token_through == now
    read.assert_awaited_once_with("prices", "MU")
    for update in (
        {"source": "other"},
        {"status": "stale"},
        {"count": 1},
        {"fetched_at": now + HOUR},
        {"through": None},
    ):
        read.return_value = (receipt.model_copy(update=update), prices)
        output = await gaps.read_session_gaps(IID, bundle())
        assert output.status == "ready" and output.prices_through is None
        assert output.rows[0].stock_gap_pct is None and output.rows[0].token_pct == 68


def test_viewer_api_with_tracked_warmup_and_no_other_market_or_replay(monkeypatch):
    app = FastAPI()
    app.include_router(analysis.router)
    user = CurrentUser("test", "tenant", "test", ["viewer"], True)
    app.dependency_overrides[get_current_user] = lambda: user
    db = AsyncMock()
    app.dependency_overrides[analysis.get_db_session] = lambda: db
    read = AsyncMock(return_value=bundle("missing"))
    monkeypatch.setattr(analysis, "_read_analysis", read)
    prices = AsyncMock()
    monkeypatch.setattr(gaps, "read_series", prices)
    url = "/analysis/equity-flows/sessions"
    with TestClient(app) as client:
        for invalid in (
            {"instrument_id": "xqqq-usdt"},
            {"instrument_id": "btc-usdt-perp"},
            {"as_of": FRIDAY.isoformat()},
        ):
            assert client.get(url, params={"instrument_id": IID} | invalid).status_code == 422
        read.assert_not_called()
        result = client.get(url, params={"instrument_id": IID}).json()
        assert (
            result["status"] == "warming"
            and result["refresh_task_key"] == read.return_value.refresh_task_key
        )
        read.assert_awaited_once_with(IID, "1h", "default", db)
        db.rollback.assert_awaited_once()
        read.return_value.instrument_id = "xamd-usdt"
        assert client.get(url, params={"instrument_id": IID}).json()["status"] == "unavailable"
        prices.assert_not_called()


@pytest.mark.parametrize("during_read", [True, False])
async def test_stock_close_grace_cannot_hide_missing_hour(monkeypatch, during_read):
    boundary = FRIDAY + 76 * HOUR
    now = boundary - timedelta(seconds=1) if during_read else boundary
    monkeypatch.setattr(
        gaps, "datetime", type("Clock", (datetime,), {"now": staticmethod(lambda zone: now)})
    )

    async def price(*args):
        nonlocal now
        now = boundary
        return SourceState(source="prices", status="unavailable"), []

    read_prices = AsyncMock(side_effect=price)
    monkeypatch.setattr(gaps, "read_series", read_prices)
    fresh = bundle()
    fresh.refresh_task_key = None
    monkeypatch.setattr(analysis, "_read_analysis", AsyncMock(return_value=fresh))
    key = f"analysis:{IID}:1h:1000:v5"
    enqueue = AsyncMock(return_value=SimpleNamespace(accepted=1, deduped=0, queued_keys=[key]))
    monkeypatch.setattr(analysis.precompute_service, "enqueue_hint", enqueue)
    result = await analysis.get_equity_sessions(IID, None, AsyncMock(), None)
    assert result.status == "warming" and result.refresh_task_key == key and not result.rows
    assert enqueue.await_count == 1 and read_prices.await_count == int(during_read)
