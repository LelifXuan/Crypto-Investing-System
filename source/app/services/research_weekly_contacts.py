"""Causal weekly reference levels derived from an explicit immutable daily archive."""

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, localcontext

from app.schemas.research_divergence import DivergenceAnchor
from app.schemas.research_momentum import canonical_momentum_decimal
from app.schemas.research_price import PRICE_EMA_PROFILES
from app.schemas.research_weekly_contacts import (
    ResearchWeeklyContacts,
    WeeklyContactLevel,
    WeeklyContactObservation,
)
from app.services.research_divergence import _ema_series
from app.services.research_horizons import DAY, MONDAY, WEEK
from app.services.research_momentum import _supported
from app.services.research_technical import fibonacci


def _digest(value):
    return hashlib.sha256(
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode()
    ).hexdigest()


def price_segment(snapshot, history):
    """Rebind even when a caller supplies a history rather than reading the store.

    Gaps remain in the returned data; the per-touch prefix decides whether a
    gap is actually relevant. Later missing bars cannot erase an earlier touch.
    """
    a = snapshot.analysis
    bars = [b for b in history.candles if a.first_open_ms <= b.ts_open <= a.last_open_ms]
    if (
        history.series != a.series
        or history.source_url != a.source_url
        or a.formula_version not in ("crypto-price-v2", "crypto-price-v3")
        or not bars
        or len(bars) != a.closed_bars
        or bars[0].ts_open != a.first_open_ms
        or bars[-1].ts_open + a.series.duration_ms != a.event_time_ms
        or bars[-1].close != a.close
        or any(not b.closed for b in bars)
        or _digest(
            dict(
                series=history.series.model_dump(),
                formula_version=a.formula_version,
                candles=[b.model_dump(mode="json") for b in bars],
            )
        )
        != a.input_hash
    ):
        raise ValueError("weekly_contact_price_archive_mismatch")
    return bars


@dataclass(frozen=True)
class WeeklyPriceBar:
    # Price geometry needs no invented volume, quote amount or new source series.
    ts_open: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal


