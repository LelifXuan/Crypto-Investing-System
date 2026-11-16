from datetime import UTC, datetime, timedelta

from app.services.market_reference_price import select_reference_price
from app.services.strategy_signal.snapshot_builder import _build_structure_score

NOW = datetime(2026, 9, 28, 10, 0, tzinfo=UTC)


def test_signed_structure_score_is_not_a_percentage() -> None:
    assert _build_structure_score({"overall_score": 0.19}) == (59.5, 40.5)
    assert _build_structure_score({"overall_score": -0.6}) == (20.0, 80.0)
    assert _build_structure_score({"overall_score": 0}) == (50.0, 50.0)
    assert _build_structure_score({"bias_score": 0}) == (0.0, 100.0)
    assert _build_structure_score({"overall_score": 64}) == (64, 36)


def test_old_mark_cannot_override_new_daily_candle() -> None:
    picked = select_reference_price(
        {"mark_price": "85843.2", "ts_event": (NOW - timedelta(days=5)).isoformat()},
        [{"close": "83389.8", "ts_open": NOW.replace(hour=0).isoformat()}],
        "1d",
        now=NOW,
    )
    assert picked["price"] == "83389.8"
    assert picked["price_as_of"] == NOW.replace(hour=0).isoformat()


def test_recent_mark_wins_and_all_stale_prices_are_rejected() -> None:
    mark = {"mark_price": "82621.99", "ts_event": (NOW - timedelta(minutes=5)).isoformat()}
    candle = {"close": "83389.8", "ts_open": NOW.replace(hour=0).isoformat()}
    assert select_reference_price(mark, [candle], "1d", now=NOW)["price"] == "82621.99"
    old = select_reference_price(mark, [candle], "1d", now=NOW + timedelta(days=5))
    assert old["price"] is None


def test_explicit_closed_price_is_dated_at_actual_close_and_has_no_lookahead():
    now = datetime(2026, 10, 21, 12, 30, tzinfo=UTC)
    candle = {"close": "100.1234567890123456789", "ts_open": "2026-10-21T08:00:00Z"}
    assert select_reference_price(None, [candle], "4h", now=now)["price"] is None
    picked = select_reference_price(None, [candle], "4h", now=now, closed_candles=True)
    assert picked["price"] == candle["close"]
    assert picked["price_as_of"] == "2026-10-21T12:00:00+00:00"
    forming = {**candle, "ts_open": "2026-10-21T12:00:00Z"}
    assert (
        select_reference_price(None, [forming], "4h", now=now, closed_candles=True)["price"] is None
    )
    assert (
        select_reference_price(
            None, [candle], "4h", now=now + timedelta(days=1), closed_candles=True
        )["price"]
        is None
    )


def test_closed_month_price_uses_calendar_end_in_leap_year():
    candle = {"close": "10", "ts_open": "2028-02-01T00:00:00Z"}
    now = datetime(2028, 3, 1, 0, 30, tzinfo=UTC)
    picked = select_reference_price(None, [candle], "30d", now=now, closed_candles=True)
    assert picked["price_as_of"] == "2028-03-01T00:00:00+00:00"
    assert (
        select_reference_price(
            None, [candle], "30d", now=now - timedelta(hours=1), closed_candles=True
        )["price"]
        is None
    )
