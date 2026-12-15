"""Pure projections of frozen inputs; never change existing price/replay v1 facts."""

from collections import Counter
from decimal import Decimal, localcontext

from app.schemas.research_price import TREND_EMA_PROFILES
from app.schemas.research_technical import (
    FibonacciAnchor,
    ResearchFibonacci,
    ResearchSeedDiagnostics,
    ResearchSeedSensitivity,
    ResearchTechnical,
    ResearchTrendSystems,
)
from app.services.research_price import SEED_TOLERANCE, _pivots


def trend_systems(analysis, *, version=None):
    """Observe the owner's arrangement rule; seed decay is a separate diagnostic.

    v1/v2 remain selectable for historical comparisons. Frozen numeric price
    inputs and their first-price EMA diagnostics are never rewritten.
    """
    legacy = analysis.formula_version == "crypto-price-v1"
    current = analysis.formula_version == "crypto-price-v3"
    arrangement = "ema-vegas-arrangement-v4" if current else "ema-vegas-arrangement-v3"
    version = version or ("ema-vegas-confirmation-v1" if legacy else arrangement)
    old_version = "ema-vegas-confirmation-v1" if legacy else "ema-vegas-confirmation-v2"
    if not current and version == old_version:
        return ResearchTrendSystems(formula_version=version, **_trend_fields(analysis))
    if legacy or version != arrangement:
        raise ValueError("research_system_projection_version_invalid")
    fields = _trend_fields(analysis)

    def complete(periods):
        rows = [analysis.ema.get(str(p)) for p in periods]
        if any(row is None or row.status == "missing" for row in rows):
            return "missing"
        if analysis.closed_bars < max(periods) or any(
            row.value is None or row.status == "immature" for row in rows
        ):
            return "immature"
        return "ready"

    def sensitivity(periods):
        rows = [analysis.ema.get(str(p)) for p in periods]
        if any(row is None or row.value is None or row.seed_weight is None for row in rows):
            return ResearchSeedSensitivity(status="unavailable")
        weight = max(row.seed_weight for row in rows)
        return ResearchSeedSensitivity(
            status="converged" if weight <= SEED_TOLERANCE else "sensitive", max_weight=weight
        )

    ema_periods, vegas_periods = (
        TREND_EMA_PROFILES[analysis.formula_version],
        (12, 144, 169, 576, 676),
    )
    ema_maturity, vegas_maturity = complete(ema_periods), complete(vegas_periods)
    ema = fields["ema_direction"] if ema_maturity == "ready" else "unavailable"
    vegas = fields["vegas_direction"] if vegas_maturity == "ready" else "unavailable"
    combined = (
        "unavailable"
        if "unavailable" in (ema, vegas)
        else ema
        if ema == vegas
        else "mixed"
        if "mixed" in (ema, vegas)
        else "conflict"
    )
    reference = analysis.ema.get(str(ema_periods[0]))
    price_relation = (
        "unavailable"
        if reference is None or reference.value is None
        else "above"
        if analysis.close > reference.value
        else "below"
        if analysis.close < reference.value
        else "at"
    )
    contiguous = analysis.quality == "closed_candles" and not analysis.gaps
    return ResearchTrendSystems(
        **{
            **fields,
            "formula_version": version,
            "confirmation_basis": "period_complete_arrangement",
            "ema_direction": ema,
            "vegas_direction": vegas,
            "combined_direction": combined,
            "ema_maturity": ema_maturity,
            "vegas_maturity": vegas_maturity,
            "confirmed": combined in {"bullish_alignment", "bearish_alignment"} and contiguous,
            f"price_vs_ema{ema_periods[0]}": price_relation,
            "seed_diagnostics": ResearchSeedDiagnostics(
                ema=sensitivity(ema_periods), vegas=sensitivity(vegas_periods)
            ),
            "history_contiguous": contiguous,
        }
    )


def _trend_fields(analysis):
    """Compute family directions and original seed-based confirmation from the frozen profile."""
    legacy = analysis.formula_version == "crypto-price-v1"
    periods = TREND_EMA_PROFILES[analysis.formula_version]

    def family(periods):
        rows = [analysis.ema.get(str(p)) for p in periods]
        if any(row is None or row.status == "missing" for row in rows):
            return None, "missing"
        if any(row.value is None or row.status == "immature" for row in rows):
            return None, "immature"
        return [row.value for row in rows], (
            "warming" if any(row.status == "warming" for row in rows) else "ready"
        )

    fast, ema_maturity = family(periods)
    vegas_values, vegas_maturity = family(
        (144, 169, 576, 676) if legacy else (12, 144, 169, 576, 676)
    )
    reference = analysis.close if legacy else vegas_values[0] if vegas_values else None
    tunnels = vegas_values if legacy else vegas_values[1:] if vegas_values else None
    ema = vegas = "unavailable"
    if fast:
        # Arrangement and current close are separate evidence. A close against
        # an ordered family cannot jointly confirm trend continuation.
        ema = (
            "bullish_alignment"
            if fast[0] > fast[1] > fast[2]
            else ("bearish_alignment" if fast[0] < fast[1] < fast[2] else "mixed")
        )
    bounds = {}
    if tunnels:
        low, high = min(tunnels[:2]), max(tunnels[:2])
        slow_low, slow_high = min(tunnels[2:]), max(tunnels[2:])
        bounds = dict(fast_lower=low, fast_upper=high, slow_lower=slow_low, slow_upper=slow_high)
        vegas = (
            "bullish_alignment"
            if reference > high and low > slow_high
            else ("bearish_alignment" if reference < low and high < slow_low else "mixed")
        )
    combined = (
        "unavailable"
        if "unavailable" in (ema, vegas)
        else (ema if ema == vegas else "mixed" if "mixed" in (ema, vegas) else "conflict")
    )
    if fast and combined == "bullish_alignment" and analysis.close <= fast[0]:
        combined = "mixed"
    if fast and combined == "bearish_alignment" and analysis.close >= fast[0]:
        combined = "mixed"
    return dict(
        ema_periods=periods,
        vegas_reference_period=None if legacy else 12,
        ema_direction=ema,
        vegas_direction=vegas,
        combined_direction=combined,
        ema_maturity=ema_maturity,
        vegas_maturity=vegas_maturity,
        confirmed=combined in ("bullish_alignment", "bearish_alignment")
        and ema_maturity == vegas_maturity == "ready",
        **bounds,
    )


