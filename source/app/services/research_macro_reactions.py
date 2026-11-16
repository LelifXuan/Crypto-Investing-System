"""Bracket an official release with independently archived closed-bar prices."""

import hashlib
import json
from datetime import UTC, datetime, timedelta

from app.quant.macro import price_returns, reaction_sample_hash
from app.schemas.research import ResearchHistory
from app.schemas.research_macro_release_context import MacroPriceReaction

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def closed_bar_reaction(snapshot, history, event_time, *, as_of):
    event_time = ResearchHistory.aware_utc(event_time)
    as_of = ResearchHistory.aware_utc(as_of)
    analysis = snapshot.analysis
    series = analysis.series
    duration = series.duration_ms
    base = dict(
        series=series,
        event_time=event_time,
        snapshot_id=snapshot.snapshot_id,
        input_hash=analysis.input_hash,
        history_document=snapshot.history_document,
        source_available_at=analysis.available_at,
        source_published_at=snapshot.published_at,
    )

    def missing(status):
        return MacroPriceReaction(**base, status=status)

    if max(analysis.available_at, snapshot.published_at, event_time) > as_of:
        return missing("not_known_at_cutoff")
    bars = list(history.candles)
    window = [b for b in bars if analysis.first_open_ms <= b.ts_open <= analysis.last_open_ms]
    identity = dict(
        series=history.series.model_dump(),
        formula_version=analysis.formula_version,
        candles=[b.model_dump(mode="json") for b in window],
    )
    digest = hashlib.sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    if (
        history.series != series
        or history.received_at != analysis.available_at
        or history.source_url != analysis.source_url
        or len(window) != analysis.closed_bars
        or digest != analysis.input_hash
        or any(
            not b.closed
            or EPOCH + timedelta(milliseconds=b.ts_open + duration) > analysis.calculated_at
            for b in bars
        )
    ):
        return missing("invalid_prices")
    event_ms = (event_time - EPOCH) // timedelta(milliseconds=1)
    before = next((b for b in reversed(bars) if b.ts_open + duration <= event_ms), None)
    after = next((b for b in bars if b.ts_open + duration > event_ms), None)
    if before is None:
        return missing("outside_history")
    if after is None:
        return missing("not_yet_closed")
    if after.ts_open - before.ts_open != duration:
        return missing("history_gap")
    if EPOCH + timedelta(milliseconds=after.ts_open + duration) > as_of:
        return missing("not_yet_closed")
    if (
        not before.close.is_finite()
        or not after.close.is_finite()
        or min(before.close, after.close) <= 0
    ):
        return missing("invalid_prices")
    difference, change = price_returns(before.close, after.close)
    before_ms, after_ms = before.ts_open + duration, after.ts_open + duration
    return MacroPriceReaction(
        **base,
        status="observed",
        before_close_ms=before_ms,
        after_close_ms=after_ms,
        before_close=before.close,
        after_close=after.close,
        price_change=difference,
        percent_change=change,
        before_event_gap_ms=event_ms - before.ts_open - duration,
        after_event_gap_ms=after.ts_open + duration - event_ms,
        sample_input_hash=reaction_sample_hash(
            series, before_ms, before.close, after_ms, after.close
        ),
    )
