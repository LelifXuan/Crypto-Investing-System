"""Causal prefix features, calculated once per contiguous archived segment.

Knowledge and publication clocks are deliberately absent from these arithmetic
objects. The diagnostic adapter retains actual clocks without backdating them.
"""

import hashlib
import json
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, localcontext

from app.schemas.research_diagnostic import DiagnosticFeature, DiagnosticFormation
from app.schemas.research_price import PRICE_EMA_PROFILES, TREND_EMA_PROFILES
from app.services.research_compression import _CompressionSeries
from app.services.research_price import FORMULA_VERSION


@dataclass(frozen=True, slots=True)
class PrefixPoint:
    count: int
    prefix_hash: str
    first_open_ms: int
    close_ms: int
    lower: Decimal
    upper: Decimal
    atr: Decimal | None
    alignment: str
    range_width: DiagnosticFeature
    mean_relative_tr: DiagnosticFeature
    quote_volume_ratio: Decimal | None
    volume_reference_status: str
    volume_reference_blocks: int

    def formation(self, primary_alignment, filters):
        states = []
        for feature, ceiling in (
            (self.range_width, filters.range_midrank_max),
            (self.mean_relative_tr, filters.true_range_midrank_max),
        ):
            states.append(None if feature.reference_status != "ready" else feature.rank <= ceiling)
        states.append(
            None
            if self.volume_reference_status != "ready"
            else self.quote_volume_ratio >= filters.quote_volume_equal_window_ratio_min
        )
        return DiagnosticFormation(
            prefix_hash=self.prefix_hash,
            first_open_ms=self.first_open_ms,
            decision_close_ms=self.close_ms,
            lower=self.lower,
            upper=self.upper,
            atr=self.atr,
            trigger_alignment=self.alignment,
            primary_alignment=primary_alignment,
            range_width=self.range_width,
            mean_relative_tr=self.mean_relative_tr,
            quote_volume_ratio=self.quote_volume_ratio,
            volume_reference_status=self.volume_reference_status,
            volume_reference_blocks=self.volume_reference_blocks,
            compression_eligibility="unknown"
            if None in states
            else "eligible"
            if all(states)
            else "ineligible",
        )


def _alignment(values, count, trend_periods):
    """Combine the mature EMA and VEGAS arrangements for this diagnostic profile.

    Seed sensitivity and current price position do not become extra votes.
    """
    if count < 676:
        return "unavailable"
    a, b, c = (values[p] for p in trend_periods)
    ema = "bullish_alignment" if a > b > c else "bearish_alignment" if a < b < c else "mixed"
    fast_low, fast_high = min(values[144], values[169]), max(values[144], values[169])
    slow_low, slow_high = min(values[576], values[676]), max(values[576], values[676])
    vegas = (
        "bullish_alignment"
        if values[12] > fast_high and fast_low > slow_high
        else ("bearish_alignment" if values[12] < fast_low and fast_high < slow_low else "mixed")
    )
    return ema if ema == vegas else "mixed" if "mixed" in {ema, vegas} else "conflict"


def _ema_points(rows, formula_version=FORMULA_VERSION):
    # Historical diagnostics applied the v2 arrangement to both v1 and v2 archives.
    profile = "crypto-price-v2" if formula_version == "crypto-price-v1" else formula_version
    periods = PRICE_EMA_PROFILES[profile]
    trend_periods = TREND_EMA_PROFILES[profile]
    values, results = {}, []
    with localcontext() as context:
        context.prec = 34
        alpha = {p: Decimal(2) / (p + 1) for p in periods}
        for i, row in enumerate(rows):
            for p in periods:
                if not i:
                    values[p] = row.close
                else:
                    values[p] += alpha[p] * (row.close - values[p])
            results.append(_alignment(values, i + 1, trend_periods))
    return results


def _original_atr(rows):
    # crypto-price-v2's ATR has the original Decimal28 arithmetic. It is not
    # replaced with the higher-precision compression diagnostic's NATR series.
    atr, ranges, result = None, [], []
    with localcontext() as context:
        context.prec = 28
        for i, row in enumerate(rows):
            if i:
                ranges.append(
                    max(
                        row.high - row.low,
                        abs(row.high - rows[i - 1].close),
                        abs(row.low - rows[i - 1].close),
                    )
                )
            if i == 14:
                atr = sum(ranges) / 14
            elif i > 14:
                atr = (atr * 13 + ranges[-1]) / 14
            result.append(atr)
    return result


def _compression_feature(compression, index, name):
    reference = compression.ranks[name][index][0]
    return DiagnosticFeature(
        value=compression.values[name][index],
        rank=reference.get("midrank"),
        reference_status=reference["status"],
        reference_actual=reference["actual"],
        reference_expected=reference["expected"],
    )


def prefix_features(source, window_days):
    history = source.history
    rows = [row for row in history.candles if row.closed]
    # A gap restarts every equal-spaced indicator and its reference coverage.
    segments = []
    for row in rows:
        if not segments or row.ts_open != segments[-1][-1].ts_open + history.series.duration_ms:
            segments.append([])
        segments[-1].append(row)
    points = {}
    with localcontext() as context:
        context.prec, context.rounding = 64, ROUND_HALF_EVEN
        for segment in segments:
            for row in segment:
                for value in (row.open, row.high, row.low, row.close, row.volume, row.quote_volume):
                    _, digits, exponent = value.as_tuple()
                    while len(digits) > 1 and digits[-1] == 0:
                        digits, exponent = digits[:-1], exponent + 1
                    if len(digits) > 64 or abs(exponent) > 64:
                        raise ValueError("diagnostic_source_precision_unsupported")
            compression = _CompressionSeries(segment, history.series, window_days)
            alignments, atrs = (
                _ema_points(segment, source.price_formula_version),
                _original_atr(segment),
            )
            digest = hashlib.sha256(
                json.dumps(
                    {
                        "series": history.series.model_dump(),
                        "version": "diagnostic-price-prefix-v2"
                        if source.price_formula_version == "crypto-price-v3"
                        else "diagnostic-price-prefix-v1",
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            )
            for i, row in enumerate(segment):
                digest.update(
                    json.dumps(
                        row.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
                    ).encode()
                    + b"\n"
                )
                sample = segment[max(0, i - compression.n + 1) : i + 1]

                volume = compression.baseline(i, "quote_volume", window_days)
                stamp = row.ts_open + history.series.duration_ms
                points[stamp] = PrefixPoint(
                    count=i + 1,
                    prefix_hash=digest.hexdigest(),
                    first_open_ms=segment[0].ts_open,
                    close_ms=stamp,
                    lower=min(v.low for v in sample),
                    upper=max(v.high for v in sample),
                    atr=atrs[i],
                    alignment=alignments[i],
                    range_width=_compression_feature(compression, i, "range_width"),
                    mean_relative_tr=_compression_feature(compression, i, "mean_relative_tr"),
                    quote_volume_ratio=volume["ratio"],
                    volume_reference_status=volume["status"],
                    volume_reference_blocks=volume["actual_blocks"],
                )
    return points