def fibonacci(bars, duration, close, selection=None):
    """2+2 confirmed pivots only; simultaneous high/low has unknown intrabar order.

    Retracement = B - (B-A)*ratio. ABC extension = C + (B-A)*ratio;
    C must be chronologically later and strictly inside A/B. Last-two fallback
    does not invent C. Manual anchors must exist in these exact frozen inputs.
    """
    pivots = _pivots(bars, duration)
    counts = Counter(p["anchor_open_ms"] for p in pivots)
    ambiguous = {key for key, count in counts.items() if count > 1}
    available = [
        FibonacciAnchor(
            key=f"{p['role']}:{p['anchor_open_ms']}",
            **{key: p[key] for key in ("role", "price", "anchor_open_ms", "confirmed_at_ms")},
        )
        for p in pivots
        if p["anchor_open_ms"] not in ambiguous
    ]
    swings = []
    for pivot in available:
        if swings and pivot.role == swings[-1].role:
            if (
                pivot.price > swings[-1].price
                if pivot.role == "resistance"
                else pivot.price < swings[-1].price
            ):
                swings[-1] = pivot
        else:
            swings.append(pivot)
    mode = "manual" if selection else "automatic"
    anchors = []
    if selection:
        by_key = {p.key: p for p in available}
        if any(key not in by_key for key in selection):
            raise ValueError("fibonacci_anchor_not_confirmed")
        anchors = [by_key[key] for key in selection]
    elif len(swings) >= 2:
        anchors = swings[-2:]
        if len(swings) >= 3 and _valid_abc(swings[-3:]):
            anchors = swings[-3:]
    choices = {p.key: p for p in available[-60:]}
    choices.update({p.key: p for p in anchors})
    base = dict(selection=mode, available_anchors=tuple(choices.values()))
    if len(anchors) < 2:
        return ResearchFibonacci(
            **base,
            status="insufficient_structure",
            extension_status="insufficient_structure",
            note="尚无两点已确认摆动，不生成价位。",
        )
    a, b = anchors[:2]
    upward = a.role == "support"
    valid_ab = (
        a.anchor_open_ms < b.anchor_open_ms
        and a.role != b.role
        and (b.price > a.price if upward else b.price < a.price)
    )
    if not valid_ab or len(anchors) == 3 and not _valid_abc(anchors):
        if selection:
            raise ValueError("fibonacci_anchor_order_or_geometry_invalid")
        return ResearchFibonacci(
            **base,
            status="insufficient_structure",
            extension_status="insufficient_structure",
            note="最新摆动不构成有效高低结构，不生成价位。",
        )
    invalid = any(
        (row.close < a.price if upward else row.close > a.price)
        for row in bars
        if row.ts_open > b.anchor_open_ms
    )
    extension_invalid = bool(
        len(anchors) == 3
        and any(
            (row.close < anchors[2].price if upward else row.close > anchors[2].price)
            for row in bars
            if row.ts_open > anchors[2].anchor_open_ms
        )
    )
    levels = []
    with localcontext() as ctx:
        ctx.prec = 50
        distance = b.price - a.price
        for ratio in ("0", "0.236", "0.382", "0.5", "0.618", "0.786", "1"):
            levels.append(
                dict(
                    kind="retracement",
                    ratio=Decimal(ratio),
                    price=b.price - distance * Decimal(ratio),
                )
            )
        if len(anchors) == 3:
            for ratio in ("1", "1.272", "1.618", "2", "2.618"):
                price = anchors[2].price + distance * Decimal(ratio)
                # Negative projected prices have no market meaning.
                if price > 0:
                    levels.append(dict(kind="extension", ratio=Decimal(ratio), price=price))
    return ResearchFibonacci(
        **base,
        anchors=anchors,
        levels=levels,
        direction="up" if upward else "down",
        status="invalidated" if invalid else "ready",
        extension_status="insufficient_structure"
        if len(anchors) < 3
        else ("invalidated" if extension_invalid or invalid else "ready"),
        note=(
            "已确认摆动的机械价位；后续收盘越过 A、C 分别标记回撤、拓展失效。"
            "最后两根未确认 K 线不作为锚点。"
        ),
    )


def _valid_abc(points):
    a, b, c = points
    return (
        a.anchor_open_ms < b.anchor_open_ms < c.anchor_open_ms
        and (a.role == c.role != b.role)
        and (a.price < c.price < b.price if a.role == "support" else b.price < c.price < a.price)
    )


def technical(analysis, bars, selection=None):
    return ResearchTechnical(
        systems=trend_systems(analysis),
        fibonacci=fibonacci(
            bars,
            analysis.series.duration_ms,
            analysis.close,
            selection,
        ),
    )
