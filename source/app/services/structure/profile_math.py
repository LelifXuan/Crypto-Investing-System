"""Bounded OHLCV approximation, never actual traded volume at each price.

Bins share the same observed range. Each candle's quantity is distributed in
proportion to its overlap with those bins. Fractions keep conservation, ties,
and unit changes exact; monetary outputs are decimal strings, never floats.
"""

from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation, localcontext
from fractions import Fraction

PROFILE_FORMULA_VERSION = "ohlcv-uniform-grid-v2"
MAX_PROFILE_BINS = 512
PROFILE_PRECISION = 128
APPROXIMATION_NOTE = (
    "按 K 线高低区间均匀分配成交量的近似轮廓，并非逐价真实成交；价区位置不等于突破确认。"
)


def _decimal(value) -> Decimal:
    number = value if isinstance(value, Decimal) else Decimal(str(value))
    if not number.is_finite():
        raise ValueError("nonfinite")
    if number and (abs(number.adjusted()) > 128 or len(number.as_tuple().digits) > 100):
        raise OverflowError("unsupported_precision")
    return number


def decimal_text(value: Fraction | Decimal) -> str:
    with localcontext() as ctx:
        ctx.prec = PROFILE_PRECISION
        ctx.rounding = ROUND_HALF_EVEN
        number = (
            Decimal(value.numerator) / Decimal(value.denominator)
            if isinstance(value, Fraction)
            else +value
        )
        return (
            format(number, "f").rstrip("0").rstrip(".")
            if "." in format(number, "f")
            else format(number, "f")
        )


def _quantity_text(value: Fraction) -> str:
    # Finite decimal input quantities can span both supported exponent limits.
    # 512 digits covers their exact sum; price/ratio rounding must not discard
    # a tiny genuine quantity beside a large one in these diagnostic totals.
    with localcontext() as ctx:
        ctx.prec = 512
        ctx.rounding = ROUND_HALF_EVEN
        number = Decimal(value.numerator) / Decimal(value.denominator)
        text = format(number, "f")
        return text.rstrip("0").rstrip(".") if "." in text else text


def _continuous_value_area(buckets: dict, poc_key: int, target_volume) -> set[int]:
    """Expand through empty bins too; the selected price interval is contiguous.

    Ties choose the higher adjacent bin. Missing bins between known endpoints
    have zero volume. Bounds are explicit so sparse input cannot create an
    unbounded loop. The approximation never has more than MAX_PROFILE_BINS.
    """
    if not buckets or poc_key not in buckets:
        return set()
    lower, upper = min(buckets), max(buckets)
    if upper - lower + 1 > MAX_PROFILE_BINS:
        raise ValueError("unbounded_profile_grid")
    left = right = poc_key
    covered = buckets[poc_key]
    while covered < target_volume and (left > lower or right < upper):
        left_volume = buckets.get(left - 1, 0) if left > lower else -1
        right_volume = buckets.get(right + 1, 0) if right < upper else -1
        if right_volume >= left_volume:
            right += 1
            covered += buckets.get(right, 0)
        else:
            left -= 1
            covered += buckets.get(left, 0)
    return set(range(left, right + 1))


def _unavailable(status: str, reason: str) -> dict:
    return {
        "availability": status,
        "formula_version": PROFILE_FORMULA_VERSION,
        "approximation": APPROXIMATION_NOTE,
        "poc": None,
        "vah": None,
        "val": None,
        "direction_score": 0.0,
        "balance_score": None,
        "bucket_count": 0,
        "bucket_quality": 0.0,
        "structure_strength": 0.0,
        "imbalance": None,
        "freshness": 0.0,
        "structure_type": None,
        "display_name": "成交量轮廓待确认",
        "event_key": None,
        "positive_volume_candles": 0,
        "reasons": [reason, APPROXIMATION_NOTE],
    }


