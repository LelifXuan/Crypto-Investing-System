from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest
from pydantic import ValidationError

from app.integrations.okx_research import OKXResearchClient, ResearchSourceError
from app.schemas.research import ResearchCandle, ResearchHistory, ResearchSeries
from app.services.research_price import analyze_history

UTC = timezone.utc
START = int(datetime(2020, 1, 1, tzinfo=UTC).timestamp() * 1000)
NOW = datetime(2026, 10, 19, tzinfo=UTC)


def candle(index, *, closed=True, price=None):
    value = Decimal(price if price is not None else str(100 + index))
    return ResearchCandle(
        ts_open=START + index * 14400000,
        open=value,
        high=value + 2,
        low=value - 2,
        close=value,
        volume="2",
        quote_volume="200",
        closed=closed,
    )


def history(rows):
    return ResearchHistory(
        series=ResearchSeries(asset="BTC", timeframe="4h"),
        candles=tuple(rows),
        received_at=NOW,
        source_url="https://www.okx.com/api/v5/market/history-candles",
    )


def test_market_identity_and_utc_days_do_not_merge():
    spot = ResearchSeries(asset="BTC", timeframe="1d")
    swap = spot.model_copy(update={"product": "SWAP"})
    assert spot.key != swap.key
    assert spot.instrument == "BTC-USDT" and swap.instrument == "BTC-USDT-SWAP"
    assert spot.okx_bar == "1Dutc"
    with pytest.raises(ValidationError):
        ResearchSeries(asset="BTC", timeframe="1d", bar_timezone="UTC+8")
    with pytest.raises(ValidationError):
        history([candle(1), candle(1)])
    with pytest.raises(ValidationError):
        history([candle(1).model_copy(update={"ts_open": START + 1})])


@pytest.mark.parametrize("bad", [1.2, True, "NaN", "Infinity", "-1", "0"])
def test_market_prices_require_positive_finite_exact_decimals(bad):
    data = candle(0).model_dump()
    data["close"] = bad
    with pytest.raises(ValidationError):
        ResearchCandle(**data)


def test_closed_only_and_vegas_immaturity_is_not_a_complete_trend():
    result = analyze_history(
        history([candle(i) for i in range(200)] + [candle(200, closed=False)]), now=NOW
    )
    assert result["closed_bars"] == 200
    assert result["close"] == "299"
    assert result["ema"]["676"]["value"] is None
    assert result["ema"]["676"]["status"] == "immature"
    assert result["ema"]["144"]["status"] == "warming"
    assert result["trend"] == "bullish_alignment"
    assert result["interpretation"]["entry_permission"] == "requires_explicit_plan"


def test_display_window_cannot_change_latest_ema_or_calculation_identity():
    source = history([candle(i) for i in range(5000)])
    a = analyze_history(source, now=NOW)
    # Drawing only 120 or 900 bars consumes the same published result. Input
    # identity also ignores retrieval timestamp and an unfinished live bar.
    later = source.model_copy(
        update={
            "received_at": NOW + timedelta(seconds=1),
            "candles": (*source.candles, candle(5000, closed=False)),
        }
    )
    b = analyze_history(later, now=NOW + timedelta(seconds=2))
    assert a["ema"] == b["ema"]
    assert a["input_hash"] == b["input_hash"]
    assert a["ema"]["676"]["status"] == "ready"
    assert Decimal(a["ema"]["676"]["seed_weight"]) < Decimal("0.000001")


def test_backfill_cannot_be_replayed_before_it_was_known():
    with pytest.raises(ValueError, match="not_available"):
        analyze_history(history([candle(0)]), now=NOW - timedelta(seconds=1))


def test_gap_resets_calculation_and_zero_volume_is_missing_ratio():
    result = analyze_history(
        history([candle(i) for i in range(200)] + [candle(i) for i in range(202, 225)]), now=NOW
    )
    assert result["closed_bars"] == 23
    assert result["gaps"] == [{"after_ms": candle(199).ts_open, "before_ms": candle(202).ts_open}]
    assert result["trend"] == "unavailable"
    zeroes = [candle(i).model_copy(update={"quote_volume": Decimal(0)}) for i in range(22)]
    assert analyze_history(history(zeroes), now=NOW)["quote_volume_ratio_20"] is None


def test_pivot_is_known_only_after_two_right_bars_close():
    rows = [candle(i, price=p) for i, p in enumerate((100, 101, 110, 103, 102, 104))]
    before = analyze_history(history(rows[:4]), now=NOW)
    after = analyze_history(history(rows[:5]), now=NOW)
    assert before["key_levels"] == []
    level = next(item for item in after["key_levels"] if item["role"] == "resistance")
    assert level["anchor_open_ms"] == rows[2].ts_open
    assert level["confirmed_at_ms"] == rows[4].ts_open + 14400000
    assert level["price"] == "112"


def raw(index, *, confirm="1"):
    return [str(START + index * 86400000), "100", "102", "98", "101", "2", "202", "202", confirm]


async def test_okx_utc_pagination_deduplicates_boundary_and_keeps_decimal():
    calls = []

    def handler(request):
        calls.append(dict(request.url.params))
        data = [raw(3), raw(2)] if len(calls) == 1 else [raw(2), raw(1), raw(0)]
        return httpx.Response(200, json={"code": "0", "data": data})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await OKXResearchClient(client).history(
            ResearchSeries(asset="BTC", timeframe="1d"), max_bars=4
        )
    assert len(result.candles) == 4
    assert calls[0]["bar"] == "1Dutc"
    assert calls[1]["after"] == str(START + 2 * 86400000)
    assert result.candles[0].close == Decimal("101")


async def test_okx_stuck_cursor_and_business_error_are_not_empty_success():
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json={"code": "0", "data": [raw(0)]})
        )
    ) as client:
        with pytest.raises(ResearchSourceError, match="no_progress"):
            await OKXResearchClient(client).history(
                ResearchSeries(asset="BTC", timeframe="1d"), max_bars=2
            )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json={"code": "51001", "data": []})
        )
    ) as client:
        with pytest.raises(ResearchSourceError, match="51001"):
            await OKXResearchClient(client).history(ResearchSeries(asset="OKB", timeframe="1d"))
