"""Closed-window event study. Positive direction means buy pressure, not a trade."""

from decimal import Decimal

from app.schemas.order_flow import FlowBar, FlowDivergence, FlowHorizon, FlowStatistics

D = Decimal
STEPS = (1, 3, 5, 10)


def number(value):
    return format(value, "f") if value is not None else None


def _mean(values):
    return sum(values, D(0)) / len(values) if values else None


def signed_move(bars, i, side, step):
    base = D(bars[i].close)
    return side * (D(bars[i + step].close) - base) * 100 / base


def horizon(bars, events, step, *, boundary=False):
    returns, favorable, adverse = [], [], []
    for i, side in events:
        if i + step >= len(bars):
            continue
        # Anchor to the close at which the event became observable. Exclude
        # that candle's range, including on delayed pivot confirmations.
        base = D(bars[i].close)
        window = bars[i + 1 : i + 1 + step]
        returns.append(signed_move(bars, i, side, step))
        best = max(D(b.high) if side > 0 else -D(b.low) for b in window)
        worst = min(D(b.low) if side > 0 else -D(b.high) for b in window)
        favorable.append(max(D(0), best - side * base) * 100 / base)
        adverse.append(max(D(0), side * base - worst) * 100 / base)
    wins = [x for x in returns if x > 0]
    losses = [-x for x in returns if x < 0]
    return FlowHorizon(
        bars=step,
        samples=len(returns),
        excluded_boundary=len(events) - len(returns) if boundary else 0,
        pending=0 if boundary else len(events) - len(returns),
        aligned=len(wins),
        opposed=len(losses),
        flat=returns.count(0),
        mean_pct=number(_mean(returns)),
        mfe_pct=number(_mean(favorable)),
        mae_pct=number(_mean(adverse)),
        payoff=number(_mean(wins) / _mean(losses)) if wins and losses else None,
    )


def _statistics(bars, basis, eligible, events):
    return FlowStatistics(
        basis=basis,
        eligible=eligible,
        events=len(events),
        horizons=[horizon(bars, events, n) for n in STEPS],
    )


def _pivots(bars):
    """Compare CVD at two price pivots of the same kind within one segment."""
    observed, events = [], []
    eligible = 0
    for side in (1, -1):
        prices = [D(b.high) if side == 1 else -D(b.low) for b in bars]
        previous = None
        for i in range(2, len(bars) - 2):
            if prices[i] <= max(prices[i - 2 : i]) or prices[i] <= max(prices[i + 1 : i + 3]):
                continue
            left, previous = previous, i
            if (
                left is None
                or bars[left].segment is None
                or bars[left].segment != bars[i + 2].segment
            ):
                continue
            eligible += 1
            delta = (D(bars[i].cvd) - D(bars[left].cvd)) * side
            move = prices[i] - prices[left]
            if delta * move >= 0:
                continue
            regular = move > 0
            label = ("常规" if regular else "隐性") + ("顶背离" if side > 0 else "底背离")
            middle = bars[left + 1 : i]
            neck = min(D(b.low) for b in middle) if side > 0 else max(D(b.high) for b in middle)
            observed.append(
                FlowDivergence(
                    kind=label,
                    first_at=bars[left].open_at,
                    second_at=bars[i].open_at,
                    known_at=bars[i + 2].close_at,
                    first_price=number(abs(prices[left])),
                    second_price=number(abs(prices[i])),
                    first_cvd=bars[left].cvd,
                    second_cvd=bars[i].cvd,
                    neckline=number(neck),
                )
            )
            # Both higher price highs vs falling CVD and lower price highs vs
            # rising CVD test a downward path. Low-point pairs mirror that.
            events.append((i + 2, -side))
    return sorted(observed, key=lambda x: x.known_at), _statistics(bars, "cvd", eligible, events)


def single_events(bars, basis):
    signals = [getattr(b, basis + "_signal") for b in bars]
    return signals, [
        (i, 1 if s == "price_down_flow_up" else -1)
        for i, s in enumerate(signals)
        if s in {"price_up_flow_down", "price_down_flow_up"}
    ]


def study(bars: list[FlowBar]):
    stats = []
    for basis in ("reported", "estimated"):
        signals, events = single_events(bars, basis)
        stats.append(_statistics(bars, basis, len(signals) - signals.count("unknown"), events))
    observations, cvd = _pivots(bars)
    return observations, [*stats, cvd]
