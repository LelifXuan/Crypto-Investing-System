"""Pure weekly aggregation; GET reads archives only, never fetches or publishes."""

import asyncio
from collections import defaultdict
from decimal import Decimal, localcontext

from app.schemas.research import ResearchCandle
from app.schemas.research_horizons import ResearchWeeklyContext
from app.schemas.research_price import PRICE_EMA_PROFILES, TREND_EMA_PROFILES, ResearchLevel
from app.services.research_price import _ema, _pivots

DAY = 86_400_000
WEEK = 7 * DAY
MONDAY = 4 * DAY  # Unix epoch was Thursday; UTC weeks start on Monday.


def weekly_context(snapshot, history, *, closed_by_ms):
    analysis = snapshot.analysis
    if history.series != analysis.series or history.series.timeframe != "1d":
        raise ValueError("research_weekly_daily_market_mismatch")
    cutoff = min(closed_by_ms, analysis.event_time_ms)
    groups = defaultdict(list)
    for bar in history.candles:
        if bar.closed and analysis.first_open_ms <= bar.ts_open <= analysis.last_open_ms:
            if bar.ts_open + DAY <= cutoff:
                groups[(bar.ts_open - MONDAY) // WEEK * WEEK + MONDAY].append(bar)
    weeks = []
    gapped = bool(analysis.gaps)
    starts = sorted(groups)
    with localcontext() as ctx:
        ctx.prec = 34
        for start in starts:
            bars = groups[start]
            gapped |= any(
                b.ts_open - a.ts_open != DAY for a, b in zip(bars, bars[1:], strict=False)
            )
            complete = [b.ts_open for b in bars] == [start + n * DAY for n in range(7)]
            if not complete:
                # Partial input edges are excluded. Holes inside a closed week
                # invalidate the family rather than compressing calendar time.
                leading = start == starts[0] and bars[0].ts_open > start
                trailing = start + WEEK > cutoff
                if not leading and not trailing:
                    gapped = True
                continue
            weeks.append(
                ResearchCandle(
                    ts_open=start,
                    open=bars[0].open,
                    high=max(b.high for b in bars),
                    low=min(b.low for b in bars),
                    close=bars[-1].close,
                    volume=sum((b.volume for b in bars), Decimal(0)),
                    quote_volume=sum((b.quote_volume for b in bars), Decimal(0)),
                    closed=True,
                )
            )
    gapped |= any(b.ts_open - a.ts_open != WEEK for a, b in zip(weeks, weeks[1:], strict=False))
    values = [b.close for b in weeks] if not gapped else []
    # Earlier weekly projections used the v2 profile even for v1 day archives.
    profile = (
        "crypto-price-v3" if analysis.formula_version == "crypto-price-v3" else "crypto-price-v2"
    )
    trend_periods = TREND_EMA_PROFILES[profile]
    rows = {str(p): _ema(values, p) for p in PRICE_EMA_PROFILES[profile]}
    ema = {p: Decimal(r["value"]) if r["value"] is not None else None for p, r in rows.items()}
    fast = [ema[str(p)] for p in trend_periods]
    ema_side = (
        "unknown"
        if None in fast
        else "up"
        if fast[0] > fast[1] > fast[2]
        else "down"
        if fast[0] < fast[1] < fast[2]
        else "mixed"
    )
    tunnels = [ema[str(p)] for p in (12, 144, 169, 576, 676)]
    vegas = "unknown"
    if None not in tunnels:
        ref, a, b, c, d = tunnels
        vegas = (
            "up"
            if ref > max(a, b) and min(a, b) > max(c, d)
            else "down"
            if ref < min(a, b) and max(a, b) < min(c, d)
            else "mixed"
        )
    pivots = _pivots(weeks, WEEK) if not gapped else []
    levels = [
        ResearchLevel.model_validate(
            {
                **row,
                "state": "closed_breach"
                if (
                    weeks[-1].close < Decimal(row["price"])
                    if role == "support"
                    else weeks[-1].close > Decimal(row["price"])
                )
                else "unbreached_anchor",
            }
        )
        for role in ("support", "resistance")
        if (row := next((p for p in reversed(pivots) if p["role"] == role), None))
    ]
    return ResearchWeeklyContext(
        formula_version="complete-utc-week-ema-v2"
        if profile == "crypto-price-v3"
        else "complete-utc-week-ema-v1",
        source_snapshot_id=snapshot.snapshot_id,
        source_input_hash=analysis.input_hash,
        source_series=history.series,
        status="history_gapped"
        if gapped
        else "ready"
        if len(weeks) >= max(trend_periods)
        else "insufficient_history",
        closed_by_ms=cutoff,
        event_time_ms=weeks[-1].ts_open + WEEK if weeks else None,
        closed_weeks=len(weeks),
        close=weeks[-1].close if weeks else None,
        ema_direction=ema_side,
        vegas_direction=vegas,
        ema_values=ema,
        seed_weights={p: r["seed_weight"] for p, r in rows.items()},
        key_levels=tuple(levels),
    )


async def read_weekly_context(publications, snapshot, *, day_snapshot_id, as_of):
    if day_snapshot_id is None:
        return None
    daily = await publications.snapshot(day_snapshot_id, as_of=as_of)
    if daily is None:
        raise ValueError("research_weekly_daily_not_known")
    a, b = snapshot.analysis.series, daily.analysis.series
    if (a.asset, a.product, "1d") != (b.asset, b.product, b.timeframe):
        raise ValueError("research_weekly_daily_market_mismatch")
    history = await publications.history(daily)
    return await asyncio.to_thread(
        weekly_context, daily, history, closed_by_ms=snapshot.analysis.event_time_ms
    )
