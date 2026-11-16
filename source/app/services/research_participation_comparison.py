"""Raw interval comparisons at common price swings, independent of MACD matches."""

from decimal import ROUND_HALF_EVEN, Decimal, localcontext

from app.schemas.research import ResearchHistory
from app.schemas.research_divergence import divergence_kind
from app.schemas.research_participation_comparison import (
    ParticipationComparisonFrame,
    ParticipationPairMetric,
    ParticipationPairOI,
    ParticipationPricePair,
)
from app.services.research_divergence import _anchors, _lifecycle, _pairs
from app.services.research_momentum import _supported, momentum_frame
from app.services.research_participation import cvd_interval, digest, wire

ZERO = Decimal(0)


def comparison_limits(limit, expiry_bars):
    if type(limit) is not int or not 1 <= limit <= 64:
        raise ValueError("participation_comparison_limit_invalid")
    if type(expiry_bars) is not int or not 1 <= expiry_bars <= 120:
        raise ValueError("participation_comparison_expiry_invalid")


def _metric(base, delta, *, first, second, range_hash, known_at):
    return ParticipationPairMetric(
        **base,
        status="observed",
        raw_change=wire(delta),
        relation="higher" if delta > 0 else "lower" if delta < 0 else "equal",
        kind=divergence_kind(first.role, first.price, second.price, ZERO, delta),
        range_hash=range_hash,
        knowledge_floor_at=known_at,
    )


def _obv(snapshot, bars, first, second):
    selected = bars[first.index : second.index + 1]
    base = dict(
        name="obv",
        unit=snapshot.analysis.series.asset
        if snapshot.analysis.series.product == "SPOT"
        else "contracts",
        relation_to_price="same_market",
        comparison_basis="intervening_raw_signed_volume_sum",
        required_buckets=len(selected),
        actual_buckets=len(selected),
    )
    try:
        # The first anchor close is the baseline, so its signed delta is excluded.
        # Full-source prefix levels never participate in this comparison.
        with localcontext() as context:
            context.prec, context.rounding = 416, ROUND_HALF_EVEN
            delta = ZERO
            for prior, bar in zip(selected, selected[1:], strict=False):
                volume = _supported(bar.volume, exponent=64)
                delta += (
                    volume
                    if bar.close > prior.close
                    else -volume
                    if bar.close < prior.close
                    else ZERO
                )
        return _metric(
            base,
            delta,
            first=first,
            second=second,
            range_hash=digest([[b.ts_open, str(b.close), str(b.volume)] for b in selected]),
            known_at=snapshot.published_at,
        )
    except ValueError as exc:
        if str(exc) != "research_momentum_unsupported_precision":
            raise
        return ParticipationPairMetric(**base, status="unsupported_precision")


def _cvd(snapshot, data, first, second):
    a = snapshot.analysis
    name = "spot_cvd" if data.product == "SPOT" else "swap_cvd"
    required = second.index - first.index + 1
    rows = [row for row in data.buckets if first.open_ms <= row.open_ms <= second.open_ms]
    base = dict(
        name=name,
        unit="provider_USD_not_USDT",
        relation_to_price="same_market"
        if data.product == a.series.product
        else "cross_market_context",
        comparison_basis="intervening_raw_taker_delta_sum",
        required_buckets=required if a.series.timeframe == "4h" else None,
        actual_buckets=len(rows) if a.series.timeframe == "4h" else 0,
    )
    if a.series.timeframe != "4h":
        return ParticipationPairMetric(**base, status="not_native_timeframe")
    if len(rows) != required:
        return ParticipationPairMetric(**base, status="coverage_missing")
    interval = cvd_interval(data, first_open_ms=first.open_ms, second_open_ms=second.open_ms)
    if interval.status == "observed":
        return _metric(
            base,
            interval.delta,
            first=first,
            second=second,
            range_hash=digest([row.row_sha256 for row in rows]),
            known_at=max(snapshot.published_at, data.source.published_at),
        )
    return ParticipationPairMetric(**base, status=interval.status)


