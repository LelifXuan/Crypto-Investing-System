from decimal import Decimal as D

import pytest
from test_order_flow_analysis import BASE, HOUR, IID, SYMBOL, calc, candle, sample, ts

from app.services import order_flow_reader, order_flow_review
from app.services.order_flow_review import FORWARD_FROM


def cohorts(result, basis="reported"):
    return [p for p in result.review.cohorts if p.basis == basis]


def falling_bodies(n, start=BASE):
    data = sample(range(10, 10 + n), start)
    for i, bar in enumerate(data.candles):
        data.candles[i] = candle(bar.ts_open, bar.close, opening=bar.close + 1)
    return data


def test_horizons_never_cross_partition_or_see_pending_prices():
    result = calc(falling_bodies(25, FORWARD_FROM - 20 * HOUR))
    assert result.review.holdout_at == FORWARD_FROM - 6 * HOUR
    for s in result.stats:
        parts = cohorts(result, s.basis)
        assert [p.bars for p in parts] == [14, 6, 5]
        assert sum(len(p.events) for p in parts) == s.events
        for p in parts:
            for h in p.horizons:
                assert h.samples + h.excluded_boundary + h.pending == len(p.events)
                assert h.samples == sum(h.bars in e.moves for e in p.events)
    early, hold, forward = cohorts(result)
    assert [h.excluded_boundary for h in early.horizons] == [1, 3, 5, 10]
    assert [h.excluded_boundary for h in hold.horizons] == [1, 3, 5, 6]
    assert [h.pending for h in forward.horizons] == [1, 3, 5, 5]
    assert early.events[-1].moves == hold.events[-1].moves == forward.events[-1].moves == {}
    assert hold.events[-1].known_at == FORWARD_FROM
    assert forward.events[0].known_at == FORWARD_FROM + HOUR
    assert D(early.events[0].moves[3]) == 30
    assert early.events[0].break_after == 2 and early.events[0].break_side == "up"
    assert early.events[-2].break_side == "incomplete"
    assert early.events[10].regime == "前史不足" and early.events[11].regime == "上涨"
    assert forward.events[0].location == "上探前 20 根高点后回落"
    assert forward.events[0].shape == "长实体"
    assert forward.events[0].strength == "至少 15%"


@pytest.mark.parametrize("low", [False, True])
def test_cvd_is_assigned_by_confirmation_not_pivot_and_uses_pair_strength(low):
    values = [10, 11, 15, 12, 11, 10, 12, 16, 12, 10, 9, 8, 7]
    data = sample([30 - v for v in values] if low else values)
    if not low:
        data.takers = {k: (s, b) for k, (b, s) in data.takers.items()}
    data.quote_volumes[ts(BASE + 6 * HOUR)] = D(101)
    result = calc(data)
    early, hold, _ = cohorts(result, "cvd")
    assert not early.events
    event = hold.events[0]
    assert event.index == 9 and event.known_at == BASE + 10 * HOUR
    assert event.direction == ("up" if low else "down")
    assert D(event.strength_pct) == 20 and event.quality == "含成交额差异"
    assert D(event.moves[3]) == (15 if low else 30)
    data.takers.pop(ts(BASE + 8 * HOUR))
    assert not cohorts(calc(data), "cvd")[1].events


def test_classification_only_sees_prefix_and_preceding_regime(monkeypatch):
    calls = []

    def capture(symbol, tf, rows):
        assert symbol == SYMBOL and tf == "1h"
        calls.append(len(rows))
        return [dict(pattern_type="double_top", stage="retested")] if len(rows) == 6 else []

    monkeypatch.setattr(order_flow_review, "reversal_observations", capture)
    data = falling_bodies(20)
    data.candles[11] = candle(BASE + 11 * HOUR, 1, opening=2)
    event = cohorts(calc(data))[0].events
    assert calls == list(range(1, 21))
    assert event[5].pattern == "M 顶回测带内" and event[4].pattern == "未见形态"
    assert event[11].regime == "上涨"
    assert event[11].moves == {1: "2100"}


def test_old_cache_uses_closed_bars_without_touching_archive(tmp_path):
    result = calc(falling_bodies(16))
    path = tmp_path / "old.json"
    payload = result.model_dump_json(
        exclude={
            "review": True,
            "stats": {"__all__": {"horizons": {"__all__": {"pending", "excluded_boundary"}}}},
        }
    ).encode()
    path.write_bytes(payload)
    restored = order_flow_reader._read(path, IID, "1h", result.generated_at)
    assert restored.generated_at == result.generated_at and path.read_bytes() == payload
    assert restored.stats == result.stats
    assert cohorts(restored)[0].events[0].pattern == "旧缓存缺原始量"
    assert cohorts(restored)[0].horizons == cohorts(result)[0].horizons
