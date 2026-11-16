"""A reclaimed wick is not structural failure; complete body close is decisive."""

from datetime import timedelta
from decimal import Decimal

import pytest
from test_research_observations import DURATION, episode

from app.schemas.research import ResearchHistory
from app.schemas.research_price import ResearchPriceAnalysis
from app.services.research_price import analyze_history
from app.services.research_structure_observations import structural_retests
from app.services.structure.classic import _channel_containment_check, detect_channels


def history_of(bars, *, received_at):
    return ResearchHistory(
        series=dict(asset="BTC", product="SPOT", timeframe="4h"),
        received_at=received_at,
        source_url="https://www.okx.com/api/v5/market/history-candles",
        candles=bars,
    )


@pytest.mark.parametrize("side", ["long", "short"])
@pytest.mark.parametrize("close,invalidated", [(111, False), (110, False), (109, True)])
def test_wick_piercing_and_boundary_touch_do_not_replace_close_confirmation(
    side, close, invalidated
):
    original, bars = episode(((close, 115, 96),))
    if side == "short":
        bars = tuple(
            bar.model_copy(
                update={
                    "open": Decimal(200) - bar.open,
                    "close": Decimal(200) - bar.close,
                    "high": Decimal(200) - bar.low,
                    "low": Decimal(200) - bar.high,
                }
            )
            for bar in bars
        )
    at = original.available_at
    history = history_of(bars, received_at=at)
    analysis = ResearchPriceAnalysis.model_validate(analyze_history(history, now=at))
    result = next(value for value in structural_retests(analysis, bars) if value.side == side)
    assert (result.status == "invalidated") is invalidated
    assert (result.invalidated_close_ms is not None) is invalidated
    if not invalidated:
        assert result.status == "retest_latest" and result.retest_close_ms == analysis.event_time_ms


def test_unfinished_close_beyond_structure_cannot_invalidate_closed_bar_episode():
    analysis, bars = episode(((111, 115, 96),))
    unfinished = bars[-1].model_copy(
        update={
            "ts_open": bars[-1].ts_open + DURATION,
            "open": Decimal(111),
            "high": Decimal(112),
            "low": Decimal(90),
            "close": Decimal(99),
            "closed": False,
        }
    )
    source = history_of((*bars, unfinished), received_at=analysis.available_at + timedelta(hours=2))
    current = ResearchPriceAnalysis.model_validate(analyze_history(source, now=source.received_at))
    closed = tuple(
        bar
        for bar in source.candles
        if current.first_open_ms <= bar.ts_open <= current.last_open_ms
    )
    assert structural_retests(current, closed)[0].status == "retest_latest"
    final = source.model_copy(
        update={
            "received_at": source.received_at + timedelta(hours=2),
            "candles": (*bars, unfinished.model_copy(update={"closed": True})),
        }
    )
    ended = ResearchPriceAnalysis.model_validate(analyze_history(final, now=final.received_at))
    assert structural_retests(ended, final.candles)[0].status == "invalidated"


@pytest.mark.parametrize("side", ["above", "below"])
def test_fixed_channel_uses_close_instead_of_reclaimed_wick(side):
    from test_classic_geometry_contract import shape

    candles, _, highs, lows = shape("channel")
    candidate = detect_channels(candles, highs, lows)[0]
    before = _channel_containment_check(candles, candidate)
    candles[-1].high += Decimal(100)
    candles[-1].low -= Decimal(100)
    assert _channel_containment_check(candles, candidate) == before
    candles[-1].close += Decimal(100) if side == "above" else Decimal(-100)
    assert _channel_containment_check(candles, candidate)["latest_position"] == side