def _oi(snapshot, data, first, second):
    # OI is a stock: two endpoints remain comparable through a middle gap.
    # Keep that coverage explicit and never infer long/short direction from its change.
    a = snapshot.analysis
    rows = [row for row in data.buckets if first.open_ms <= row.open_ms <= second.open_ms]
    base = dict(
        unit=a.series.asset,
        relation_to_price="same_market" if a.series.product == "SWAP" else "cross_market_context",
        required_buckets=second.index - first.index + 1 if a.series.timeframe == "4h" else None,
        actual_buckets=len(rows) if a.series.timeframe == "4h" else 0,
    )
    if a.series.timeframe != "4h":
        return ParticipationPairOI(**base, status="not_native_timeframe")
    if not rows or rows[0].open_ms != first.open_ms or rows[-1].open_ms != second.open_ms:
        return ParticipationPairOI(**base, status="coverage_missing")
    try:
        before = _supported(rows[0].close, exponent=64)
        after = _supported(rows[-1].close, exponent=64)
        with localcontext() as context:
            context.prec, context.rounding = 416, ROUND_HALF_EVEN
            change = after - before
            percent = wire(change * Decimal(100) / before) if before else None
        return ParticipationPairOI(
            **base,
            status="endpoints_observed",
            first_quantity=before,
            second_quantity=after,
            change=wire(change),
            percent_change=percent,
            knowledge_floor_at=max(snapshot.published_at, data.source.published_at),
        )
    except ValueError as exc:
        if str(exc) != "research_momentum_unsupported_precision":
            raise
        return ParticipationPairOI(**base, status="unsupported_precision")


def comparison_frame(snapshot, history, spot, swap, oi, *, as_of, limit=12, expiry_bars=12):
    """Select all recent price pairs, including non-divergences, before source evaluation.

    Two-left/two-right pivots, ambiguous outside bars, intervening neckline and
    price lifecycle share the existing geometry. Future indicator extrema never
    replace these anchors. Source coverage affects a measure, not pair selection.
    """
    comparison_limits(limit, expiry_bars)
    as_of = ResearchHistory.aware_utc(as_of)
    a = snapshot.analysis
    if snapshot.published_at > as_of or any(
        data.asset != a.series.asset
        or data.source.published_at is not None
        and data.source.published_at > as_of
        for data in (spot, swap, oi)
    ):
        raise ValueError("participation_comparison_scope_or_clock_invalid")
    if (
        spot.product != "SPOT"
        or swap.product != "SWAP"
        or (spot.source.kind, swap.source.kind, oi.source.kind) != ("spot", "swap", "oi")
    ):
        raise ValueError("participation_comparison_source_kind_invalid")
    verified = momentum_frame(snapshot, history)
    base = {
        key: getattr(verified, key)
        for key in (
            "snapshot_id",
            "input_hash",
            "series",
            "source_available_at",
            "source_published_at",
            "first_open_ms",
            "event_time_ms",
            "closed_bars",
        )
    }
    base.update(history_document=snapshot.history_document, limit=limit, expiry_bars=expiry_bars)
    if verified.status != "ready":
        return ParticipationComparisonFrame(**base, status=verified.status)
    bars = [
        bar
        for bar in history.candles
        if verified.first_open_ms <= bar.ts_open < verified.event_time_ms
    ]
    try:
        for bar in bars:
            for value in (bar.open, bar.high, bar.low, bar.close):
                _supported(value, exponent=64)
        confirmed, candidates, ambiguous = _anchors(bars, a.series.duration_ms)
        paired = sorted(
            _pairs(confirmed, candidates, ambiguous), key=lambda pair: (pair[1].index, pair[1].role)
        )
        result = []
        for first, second, neckline in paired[-limit:]:
            result.append(
                ParticipationPricePair(
                    pair_id="research-participation-pair:"
                    + digest(
                        [
                            "participation-common-price-pairs-v1",
                            a.series.model_dump(mode="json"),
                            first.role,
                            first.open_ms,
                            second.open_ms,
                        ]
                    ),
                    first=first,
                    second=second,
                    neckline=neckline,
                    metrics=(
                        _obv(snapshot, bars, first, second),
                        _cvd(snapshot, spot, first, second),
                        _cvd(snapshot, swap, first, second),
                    ),
                    quantity_oi=_oi(snapshot, oi, first, second),
                    **_lifecycle(first, second, neckline, bars, a.series.duration_ms, expiry_bars),
                )
            )
        return ParticipationComparisonFrame(
            **base,
            status="ready",
            checked_pairs=len(paired),
            omitted_older_pairs=max(0, len(paired) - limit),
            ambiguous_anchor_count=len(ambiguous),
            pairs=tuple(result),
        )
    except ValueError as exc:
        if str(exc) != "research_momentum_unsupported_precision":
            raise
        return ParticipationComparisonFrame(**base, status="unsupported_precision")