def complete_weeks(days, touch_open_ms):
    """Return only the last whole UTC week known before the touch candle opens."""
    end = (touch_open_ms - MONDAY) // WEEK * WEEK + MONDAY
    prior = [b for b in days if b.ts_open + DAY <= end]
    if not prior:
        return [], [], "insufficient_history"
    if any(b.ts_open - a.ts_open != DAY for a, b in zip(prior, prior[1:], strict=False)):
        return [], [], "history_gapped"
    if prior[-1].ts_open + DAY != end:
        return [], [], "source_lag"
    groups = defaultdict(list)
    for bar in prior:
        groups[(bar.ts_open - MONDAY) // WEEK * WEEK + MONDAY].append(bar)
    weeks, used = [], []
    for start in sorted(groups):
        rows = groups[start]
        if [b.ts_open for b in rows] != [start + i * DAY for i in range(7)]:
            if start == min(groups) and rows[0].ts_open > start:
                continue  # The archive began during this week; never fill its prefix.
            return [], [], "history_gapped"
        weeks.append(
            WeeklyPriceBar(
                start,
                rows[0].open,
                max(b.high for b in rows),
                min(b.low for b in rows),
                rows[-1].close,
            )
        )
        used.extend(rows)
    return weeks, used, "projected" if weeks else "insufficient_history"


def _weekly_formula(profile):
    return (
        "research-weekly-contacts-v2"
        if profile == "crypto-price-v3"
        else "research-weekly-contacts-v1"
    )


def _observation(event, touch, days, source_series, canonical_rows=None, *, profile):
    base = dict(
        event_id=event.event_id,
        touch_open_ms=touch.ts_open,
        touch_low=touch.low,
        touch_high=touch.high,
        touch_close=touch.close,
    )
    weeks, used, status = complete_weeks(days, touch.ts_open)
    if status != "projected":
        return WeeklyContactObservation(**base, status=status)
    count = len(weeks)
    periods = PRICE_EMA_PROFILES[profile]
    # This memo belongs to one immutable daily archive and one projection call.
    # Reuse only serialization, never a later prefix, level or knowledge clock.
    canonical_rows = {} if canonical_rows is None else canonical_rows

    def canonical_row(bar):
        if bar.ts_open not in canonical_rows:
            canonical_rows[bar.ts_open] = [
                bar.ts_open,
                *(
                    str(canonical_momentum_decimal(getattr(bar, key)))
                    for key in ("open", "high", "low", "close", "volume", "quote_volume")
                ),
            ]
        return canonical_rows[bar.ts_open]

    prefix_hash = _digest(
        [
            _weekly_formula(profile),
            source_series.model_dump(),
            [canonical_row(b) for b in used],
        ]
    )
    base.update(
        first_week_open_ms=weeks[0].ts_open,
        basis_close_ms=weeks[-1].ts_open + WEEK,
        closed_weeks=count,
        prefix_hash=prefix_hash,
        missing_ema_periods=tuple(p for p in periods if count < p),
    )
    try:
        for bar in weeks:
            for value in (bar.open, bar.high, bar.low, bar.close):
                _supported(value, exponent=64)
        emas = _ema_series([b.close for b in weeks], periods)
        with localcontext() as context:
            context.prec, context.rounding = 64, ROUND_HALF_EVEN
            fib = fibonacci(weeks, WEEK, weeks[-1].close)
        contacts = []

        def add(kind, label, lower, upper, anchors=()):
            if lower > 0 and touch.low <= upper and touch.high >= lower:
                contacts.append(
                    WeeklyContactLevel(
                        kind=kind,
                        label=label,
                        lower=lower,
                        upper=upper,
                        fib_anchors=anchors,
                        close_position="below"
                        if touch.close < lower
                        else "above"
                        if touch.close > upper
                        else "inside",
                    )
                )

        for period in periods:
            if period >= 144:
                continue
            if count >= period:
                add("ema", f"EMA{period}", emas[period][-1], emas[period][-1])
        for low, high, name in ((144, 169, "fast"), (576, 676, "slow")):
            if count >= high:
                values = emas[low][-1], emas[high][-1]
                add(f"vegas_{name}", f"VEGAS{low}/{high}", min(values), max(values))
        if fib.status == "ready":
            anchors = tuple(
                DivergenceAnchor(
                    role=a.role,
                    price=a.price,
                    open_ms=a.anchor_open_ms,
                    index=(a.anchor_open_ms - weeks[0].ts_open) // WEEK,
                    confirmed_at_ms=a.confirmed_at_ms,
                )
                for a in fib.anchors
            )
            for level in fib.levels:
                if level.kind == "extension" and fib.extension_status != "ready":
                    continue
                add(
                    f"fib_{level.kind}",
                    f"Fib {level.kind} {level.ratio}",
                    level.price,
                    level.price,
                    anchors,
                )
        return WeeklyContactObservation(
            **base,
            status="projected"
            if count >= min(periods) or fib.status == "ready"
            else "insufficient_history",
            contacts=tuple(contacts),
            fibonacci_status=fib.status,
        )
    except ValueError as exc:
        if str(exc) != "research_momentum_unsupported_precision":
            raise
        return WeeklyContactObservation(**base, status="unsupported_precision")


def weekly_contacts(frame, snapshot, history, daily, daily_history, *, as_of):
    """Frame/source clocks stay visible; this is a historical mathematical projection."""
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("weekly_contact_aware_cutoff_required")
    if max(snapshot.published_at, snapshot.analysis.available_at) > as_of:
        raise ValueError("weekly_contact_price_not_known")
    if (frame.snapshot_id, frame.input_hash, frame.history_document, frame.series) != (
        snapshot.snapshot_id,
        snapshot.analysis.input_hash,
        snapshot.history_document,
        snapshot.analysis.series,
    ):
        raise ValueError("weekly_contact_frame_scope_mismatch")
    base = dict(
        formula_version=_weekly_formula(snapshot.analysis.formula_version),
        as_of=as_of,
        snapshot_id=frame.snapshot_id,
        input_hash=frame.input_hash,
        series=frame.series,
        first_open_ms=frame.first_open_ms,
        event_time_ms=frame.event_time_ms,
    )
    if daily is None:
        return ResearchWeeklyContacts(**base, status="not_requested")
    if daily.analysis.series != frame.series.model_copy(update={"timeframe": "1d"}):
        raise ValueError("weekly_contact_daily_scope_mismatch")
    if max(daily.published_at, daily.analysis.available_at) > as_of:
        return ResearchWeeklyContacts(**base, status="not_known")
    base.update(
        formula_version=_weekly_formula(daily.analysis.formula_version),
        source_snapshot_id=daily.snapshot_id,
        source_input_hash=daily.analysis.input_hash,
        source_history_document=daily.history_document,
        source_series=daily.analysis.series,
        source_available_at=daily.analysis.available_at,
        source_published_at=daily.published_at,
    )
    if daily.analysis.event_time_ms > frame.event_time_ms:
        return ResearchWeeklyContacts(**base, status="source_after_price")
    bars = price_segment(snapshot, history)
    price_segment(daily, daily_history)
    # A source document may retain closed rows before its current continuous
    # calculation segment. Its full immutable document hash binds those bytes;
    # the per-touch prefix, not a later gap, decides their historical usability.
    # Normal producers may already have cropped them: never reconstruct rows
    # that are absent from the actual document.
    days = daily_history.candles
    if len(days) > 5000 or any(
        not bar.closed or bar.ts_open > daily.analysis.last_open_ms for bar in days
    ):
        raise ValueError("weekly_contact_archive_bounds_invalid")
    by_time = {b.ts_open: b for b in bars}
    observations, canonical_rows = [], {}
    for event in frame.events:
        touch = by_time.get(event.second.open_ms)
        if (
            touch is None
            or getattr(touch, "low" if event.second.role == "support" else "high")
            != event.second.price
        ):
            raise ValueError("weekly_contact_event_anchor_changed")
        observations.append(
            _observation(
                event,
                touch,
                days,
                daily.analysis.series,
                canonical_rows,
                profile=daily.analysis.formula_version,
            )
        )
    return ResearchWeeklyContacts(**base, status="projected", observations=tuple(observations))
