"""Calendar boundaries, gaps, maturity and immutable weekly dependencies."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from test_research_chart import snapshot
from test_research_historical_inputs import setup_prices
from test_research_publication import publisher as publisher
from test_research_temporal import counts

from app.schemas.research import ResearchCandle, ResearchHistory, ResearchSeries
from app.services.research_horizons import DAY, WEEK, weekly_context
from app.services.research_observations import ResearchObservationService

MONDAY = datetime(2012, 1, 2, tzinfo=timezone.utc)


def daily_history(days=700, *, start=MONDAY, omitted=()):
    bars = []
    for i in range(days):
        if i in omitted:
            continue
        value = Decimal(1000 + i)
        bars.append(
            ResearchCandle(
                ts_open=int((start + timedelta(days=i)).timestamp() * 1000),
                open=str(value),
                high=str(value + 1),
                low=str(value - 1),
                close=str(value),
                volume="1.123456789012345678",
                quote_volume="100.123456789012345678",
                closed=True,
            )
        )
    return ResearchHistory(
        series=ResearchSeries(asset="BTC", timeframe="1d"),
        candles=bars,
        received_at=start + timedelta(days=days),
        source_url="https://www.okx.com/api/v5/market/history-candles",
    )


@pytest.mark.parametrize("days,weeks", [(6, 0), (7, 1), (10, 1), (14, 2), (357, 51), (364, 52)])
def test_only_complete_monday_utc_weeks_are_counted(days, weeks):
    history = daily_history(days)
    snap = snapshot(history)
    result = weekly_context(snap, history, closed_by_ms=snap.analysis.event_time_ms)
    assert result.formula_version == "complete-utc-week-ema-v2"
    assert result.closed_weeks == weeks
    if weeks:
        assert result.event_time_ms == int(MONDAY.timestamp() * 1000) + weeks * WEEK
        assert result.close == Decimal(1000 + weeks * 7 - 1)
    assert result.ema_direction == ("up" if weeks >= 52 else "unknown")
    assert result.vegas_direction == "unknown"
    assert result.source_snapshot_id == snap.snapshot_id


def test_first_partial_week_is_dropped_without_shifting_week_open():
    history = daily_history(17, start=MONDAY + timedelta(days=2))
    snap = snapshot(history)
    result = weekly_context(snap, history, closed_by_ms=snap.analysis.event_time_ms)
    assert result.closed_weeks == 1
    assert result.event_time_ms == int((MONDAY + timedelta(days=14)).timestamp() * 1000)
    assert result.close == Decimal(1011)


@pytest.mark.parametrize("omitted", [(3,), (16,), tuple(range(14, 21))])
def test_missing_days_or_entire_week_never_compress_time_into_trend(omitted):
    history = daily_history(700, omitted=omitted)
    snap = snapshot(history)
    result = weekly_context(snap, history, closed_by_ms=snap.analysis.event_time_ms)
    assert result.status == "history_gapped"
    assert result.ema_direction == result.vegas_direction == "unknown"
    assert all(v is None for v in result.ema_values.values())
    assert not result.key_levels


def test_weekly_vegas_needs_676_complete_weeks_and_future_daily_bars_are_excluded():
    history = daily_history(7 * 676 + 2)
    snap = snapshot(history)
    full = weekly_context(snap, history, closed_by_ms=snap.analysis.event_time_ms)
    assert full.closed_weeks == 676 and full.vegas_direction == "up"
    prior = weekly_context(snap, history, closed_by_ms=full.event_time_ms - DAY)
    assert prior.closed_weeks == 675 and prior.vegas_direction == "unknown"
    assert prior.close < full.close
    assert full.ema_values["6"] > full.ema_values["24"] > full.ema_values["52"]


async def test_weekly_observation_is_optional_bound_and_read_only(publisher):
    _, day, four = await setup_prices(publisher)
    cutoff = four.published_at + timedelta(minutes=1)
    service = ResearchObservationService(publisher, clock=lambda: cutoff)
    kwargs = dict(
        asset="BTC",
        product="SPOT",
        snapshot_id=four.snapshot_id,
        as_of=cutoff,
        day_snapshot_id=day.snapshot_id,
    )
    before = await counts(publisher)
    current = await service.read(**kwargs, include_horizons=True)
    assert current.weekly_context.source_snapshot_id == day.snapshot_id
    assert current.weekly_context.closed_by_ms <= four.analysis.event_time_ms
    assert current == await service.read(**kwargs, include_horizons=True)
    assert (await service.read(**kwargs, include_context=True)).weekly_context is None
    assert await counts(publisher) == before
