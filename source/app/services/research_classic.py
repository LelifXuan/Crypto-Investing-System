"""Project bounded classic geometry from an explicitly verified price archive.

No mutable page cache, source network reads, fused score or execution permission.
Legacy fits use floats internally; precision limits and the approximate nature
are explicit, while every published price remains a decimal string.
"""

import asyncio
import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

from app.schemas.research_classic import ResearchClassicFrame, ResearchClassicInputs
from app.services.structure.classic import build_classic_patterns_payload, detect_classic_patterns
from app.services.structure.pivots import detect_pivots_adaptive


def _hash(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _supported(value):
    digits = list(value.as_tuple().digits)
    while len(digits) > 1 and digits[-1] == 0:
        digits.pop()
    return value > 0 and len(digits) <= 15 and abs(value.as_tuple().exponent) <= 64


def classic_frame(snapshot, history):
    analysis = snapshot.analysis
    bars = [
        b for b in history.candles if analysis.first_open_ms <= b.ts_open <= analysis.last_open_ms
    ]
    if (
        history.series != analysis.series
        or history.source_url != analysis.source_url
        or len(bars) != analysis.closed_bars
        or not bars
        or bars[0].ts_open != analysis.first_open_ms
        or bars[-1].ts_open != analysis.last_open_ms
        or bars[-1].close != analysis.close
        or any(not b.closed for b in bars)
        or _hash(
            {
                "series": history.series.model_dump(),
                "formula_version": analysis.formula_version,
                "candles": [b.model_dump(mode="json") for b in bars],
            }
        )
        != analysis.input_hash
    ):
        raise ValueError("research_classic_history_identity_invalid")
    window = bars[-180:]
    base = dict(
        snapshot_id=snapshot.snapshot_id,
        input_hash=analysis.input_hash,
        series=analysis.series,
        source_available_at=analysis.available_at,
        source_published_at=snapshot.published_at,
        event_time_ms=analysis.event_time_ms,
        window_first_open_ms=window[0].ts_open,
        window_bars=len(window),
        window_input_hash=_hash([b.model_dump(mode="json") for b in window]),
    )

    def unavailable(status):
        return ResearchClassicFrame(**base, status=status)

    if analysis.formula_version not in {"crypto-price-v2", "crypto-price-v3"}:
        return unavailable("unsupported_profile")
    if (
        analysis.gaps
        or analysis.quality != "closed_candles"
        or any(
            b.ts_open != analysis.first_open_ms + i * analysis.series.duration_ms
            for i, b in enumerate(bars)
        )
    ):
        return unavailable("history_gapped")
    if len(window) < 40:
        return unavailable("insufficient_history")
    if not all(_supported(v) for b in window for v in (b.open, b.high, b.low, b.close)):
        return unavailable("unsupported_precision")
    candles = [
        SimpleNamespace(
            ts_open=datetime.fromtimestamp(b.ts_open / 1000, timezone.utc),
            open=b.open,
            high=b.high,
            low=b.low,
            close=b.close,
        )
        for b in window
    ]
    pivots = detect_pivots_adaptive(candles, timeframe=analysis.series.timeframe)
    # This archived research contract explicitly declares v11. Keep its fixed
    # channel fit; the structure page's v12 multiscale detector is a separate
    # publication version and must not silently rewrite old research evidence.
    candidates = detect_classic_patterns(
        candles, pivots, max_candidates=4, multiscale_channels=False
    )
    payload = build_classic_patterns_payload(
        analysis.series.key, analysis.series.timeframe, candles, candidates
    )
    primary = payload["primary"]
    if primary is None:
        return unavailable("no_qualified_pattern")
    if primary["status"] not in {
        "forming",
        "breakout_confirmed",
        "breakdown_confirmed",
        "near_breakout",
    }:
        return unavailable("inactive_model")
    boundaries = {line["role"]: line for line in primary["lines"]}
    if not {"upper_boundary", "lower_boundary"} <= set(boundaries):
        return unavailable("unsupported_geometry")

    def point(p):
        stamp = datetime.fromisoformat(p["time"].replace("Z", "+00:00"))
        return dict(open_ms=int(stamp.timestamp() * 1000), price=p["price"])

    upper = [point(p) for p in boundaries["upper_boundary"]["points"]]
    lower = [point(p) for p in boundaries["lower_boundary"]["points"]]
    if len(upper) != 2 or len(lower) != 2:
        return unavailable("unsupported_geometry")
    end = upper[-1]["open_ms"]
    close = next(b.close for b in window if b.ts_open == end)
    hi, lo = Decimal(upper[-1]["price"]), Decimal(lower[-1]["price"])
    position = (
        "above"
        if close > hi
        else "at_upper"
        if close == hi
        else "below"
        if close < lo
        else "at_lower"
        if close == lo
        else "inside"
    )
    kind = primary["source_pattern_type"]
    direction = (
        "horizontal"
        if kind.startswith("rectangle")
        else "converging"
        if "triangle" in kind or "wedge" in kind
        else "up"
        if Decimal(upper[-1]["price"]) > Decimal(upper[0]["price"])
        else "down"
        if Decimal(upper[-1]["price"]) < Decimal(upper[0]["price"])
        else "horizontal"
    )
    return ResearchClassicFrame(
        **base,
        status="ready",
        primary=dict(
            pattern=kind,
            label=primary["display_name"],
            phase=primary["status"],
            direction=direction,
            lines=[dict(role="upper", points=upper), dict(role="lower", points=lower)],
            polygon=[upper[0], upper[-1], lower[-1], lower[0]],
            boundary_close_ms=end + analysis.series.duration_ms,
            boundary_close=close,
            current=end + analysis.series.duration_ms == analysis.event_time_ms,
            position=position,
        ),
    )


async def build_classic_inputs(publications, snapshot, history, *, as_of, day_snapshot_id):
    four = await asyncio.to_thread(classic_frame, snapshot, history)
    daily, status = None, "not_requested"
    if day_snapshot_id:
        status = "not_known"
        day = await publications.snapshot(day_snapshot_id, as_of=as_of)
        if day:
            if (
                day.analysis.series.asset,
                day.analysis.series.product,
                day.analysis.series.timeframe,
            ) != (snapshot.analysis.series.asset, snapshot.analysis.series.product, "1d"):
                raise ValueError("research_classic_daily_market_mismatch")
            if day.analysis.event_time_ms > snapshot.analysis.event_time_ms:
                status = "after_four_hour_close"
            else:
                try:
                    daily = await asyncio.to_thread(
                        classic_frame, day, await publications.history(day)
                    )
                    status = "projected"
                except (ValueError, OSError, TypeError):
                    status = "unreadable"
    return ResearchClassicInputs(
        as_of=as_of,
        four_hour=four,
        daily_snapshot_id=day_snapshot_id,
        daily_status=status,
        daily=daily,
    )
