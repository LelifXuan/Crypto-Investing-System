"""Causal Decimal diagnostics on a bounded, publication-bound OHLCV segment.

Log returns are computed once. Rolling ranks use ordered multisets, never a
quadratic all-prefix backtest. No formula here predicts direction or permission.
"""

import hashlib
import json
from bisect import bisect_left, bisect_right, insort
from collections import deque
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from statistics import median

from app.schemas.research import ResearchHistory
from app.schemas.research_compression import FEATURES, ResearchCompressionFrame

DAY = 86400000
ZERO = Decimal(0)
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _epoch_ms(value):
    return (value - EPOCH) // timedelta(milliseconds=1)


def _bars(snapshot, history, as_of):
    """Bind all OHLCV, not just closes. Extra rows cannot enter the root segment."""
    a = snapshot.analysis
    if (
        history.series != a.series
        or history.source_url != a.source_url
        or history.received_at != a.available_at
    ):
        raise ValueError("research_compression_history_identity_invalid")
    if a.formula_version not in {"crypto-price-v2", "crypto-price-v3"}:
        raise ValueError("research_compression_profile_unsupported")
    if max(snapshot.published_at, a.available_at, a.calculated_at) > as_of:
        raise ValueError("research_compression_price_not_known")
    rows = [b for b in history.candles if a.first_open_ms <= b.ts_open <= a.last_open_ms]
    if (
        not 1 <= len(rows) <= 5000
        or len(rows) != a.closed_bars
        or rows[-1].close != a.close
        or rows[-1].ts_open + a.series.duration_ms != a.event_time_ms
        or a.event_time_ms > _epoch_ms(as_of)
        or any(
            not b.closed or b.ts_open != a.first_open_ms + i * a.series.duration_ms
            for i, b in enumerate(rows)
        )
    ):
        raise ValueError("research_compression_history_segment_invalid")
    identity = dict(
        series=history.series.model_dump(),
        formula_version=a.formula_version,
        candles=[b.model_dump(mode="json") for b in rows],
    )
    if (
        hashlib.sha256(
            json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        != a.input_hash
    ):
        raise ValueError("research_compression_history_identity_invalid")
    for b in rows:
        for value in (b.open, b.high, b.low, b.close, b.volume, b.quote_volume):
            sign, digits, exponent = value.as_tuple()
            while len(digits) > 1 and digits[-1] == 0:
                digits, exponent = digits[:-1], exponent + 1
            if len(digits) > 64 or abs(exponent) > 64:
                raise ValueError("research_compression_precision_unsupported")
    return rows


def _rank_series(values, closes, duration):
    with localcontext() as ctx:
        ctx.prec, ctx.rounding = 64, ROUND_HALF_EVEN
        return _rank_series_exact(values, closes, duration)


def _rank_series_exact(values, closes, duration):
    """For point t use [t-365d,t), with feature-specific valid counts and ties.

    Only full 365-day coverage can start a descriptive P20 run. Partial ranks
    remain visible with coverage; a run touching unknown earlier ranks is marked
    left-censored. Runs are observations, not an expansion hazard estimate.
    """
    expected = 365 * DAY // duration
    ordered, queue, results = [], deque(), []
    run, run_start, censored, previous_ready = 0, None, False, False
    for i, value in enumerate(values):
        if i and values[i - 1] is not None:
            prior = values[i - 1]
            queue.append((closes[i - 1], prior))
            insort(ordered, prior)
        while queue and queue[0][0] < closes[i] - 365 * DAY:
            _, old = queue.popleft()
            ordered.pop(bisect_left(ordered, old))
        actual = len(ordered)
        status = (
            "current_unavailable"
            if value is None
            else "no_reference"
            if not actual
            else "ready"
            if actual == expected
            else "partial_reference"
        )
        rank = dict(
            status=status,
            expected=expected,
            actual=actual,
            first_close_ms=queue[0][0] if queue else None,
            last_close_ms=queue[-1][0] if queue else None,
        )
        if value is not None and actual:
            below = bisect_left(ordered, value)
            ties = bisect_right(ordered, value) - below
            rank.update(
                below=below, ties=ties, midrank=(Decimal(below) + Decimal(ties) / 2) / actual
            )
        if status == "ready" and rank["midrank"] <= Decimal("0.2"):
            if not run:
                run_start, censored = closes[i], not previous_ready
            run += 1
        else:
            run, run_start, censored = 0, None, False
        results.append((rank, dict(bars=run, start_close_ms=run_start, left_censored=censored)))
        previous_ready = status == "ready"
    return results


class _CompressionSeries:
    def __init__(self, rows, series, window_days):
        self.rows, self.series = rows, series
        self.n = window_days * DAY // series.duration_ms
        self.values = {name: [] for name in FEATURES}
        closes = [b.close for b in rows]
        squared, ranges, changes = [None], [None], [None]
        for previous, row in zip(rows, rows[1:], strict=False):
            squared.append((row.close / previous.close).ln() ** 2)
            ranges.append(
                max(
                    row.high - row.low,
                    abs(row.high - previous.close),
                    abs(row.low - previous.close),
                )
            )
            changes.append(abs(row.close - previous.close))
        atr = None
        for i, row in enumerate(rows):
            sample = rows[max(0, i - self.n + 1) : i + 1]
            ready = i >= self.n
            base = closes[i - self.n] if ready else None
            start = i - self.n + 1
            main = dict(range_width=None, rv=None, mean_relative_tr=None, path_efficiency=None)
            if ready:
                path = sum(changes[start : i + 1], ZERO)
                main = dict(
                    range_width=(max(b.high for b in sample) - min(b.low for b in sample)) / base,
                    rv=(sum(squared[start : i + 1], ZERO) * Decimal(365) / window_days).sqrt(),
                    mean_relative_tr=sum(ranges[start : i + 1], ZERO) / self.n / base,
                    path_efficiency=abs(row.close - base) / path if path else None,
                )
            if i == 14:
                atr = sum(ranges[1:15], ZERO) / 14
            elif i > 14:
                atr = (atr * 13 + ranges[i]) / 14
            bbw = None
            if i >= 19:
                # Centered population variance preserves tiny spreads near a
                # large price, unlike subtracting two large squared moments.
                band = closes[i - 19 : i + 1]
                mean = sum(band, ZERO) / 20
                variance = sum(((v - mean) ** 2 for v in band), ZERO) / 20
                bbw = 4 * variance.sqrt() / mean
            point = dict(
                **main,
                natr14=atr / row.close if atr is not None else None,
                bbw20=bbw,
                volume=sum((b.volume for b in sample), ZERO) if len(sample) == self.n else None,
                quote_volume=sum((b.quote_volume for b in sample), ZERO)
                if len(sample) == self.n
                else None,
            )
            for name, value in point.items():
                self.values[name].append(value)
        ends = [b.ts_open + series.duration_ms for b in rows]
        self.ranks = {
            name: _rank_series(values, ends, series.duration_ms)
            for name, values in self.values.items()
        }

    def unit(self, name):
        if name == "volume":
            return self.series.asset if self.series.product == "SPOT" else "contracts"
        return (
            self.series.quote
            if name == "quote_volume"
            else "annualized_fraction_365d"
            if name == "rv"
            else "fraction"
        )

    def baseline(self, i, name, days):
        # Anchor the 365-day budget at the CURRENT WINDOW START. Thus 26 full
        # previous 14-day blocks require 378 days including the current window.
        expected, samples, ends = 365 // days, [], []
        for block in range(1, expected + 1):
            end = i - block * self.n
            if end < self.n - 1:
                break
            samples.append(self.values[name][end])
            ends.append(self.rows[end].ts_open + self.series.duration_ms)
        center = median(samples) if samples else None
        current = self.values[name][i]
        status = (
            "current_unavailable"
            if current is None
            else "no_reference"
            if not samples
            else "zero_baseline"
            if center == 0
            else "ready"
            if len(samples) == expected
            else "partial_reference"
        )
        return dict(
            name=name,
            unit=self.unit(name),
            expected_blocks=expected,
            actual_blocks=len(samples),
            first_open_ms=min(ends) - self.n * self.series.duration_ms if ends else None,
            last_close_ms=max(ends) if ends else None,
            current_total=current,
            median_total=center,
            ratio=current / center
            if current is not None and center is not None and center > 0
            else None,
            status=status,
        )

    def frame(self, snapshot, as_of, window_days, end):
        a, duration = snapshot.analysis, self.series.duration_ms
        if type(end) is not int or end % duration or not a.first_open_ms < end <= a.event_time_ms:
            raise ValueError("research_compression_cutoff_outside_segment")
        i = (end - a.first_open_ms) // duration - 1
        sample = self.rows[max(0, i - self.n + 1) : i + 1]
        features = []
        for name in FEATURES:
            value = self.values[name][i]
            rank, run = self.ranks[name][i]
            run = (
                dict(status="ready", **run)
                if rank["status"] == "ready"
                else dict(status="reference_unavailable")
            )
            features.append(
                dict(
                    name=name,
                    family="volume" if name in {"volume", "quote_volume"} else "price",
                    unit=self.unit(name),
                    window_bars=14 if name == "natr14" else 20 if name == "bbw20" else self.n,
                    status="ready"
                    if value is not None
                    else "zero_denominator"
                    if name == "path_efficiency" and i >= self.n
                    else "insufficient_window",
                    value=value,
                    reference=rank,
                    low_run=run
                    if name not in {"volume", "quote_volume", "path_efficiency"}
                    else None,
                )
            )
        return ResearchCompressionFrame(
            snapshot_id=snapshot.snapshot_id,
            input_hash=a.input_hash,
            history_document=snapshot.history_document,
            series=self.series,
            as_of=as_of,
            source_available_at=a.available_at,
            source_published_at=snapshot.published_at,
            canonical_first_open_ms=a.first_open_ms,
            source_close_ms=a.event_time_ms,
            end_close_ms=end,
            source_had_gaps=bool(a.gaps),
            window_days=window_days,
            required_bars=self.n,
            actual_bars=len(sample),
            before_window_close=self.rows[i - self.n].close if i >= self.n else None,
            high=max(b.high for b in sample),
            low=min(b.low for b in sample),
            last_close=self.rows[i].close,
            natr_seed_bars=i + 1,
            natr_seed_weight=(Decimal(13) / 14) ** (i - 14) if i >= 14 else None,
            features=features,
            volume_baselines=[
                self.baseline(i, name, window_days) for name in ("volume", "quote_volume")
            ],
        )


def compression_frames(snapshot, history, *, as_of, window_days=14, end_close_ms=None):
    """One bound calculation serves native and optional same-clock projections.

    `end_close_ms` is a tuple of explicit observation closes. Reference values at
    each close depend only on its prefix even when a later archive is available.
    Those prefixes are not promoted into historical first-known publications.
    """
    if type(window_days) is not int or window_days not in (7, 14, 28):
        raise ValueError("research_compression_window_invalid")
    as_of = ResearchHistory.aware_utc(as_of)
    rows = _bars(snapshot, history, as_of)
    with localcontext() as ctx:
        ctx.prec, ctx.rounding = 64, ROUND_HALF_EVEN
        computed = _CompressionSeries(rows, history.series, window_days)
        ends = end_close_ms if end_close_ms is not None else (snapshot.analysis.event_time_ms,)
        if not isinstance(ends, tuple) or not 1 <= len(ends) <= 2:
            raise ValueError("research_compression_projection_count_invalid")
        return tuple(computed.frame(snapshot, as_of, window_days, end) for end in ends)


def compression_frame(snapshot, history, *, as_of, window_days=14, end_close_ms=None):
    return compression_frames(
        snapshot,
        history,
        as_of=as_of,
        window_days=window_days,
        end_close_ms=None if end_close_ms is None else (end_close_ms,),
    )[0]