def build_profile(candles: list, *, timeframe: str = "1h", tick_size=None, bucket_bps=5) -> dict:
    if len(candles) < 2:
        return _unavailable("insufficient_sample", "成交量轮廓样本不足。")
    lookback = {"1h": 168, "4h": 120, "1d": 90, "1w": 52, "30d": 52}.get(timeframe, 168)
    sample = candles[-lookback:]
    try:
        rows = [
            tuple(
                Fraction(_decimal(getattr(c, key)))
                for key in ("open", "high", "low", "close", "volume")
            )
            for c in sample
        ]
        bps = Fraction(_decimal(bucket_bps))
        tick = Fraction(_decimal(tick_size)) if tick_size is not None else Fraction(0)
        if bps <= 0 or tick < 0:
            raise ValueError("invalid_grid_parameters")
        if any(
            min(open_, high_, low_, close_) <= 0
            or low_ > min(open_, close_)
            or high_ < max(open_, close_)
            or volume_ < 0
            for open_, high_, low_, close_, volume_ in rows
        ):
            raise ValueError("invalid_ohlcv")
    except OverflowError:
        return _unavailable("unsupported_precision", "当前价格或数量精度超出轮廓支持范围。")
    except (ValueError, TypeError, AttributeError, InvalidOperation):
        return _unavailable("invalid_input", "价格区间或成交量不可核验，轮廓待确认。")
    positive = [row for row in rows if row[4] > 0]
    if not positive:
        return _unavailable("no_volume", "观察窗口没有正成交量，不生成有效价区。")
    low, high = min(row[2] for row in positive), max(row[1] for row in positive)
    span = high - low
    if span == 0:
        return _unavailable("degenerate_range", "有成交量但价格区间退化，不生成有效价区。")
    reference = sum(row[3] for row in positive) / len(positive)
    requested_step = max(tick, reference * bps / 10000)
    ratio = span / requested_step
    count = min(MAX_PROFILE_BINS, max(1, -(-ratio.numerator // ratio.denominator)))
    step = span / count
    edges = [low + step * i for i in range(count + 1)]
    buckets = {i: Fraction(0) for i in range(count)}
    early, late = dict(buckets), dict(buckets)
    midpoint = len(rows) // 2
    for idx, (_, candle_high, candle_low, close, volume) in enumerate(rows):
        if volume == 0:
            continue
        half = early if idx < midpoint else late
        if candle_high == candle_low:
            key = min(count - 1, max(0, int((close - low) // step)))
            buckets[key] += volume
            half[key] += volume
            continue
        start = min(count - 1, max(0, int((candle_low - low) // step)))
        end = min(count - 1, max(0, int((candle_high - low) // step)))
        for key in range(start, end + 1):
            overlap = min(candle_high, edges[key + 1]) - max(candle_low, edges[key])
            if overlap <= 0:
                continue
            share = volume * overlap / (candle_high - candle_low)
            buckets[key] += share
            half[key] += share
    total = sum(row[4] for row in positive)
    assert sum(buckets.values()) == total  # Exact conservation, including edge bins.
    poc_key = max(buckets, key=lambda key: buckets[key])  # Stable lower-price tie.
    poc_tie_count = sum(value == buckets[poc_key] for value in buckets.values())
    selected = _continuous_value_area(buckets, poc_key, total * Fraction(7, 10))
    poc = (edges[poc_key] + edges[poc_key + 1]) / 2
    val, vah = edges[min(selected)], edges[max(selected) + 1]
    prior_poc = _half_poc(early, edges)
    later_poc = _half_poc(late, edges)
    shift = (
        float(max(Fraction(-1), min(Fraction(1), (later_poc - prior_poc) / (step * 3))))
        if prior_poc is not None and later_poc is not None
        else None
    )
    latest = rows[-1][3]
    score, event, label, reasons = _state(latest, val, vah, poc, shift)
    if poc_tie_count > 1:
        score, event, label = 0.0, "ambiguous_poc", "近似价区（密集区并列）"
        reasons[0] = "成交密集区存在并列，暂不据此判断多空；图上仅显示近似价区。"
    balance = float(max(Fraction(0), min(Fraction(1), 1 - abs(latest - poc) / (vah - val))))
    covered = sum(buckets[key] for key in selected)
    return {
        "availability": "ready",
        "formula_version": PROFILE_FORMULA_VERSION,
        "approximation": APPROXIMATION_NOTE,
        "poc": decimal_text(poc),
        "vah": decimal_text(vah),
        "val": decimal_text(val),
        "direction_score": score,
        "balance_score": balance,
        "bucket_count": count,
        "positive_bucket_count": sum(v > 0 for v in buckets.values()),
        "bucket_quality": min(sum(v > 0 for v in buckets.values()) / 8, 1.0),
        "structure_strength": min(abs(score) + abs(shift or 0) * 0.5, 1.0),
        "imbalance": abs(shift) if shift is not None else None,
        "freshness": 0.9,
        "structure_type": "value_area_location",
        "display_name": label,
        "event_key": event,
        "positive_volume_candles": len(positive),
        "volume_unit": "native_candle_quantity",
        "total_volume": _quantity_text(total),
        "allocated_volume": _quantity_text(sum(buckets.values())),
        "value_area_coverage": decimal_text(covered / total),
        "value_area_target": "0.7",
        "grid_min": decimal_text(low),
        "grid_max": decimal_text(high),
        "grid_step": decimal_text(step),
        "poc_key": poc_key,
        "poc_tie_count": poc_tie_count,
        "poc_selection": "lowest_price_on_equal_volume",
        "direction_available": poc_tie_count == 1,
        "value_area_first_key": min(selected),
        "value_area_last_key": max(selected),
        "early_poc": decimal_text(prior_poc) if prior_poc is not None else None,
        "late_poc": decimal_text(later_poc) if later_poc is not None else None,
        "poc_shift": shift,
        "sample_count": len(sample),
        "window_start": sample[0].ts_open.isoformat(),
        "window_end": sample[-1].ts_open.isoformat(),
        "reasons": [*reasons, APPROXIMATION_NOTE],
    }


def _half_poc(buckets: dict, edges: list) -> Fraction | None:
    if not any(buckets.values()):
        return None
    key = max(buckets, key=lambda key: buckets[key])
    if sum(value == buckets[key] for value in buckets.values()) > 1:
        return None
    return (edges[key] + edges[key + 1]) / 2


def _state(close, val, vah, poc, shift) -> tuple:
    movement = (
        "前后半窗近似 POC 变化暂不可比。"
        if shift is None
        else "前后半窗近似 POC 上移。"
        if shift > 0.02
        else "前后半窗近似 POC 下移。"
        if shift < -0.02
        else "前后半窗近似 POC 未明显迁移。"
    )
    if close > vah:
        return (
            0.55 + max(shift or 0, 0) * 0.2,
            "close_above_vah",
            "近似价值区上方",
            ["收盘位于近似 VAH 上方，尚不能据此确认突破或价值接受。", movement],
        )
    if close < val:
        return (
            -0.55 + min(shift or 0, 0) * 0.2,
            "close_below_val",
            "近似价值区下方",
            ["收盘位于近似 VAL 下方，尚不能据此确认跌破或价值接受。", movement],
        )
    if close == poc:
        return (
            0.0,
            "close_at_poc",
            "近似成交密集中心",
            ["收盘位于近似 POC，不由相等关系生成多空偏向。", movement],
        )
    if close > poc:
        return (
            0.24 + max(shift or 0, 0) * 0.18,
            "close_inside_upper",
            "近似价值区上半部",
            ["收盘在近似价值区上半部，仅描述价格位置。", movement],
        )
    return (
        -0.24 + min(shift or 0, 0) * 0.18,
        "close_inside_lower",
        "近似价值区下半部",
        ["收盘在近似价值区下半部，仅描述价格位置。", movement],
    )
