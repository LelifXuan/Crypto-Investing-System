"""Conditional review of closed OKX bars. Never copy the terminal pattern onto past events."""

from datetime import UTC, datetime
from decimal import Decimal as D
from decimal import localcontext

from app.schemas.order_flow import FlowCohort, FlowEvent, FlowReview
from app.services.order_flow_study import STEPS, horizon, number, signed_move, single_events
from app.services.structure.reversals import reversal_observations

# Fixed v1 calendar split, not a guarantee of point-in-time source availability.
FORWARD_FROM = datetime(2026, 12, 14, tzinfo=UTC)
_STAGES = {
    "testing_second_extreme": "试探",
    "awaiting_neckline": "待穿越",
    "confirmed": "已穿越",
    "retested": "回测带内",
    "reclaimed": "越过另一侧",
}


def _regime(bars, i):
    if i < 11:
        return "前史不足"
    # Ten close-to-close changes BEFORE the signal candle. The 40% threshold
    # and the strength buckets below are exploratory, not fitted parameters.
    closes = [D(b.close) for b in bars[i - 11 : i]]
    path = sum(abs(b - a) for a, b in zip(closes, closes[1:], strict=False))
    move = closes[-1] - closes[0]
    if not path or abs(move) < D(".4") * path:
        return "震荡"
    return "上涨" if move > 0 else "下跌"


def _shape(b):
    o, h, low, c = map(D, (b.open, b.high, b.low, b.close))
    span = h - low
    if not span:
        return "无振幅"
    if abs(c - o) * 2 >= span:
        return "长实体"
    upper, lower = h - max(o, c), min(o, c) - low
    if max(upper, lower) * 2 < span or upper == lower:
        return "混合"
    return "长上影" if upper > lower else "长下影"


def _pattern(rows, tf, i):
    if rows is None:
        # v2 publications omit base volume. Don't fabricate candles for replay.
        return "旧缓存缺原始量"
    items = reversal_observations(rows[0].instrument_id, tf, rows[: i + 1])
    return (
        " · ".join(
            ("M 顶" if item["pattern_type"] == "double_top" else "W 底") + _STAGES[item["stage"]]
            for item in items
        )
        or "未见形态"
    )


def _features(bars, i, divergence, opens, basis):
    b = bars[i]
    if divergence:
        left, right = opens[divergence.first_at], opens[divergence.second_at]
        # The first pivot's flow cancels in CVD[right]-CVD[left].
        total = sum(D(x.buy) + D(x.sell) for x in bars[left + 1 : right + 1])
        strength = abs(D(divergence.second_cvd) - D(divergence.first_cvd)) * 100 / total
        scope = bars[left : i + 1]
    elif basis == "estimated":
        return abs(D(b.estimated)) * 100 / D(b.quote_volume), "小周期估算"
    else:
        strength = abs(D(b.normalized_pct))
        scope = [b]
    return strength, "含成交额差异" if any(x.quality != "matched" for x in scope) else "全部核对"


def _break(bars, i, end):
    # A post-event outcome only. Test closes, not unordered intrabar extremes.
    for j in range(i + 1, min(i + 11, end)):
        if D(bars[j].close) > D(bars[i].high):
            return "up", j - i
        if D(bars[j].close) < D(bars[i].low):
            return "down", j - i
    return ("none" if i + 10 < end else "incomplete"), None


def _events(bars, divergences, basis):
    if basis == "cvd":
        closes = {b.close_at: i for i, b in enumerate(bars)}
        return [
            (closes[d.known_at], -1 if d.kind.endswith("顶背离") else 1, d) for d in divergences
        ]
    return [(i, side, None) for i, side in single_events(bars, basis)[1]]


def review(bars, divergences, rows, tf):
    """Use one clock for every basis and every horizon, including delayed pivots."""
    opens = {b.open_at: i for i, b in enumerate(bars)}
    n = len(bars)
    freeze = next((i for i, b in enumerate(bars) if b.open_at >= FORWARD_FROM), n)
    cut = freeze * 7 // 10
    periods = [("early", 0, cut), ("holdout", cut, freeze), ("forward", freeze, n)]
    patterns = {}
    cohorts = []
    with localcontext() as ctx:
        ctx.prec = 50
        for basis in ("reported", "estimated", "cvd"):
            events = _events(bars, divergences, basis)
            for phase, start, end in periods:
                subset = [(i, s, d) for i, s, d in events if start <= i < end]
                records = []
                for i, side, d in subset:
                    if i not in patterns:
                        patterns[i] = _pattern(rows, tf, i)
                    strength, quality = _features(bars, i, d, opens, basis)
                    outcome, after = _break(bars, i, end)
                    records.append(
                        FlowEvent(
                            known_at=bars[i].close_at,
                            index=i,
                            direction="up" if side > 0 else "down",
                            kind=d.kind
                            if d
                            else ("价跌 · 正差额" if side > 0 else "价涨 · 负差额"),
                            regime=_regime(bars, i),
                            location=bars[i].context or "前史不足",
                            pattern=patterns[i],
                            shape=_shape(bars[i]),
                            strength_pct=number(strength),
                            strength="低于 5%"
                            if strength < 5
                            else "5% 至不足 15%"
                            if strength < 15
                            else "至少 15%",
                            quality=quality,
                            moves={
                                step: number(signed_move(bars, i, side, step))
                                for step in STEPS
                                if i + step < end
                            },
                            break_side=outcome,
                            break_after=after,
                        )
                    )
                pairs = [(i, s) for i, s, _ in subset]
                cohorts.append(
                    FlowCohort(
                        basis=basis,
                        phase=phase,
                        bars=end - start,
                        start_at=bars[start].close_at if start < end else None,
                        end_at=bars[end - 1].close_at if start < end else None,
                        events=records,
                        horizons=[horizon(bars[:end], pairs, h, boundary=end < n) for h in STEPS],
                    )
                )
    return FlowReview(
        forward_at=FORWARD_FROM,
        holdout_at=bars[cut].open_at if cut < freeze else None,
        cohorts=cohorts,
    )
