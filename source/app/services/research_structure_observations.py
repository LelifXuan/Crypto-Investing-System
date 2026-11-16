"""Confirmed-anchor episodes from frozen closed candles; no intrabar fill claims."""

from decimal import Decimal

from app.schemas.research_observations import StructuralRetest
from app.services.research_price import _pivots


def structural_retests(analysis, bars):
    duration = analysis.series.duration_ms
    pivots = _pivots(bars, duration)
    result = []
    for side, role in (("long", "resistance"), ("short", "support")):
        level = next((item for item in analysis.key_levels if item.role == role), None)
        if level is None:
            result.append(StructuralRetest(side=side, status="anchor_missing"))
            continue
        # Validate anchor identity against the complete frozen range. Display
        # slicing and a later pivot must not move an earlier confirmation clock.
        candidate = next((p for p in reversed(pivots) if p["role"] == role), None)
        if candidate is None or any(
            getattr(level, key) != (Decimal(candidate[key]) if key == "price" else candidate[key])
            for key in ("role", "price", "anchor_open_ms", "confirmed_at_ms", "formula")
        ):
            raise ValueError("research_retest_anchor_input_mismatch")
        broken = bars[-1].close > level.price if side == "long" else bars[-1].close < level.price
        if (level.state == "closed_breach") != broken:
            raise ValueError("research_retest_anchor_state_mismatch")
        if analysis.gaps or any(
            b.ts_open - a.ts_open != duration for a, b in zip(bars, bars[1:], strict=False)
        ):
            result.append(StructuralRetest(side=side, status="history_gapped", anchor=level))
            continue
        status = "waiting_break"
        breakout = retest = invalidated = None
        active = False
        for previous, bar in zip(bars, bars[1:], strict=False):
            if bar.ts_open < level.confirmed_at_ms:
                continue
            stamp = bar.ts_open + duration
            beyond = bar.close > level.price if side == "long" else bar.close < level.price
            prior_beyond = (
                previous.close > level.price if side == "long" else previous.close < level.price
            )
            lost = bar.close < level.price if side == "long" else bar.close > level.price
            if active and lost:
                active, status, invalidated = False, "invalidated", stamp
                continue
            if not active and beyond and not prior_beyond:
                active, status, breakout = True, "waiting_retest", stamp
                retest = invalidated = None
                continue  # A breakout bar cannot certify its own later retest.
            if active and bar.low <= level.price <= bar.high:
                retest, status = stamp, "retest_held"
        age = (analysis.event_time_ms - retest) // duration if retest is not None else None
        if active and age == 0:
            status = "retest_latest"
        result.append(
            StructuralRetest(
                side=side,
                status=status,
                anchor=level,
                breakout_close_ms=breakout,
                retest_close_ms=retest,
                invalidated_close_ms=invalidated,
                bars_since_retest=age,
            )
        )
    return tuple(result)
