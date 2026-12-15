from decimal import Decimal

import pytest
from test_research_chart import snapshot
from test_research_price import candle, history

from app.services.research_chart import build_research_chart
from app.services.research_technical import fibonacci, trend_systems


def swing_bars(reverse=False):
    prices = [110, 108, 100, 108, 115, 120, 130, 122, 117, 115, 117, 119, 125]
    if reverse:
        prices = [240 - p for p in prices]
    return [candle(i, price=str(p)) for i, p in enumerate(prices)]


@pytest.mark.parametrize("reverse", [False, True])
def test_confirmed_abc_retracement_extension_exact_and_display_window_independent(reverse):
    rows = swing_bars(reverse)
    # Padding allows both drawing windows while leaving the confirmed pivots unchanged.
    rows = [candle(i, price="111") for i in range(30)] + [
        bar.model_copy(update={"ts_open": candle(i + 30).ts_open}) for i, bar in enumerate(rows)
    ]
    source = history(rows)
    published = snapshot(source)
    full = build_research_chart(published, source, 1000).technical.fibonacci
    short = build_research_chart(published, source, 20).technical.fibonacci
    assert full == short and len(full.anchors) == 3
    a, b, c = full.anchors
    assert c.confirmed_at_ms == rows[-2].ts_open + source.series.duration_ms
    for level in full.levels:
        expected = (
            b.price - (b.price - a.price) * level.ratio
            if (level.kind == "retracement")
            else c.price + (b.price - a.price) * level.ratio
        )
        assert level.price == expected
    assert full.extension_status == "ready" and full.status == "ready"
    assert full.direction == ("down" if reverse else "up")
    assert rows[-1].ts_open not in [v.anchor_open_ms for v in full.available_anchors]


def test_no_third_point_is_not_an_invented_extension_and_immature_extreme_is_excluded():
    rows = swing_bars()[:9]
    value = fibonacci(rows, 14400000, rows[-1].close)
    assert len(value.anchors) == 2 and value.extension_status == "insufficient_structure"
    assert all(level.kind == "retracement" for level in value.levels)
    assert fibonacci(rows[:4], 14400000, rows[3].close).status == "insufficient_structure"


def test_manual_anchors_validate_identity_order_geometry_and_invalidation_is_not_resurrected():
    rows = swing_bars()
    auto = fibonacci(rows, 14400000, rows[-1].close)
    keys = [v.key for v in auto.anchors]
    manual = fibonacci(rows, 14400000, rows[-1].close, keys)
    assert manual.selection == "manual" and manual.levels == auto.levels
    for bad in [keys[::-1], [keys[0], keys[0]], ["support:1", keys[1]]]:
        with pytest.raises(ValueError, match="fibonacci_"):
            fibonacci(rows, 14400000, rows[-1].close, bad)
    rows += [candle(13, price="90"), candle(14, price="125")]
    invalid = fibonacci(rows, 14400000, rows[-1].close, keys)
    assert invalid.status == invalid.extension_status == "invalidated"


def test_outside_bar_high_low_order_is_not_guessed():
    rows = swing_bars()
    rows[6] = rows[6].model_copy(update={"high": Decimal("140"), "low": Decimal("80")})
    value = fibonacci(rows, 14400000, rows[-1].close)
    assert rows[6].ts_open not in [v.anchor_open_ms for v in value.available_anchors]


@pytest.mark.parametrize("direction", ["up", "down"])
def test_two_families_are_required_for_ready_confirmation(direction):
    rows = [candle(i, price=str(100 + i if direction == "up" else 6000 - i)) for i in range(5000)]
    analysis = snapshot(history(rows)).analysis
    value = trend_systems(analysis)
    assert value.confirmed and value.ema_maturity == value.vegas_maturity == "ready"
    assert value.combined_direction == (
        "bullish_alignment" if direction == "up" else "bearish_alignment"
    )
    short = trend_systems(snapshot(history(rows[:200])).analysis)
    assert not short.confirmed and short.vegas_maturity == "immature"
    assert short.combined_direction == "unavailable"
    warming = trend_systems(
        snapshot(history(rows[:1000]), formula_version="crypto-price-v2").analysis,
        version="ema-vegas-confirmation-v2",
    )
    assert not warming.confirmed and warming.vegas_maturity == "warming"


def test_opposite_families_and_price_against_arrangement_never_jointly_confirm():
    analysis = snapshot(history([candle(i) for i in range(5000)])).analysis
    ema = dict(analysis.ema)
    for period, price in {12: "80", 144: "90", 169: "91", 576: "110", 676: "111"}.items():
        ema[str(period)] = ema[str(period)].model_copy(update={"value": Decimal(price)})
    value = trend_systems(analysis.model_copy(update={"ema": ema, "close": Decimal("80")}))
    assert value.ema_direction == "bullish_alignment"
    assert value.vegas_direction == "bearish_alignment"
    assert value.combined_direction == "conflict" and not value.confirmed
