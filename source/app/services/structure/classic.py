# ruff: noqa: E501

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from math import isfinite
from typing import Any
from uuid import uuid4

from .common import (
    DetectionBundle,
    Pivot,
    ScoreBundle,
    StructureActiveItem,
    StructureGeometry,
    build_structure_id,
    clamp,
    to_decimal,
    to_float,
)
from .contraction import contraction_windows

UTC = timezone.utc
CLASSIC_PATTERN_CONTRACT_VERSION = "classic-pattern-region-v2"
MAX_SECONDARY_CLASSIC_PATTERNS = 3
MIN_TOTAL_TOUCHES = 4
PRIMARY_FILL_ALPHA = 0.12
CANDIDATE_FILL_ALPHA = 0.05
INVALIDATED_FILL_ALPHA = 0.03
PRIMARY_BOUNDARY_ALPHA = 0.85
CANDIDATE_BOUNDARY_ALPHA = 0.35
INVALIDATED_BOUNDARY_ALPHA = 0.18
MIN_SPAN_BARS = 20
MIN_CLASSIC_CANDLES = 40
MAX_SPAN_RATIO_OF_WINDOW = 0.72
MAX_VERTICAL_RANGE_PCT = 0.35
RECENT_TOUCH_MAX_AGE_BARS = 20
BREAKOUT_MAX_AGE_BARS = 20
MIN_RENDER_SCORE = 0.48


class ClassicScorer:
    def detect(
        self,
        instrument_id: str,
        timeframe: str,
        candles: list,
        pivots: list[Pivot],
        *,
        contraction_pivots=None,
    ) -> DetectionBundle:
        last = candles[-1] if candles else None
        stored_timeframe = getattr(last, "timeframe", None)
        scoped = (
            getattr(last, "instrument_id", None) == instrument_id
            and (stored_timeframe == timeframe or {stored_timeframe, timeframe} == {"1M", "30d"})
            and bool((getattr(last, "source", None) or "").strip())
        )
        candidates = detect_classic_patterns(
            candles,
            pivots,
            max_candidates=4,
            legacy_reversals=False,
            contraction_timeframe=timeframe if scoped else None,
            contraction_pivots=contraction_pivots,
        )
        if not candidates:
            return DetectionBundle(
                score=ScoreBundle(
                    system="classic",
                    direction="neutral",
                    direction_score=0.0,
                    confidence=0.30,
                    quality=0.45,
                    freshness=0.70,
                    evidence_count=0,
                    top_reasons=["经典图形模块暂未识别到高质量确认形态。"],
                    conflict_flags=[],
                    metadata={
                        "regime_hint": "transition",
                        "candidate_weight": 0.0,
                        "candidate_count": 0,
                    },
                )
            )

        best = candidates[0]
        classic_patterns_payload = build_classic_patterns_payload(
            instrument_id, timeframe, candles, candidates
        )
        score = ScoreBundle(
            system="classic",
            direction=best["bias"],
            direction_score=best["direction_score"],
            confidence=best["confidence"],
            quality=best["quality"],
            freshness=0.88,
            evidence_count=len(best.get("points", [])),
            top_reasons=best.get("reasons", []),
            conflict_flags=["candidate_only"] if best["status"] != "confirmed" else [],
            metadata={
                "regime_hint": "transition",
                "candidate_count": len(candidates),
                "candidate_types": [c["pattern_type"] for c in candidates],
                "classic_patterns": classic_patterns_payload,
            },
        )

        all_geo: list[StructureGeometry] = []
        for c in candidates:
            for g in c.get("geometry", []):
                all_geo.append(_make_structure_geometry(instrument_id, timeframe, g, c))

        items = [_make_active_item(instrument_id, timeframe, c) for c in candidates[:3]]

        return DetectionBundle(
            score=score, active_items=items, geometry=all_geo, events=[], alerts=[]
        )


def linear_fit(points: list[Pivot]) -> tuple[float, float, float]:
    n = len(points)
    if n < 2:
        return 0.0, 0.0, 0.0
    xs = [float(p.index) for p in points]
    ys = [p.price for p in points]
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    num = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys, strict=True))
    den = sum((x - mean_x) ** 2 for x in xs)
    slope = num / den if den != 0 else 0.0
    intercept = mean_y - slope * mean_x
    errors = [
        abs(y - (slope * x + intercept)) / (abs(y) or 1.0) for x, y in zip(xs, ys, strict=True)
    ]
    mean_error = sum(errors) / n
    return slope, intercept, mean_error


def detect_classic_patterns(
    candles: list,
    pivots: list[Pivot],
    *,
    max_candidates: int = 4,
    multiscale_channels: bool = True,
    legacy_reversals: bool = True,
    contraction_timeframe: str | None = None,
    contraction_pivots: list[Pivot] | None = None,
) -> list[dict]:
    if len(candles) < MIN_CLASSIC_CANDLES:
        return []
    if any(
        not isfinite(to_float(getattr(candle, key, None)))
        or to_float(getattr(candle, key, None)) <= 0
        for candle in candles
        for key in ("high", "low", "close")
    ):
        return []
    highs = [p for p in pivots if p.kind == "high"]
    lows = [p for p in pivots if p.kind == "low"]
    detectors = [
        lambda: detect_rectangles(candles, highs, lows),
        lambda: detect_triangles(candles, highs, lows),
        lambda: detect_wedges(candles, highs, lows),
        lambda: (
            detect_channels(candles, highs, lows)
            if multiscale_channels
            else _detect_channel_fit(candles, highs, lows)
        ),
    ]
    if legacy_reversals:
        # Frozen research readers still reproduce the original three-pivot model.
        detectors.append(lambda: detect_double_top_bottom(candles, highs, lows))
    all_candidates: list[dict] = []
    if len(highs) >= 4 and len(lows) >= 4:
        for fn in detectors:
            all_candidates.extend(fn())
    if contraction_timeframe:
        pivots_for_legs = pivots if contraction_pivots is None else contraction_pivots
        # Try the finest confirmed swing scale first. At that scale the longest
        # supported suffix wins; a wider filter should not absorb the prior trend.
        for hs, ls, evidence in contraction_windows(
            candles, pivots_for_legs, contraction_timeframe
        ):
            fitted = _fit_triangle(candles, hs, ls, evidence)
            if fitted and _classic_quality_gate(candles, fitted[0])["renderable"]:
                all_candidates = [
                    c
                    for c in all_candidates
                    if c["pattern_type"] != "symmetrical_triangle" or c["status"] == "confirmed"
                ]
                all_candidates.append(fitted[0])
                break

    all_candidates.sort(
        key=lambda x: (
            x["status"] == "confirmed",
            bool(x.get("contraction")),
            # Prefer rectangle/box patterns over channels when both exist
            "rectangle" in (x.get("pattern_type") or ""),
            x["confidence"] * 0.6 + x["quality"] * 0.4,
        ),
        reverse=True,
    )
    result = all_candidates[:max_candidates]
    if result:
        result[0]["display_role"] = "primary"
        _apply_display_role(result[0], "primary")
        for c in result[1:]:
            c["display_role"] = "candidate"
            _apply_display_role(c, "candidate")
    return result


def _make_region_geometry(
    pattern_type,
    status,
    x1,
    y1,
    x2,
    y2,
    x3,
    y3,
    x4,
    y4,
    left_pivot,
    right_pivot,
    candles,
    confidence,
):
    base_ts = candles[0].ts_open if candles else datetime.now(timezone.utc)
    interval = _infer_candle_delta(candles)

    def ts_for(idx):
        if 0 <= idx < len(candles):
            return candles[idx].ts_open.isoformat()
        return (base_ts + interval * idx).isoformat()

    fill_map = {
        "rectangle_range": "patternNeutral",
        "rectangle_breakout": "patternBullish",
        "rectangle_breakdown": "patternBearish",
        "ascending_triangle": "patternBullish",
        "descending_triangle": "patternBearish",
        "symmetrical_triangle": "patternMixed",
        "rising_wedge": "patternBearish",
        "falling_wedge": "patternBullish",
    }
    fill_token = fill_map.get(pattern_type, "patternNeutral")
    points_json = [
        {"index": x1, "time": ts_for(x1), "price": y1},
        {"index": x2, "time": ts_for(x2), "price": y2},
        {"index": x3, "time": ts_for(x3), "price": y3},
        {"index": x4, "time": ts_for(x4), "price": y4},
    ]
    return {
        "system": "classic",
        "kind": "region",
        "status": status,
        "points": points_json,
        "labels": [pattern_type],
        "meta_json": {
            "pattern_type": pattern_type,
            "role": "pattern_region",
            "layer": "classic_region",
            "priority": 35,
            "confidence": round(confidence, 4),
            "visible_by_default": True,
            "fill_token": fill_token,
            "fill_alpha": 0.12,
            "boundary_alpha": 0.85,
            "style_hint": "classic_region_fill",
            "overlap_policy": "keep",
            "dedupe_group": f"classic:{pattern_type}:region",
        },
    }


def _infer_candle_delta(candles: list) -> timedelta:
    if len(candles) >= 2:
        latest = getattr(candles[-1], "ts_open", None)
        previous = getattr(candles[-2], "ts_open", None)
        if isinstance(latest, datetime) and isinstance(previous, datetime):
            delta = latest - previous
            if delta.total_seconds() > 0:
                return delta
    return timedelta(hours=1)


def _touch_counts(points: list[Pivot]) -> tuple[int, int]:
    upper = sum(1 for point in points if getattr(point, "kind", "") == "high")
    lower = sum(1 for point in points if getattr(point, "kind", "") == "low")
    return upper, lower


def _touch_score(points: list[Pivot]) -> float:
    upper, lower = _touch_counts(points)
    if upper < 2 or lower < 2:
        return 0.0
    return round(min((upper + lower) / 6.0, 1.0), 4)


def _normalized_slope(slope: float, avg_price: float, span: int) -> float:
    """End-to-end relative drift; compare a price fraction with a price fraction.

    A dollar-per-bar slope cannot be compared with a percentage tolerance.
    Using the observed span also avoids calling a long, slowly rising band flat.
    """
    return slope * max(span, 1) / (abs(avg_price) or 1.0)


def detect_rectangles(candles: list, highs: list[Pivot], lows: list[Pivot]) -> list[dict]:
    results: list[dict] = []
    if len(highs) < 3 or len(lows) < 3:
        return results
    last_close = to_float(candles[-1].close)
    tol = _adaptive_tolerance(candles)

    # Try multiple window sizes (3, 4, 5 most recent pivots) and pick the
    # one that forms the tightest range with a confirmed breakout.  Recent
    # windows are preferred because they capture the latest consolidation
    # rather than an older sloping trend.
    best: dict | None = None
    best_breakout_score = -1.0
    for window_size in (3, 4, 5):
        if len(highs) < window_size or len(lows) < window_size:
            continue
        hs = highs[-window_size:]
        ls = lows[-window_size:]

        resistance = sum(p.price for p in hs) / len(hs)
        support = sum(p.price for p in ls) / len(ls)
        avg_price = (resistance + support) / 2 or 1.0

        span = max(hs[-1].index, ls[-1].index) - min(hs[0].index, ls[0].index)
        # A box requires two approximately horizontal boundaries, rather than
        # merely a small cluster of rising highs/lows around their mean prices.
        if any(
            abs(_normalized_slope(linear_fit(points)[0], avg_price, span)) > tol * 0.3
            for points in (hs, ls)
        ):
            continue

        high_range = (max(p.price for p in hs) - min(p.price for p in hs)) / avg_price
        low_range = (max(p.price for p in ls) - min(p.price for p in ls)) / avg_price

        if high_range > tol * 2.0 or low_range > tol * 2.0:
            continue

        width = (resistance - support) / avg_price
        if width > 0.18 or width < 0.005:
            continue

        # Compute breakout score: confirmed breakout + recency bonus
        has_breakout = last_close > resistance or last_close < support
        recency = 1.0 / window_size  # smaller window = more recent
        breakout_score = (1.0 if has_breakout else 0.0) + recency * 0.5

        if breakout_score > best_breakout_score:
            best_breakout_score = breakout_score
            if last_close > resistance:
                best = {
                    "hs": hs,
                    "ls": ls,
                    "resistance": resistance,
                    "support": support,
                    "pattern_type": "rectangle_breakout",
                    "display_name": "矩形突破",
                    "status": "confirmed",
                    "bias": "bullish",
                    "direction_score": 0.58,
                    "confidence_val": 0.72,
                    "quality_val": 0.72,
                    "reasons": ["价格向上突破矩形整理区间上沿。"],
                }
            elif last_close < support:
                best = {
                    "hs": hs,
                    "ls": ls,
                    "resistance": resistance,
                    "support": support,
                    "pattern_type": "rectangle_breakdown",
                    "display_name": "矩形跌破",
                    "status": "confirmed",
                    "bias": "bearish",
                    "direction_score": -0.58,
                    "confidence_val": 0.72,
                    "quality_val": 0.72,
                    "reasons": ["价格向下跌破矩形整理区间下沿。"],
                }
            else:
                best = {
                    "hs": hs,
                    "ls": ls,
                    "resistance": resistance,
                    "support": support,
                    "pattern_type": "rectangle_range",
                    "display_name": "矩形整理",
                    "status": "candidate",
                    "bias": "neutral",
                    "direction_score": 0.0,
                    "confidence_val": 0.48,
                    "quality_val": 0.55,
                    "reasons": ["价格在矩形箱体内运行，关注突破方向。"],
                }

    if best is None:
        return results

    hs = best["hs"]
    ls = best["ls"]
    resistance = best["resistance"]
    support = best["support"]
    pattern_type = best["pattern_type"]
    display_name = best["display_name"]
    status = best["status"]
    bias = best["bias"]
    direction_score = best["direction_score"]
    confidence_val = best["confidence_val"]
    quality_val = best["quality_val"]
    reasons = best["reasons"]

    # Recompute high_range and low_range for the selected window
    avg_price = (resistance + support) / 2 or 1.0
    high_range = (max(p.price for p in hs) - min(p.price for p in hs)) / avg_price
    low_range = (max(p.price for p in ls) - min(p.price for p in ls)) / avg_price

    score_breakdown = {
        "touch_score": _touch_score(list(hs) + list(ls)),
        "fit_score": round(1.0 - (high_range + low_range) / max(tol * 2, 0.0001), 4),
        "duration_score": round(
            min((hs[-1].index - hs[0].index) / max(len(candles) * 0.5, 1), 1.0), 4
        ),
        "breakout_score": 1.0 if status == "confirmed" else 0.4,
        "volume_score": 0.5,
        "mtf_score": 0.5,
        "freshness_score": 0.8,
    }

    geometry = [
        {
            "kind": "resistance_line",
            "points": _line_points(hs[0], hs[-1], resistance, "矩形上沿"),
            "labels": ["矩形上沿"],
            "meta_json": {
                "role": "resistance",
                "layer": "primary",
                "priority": 10,
                "confidence": confidence_val,
                "visible_by_default": True,
                "style_hint": "solid",
            },
        },
        {
            "kind": "support_line",
            "points": _line_points(ls[0], ls[-1], support, "矩形下沿"),
            "labels": ["矩形下沿"],
            "meta_json": {
                "role": "support",
                "layer": "primary",
                "priority": 10,
                "confidence": confidence_val,
                "visible_by_default": True,
                "style_hint": "solid",
            },
        },
        {
            "kind": "zone",
            "points": [_pt(hs[0], "zone_top", resistance), _pt(ls[0], "zone_bottom", support)],
            "labels": ["矩形区域"],
            "meta_json": {
                "role": "rectangle_zone",
                "layer": "secondary",
                "priority": 5,
                "confidence": confidence_val,
                "visible_by_default": False,
                "style_hint": "dashed",
            },
        },
    ]

    region_geom = _make_region_geometry(
        pattern_type,
        status,
        hs[0].index,
        resistance,
        hs[-1].index,
        resistance,
        hs[-1].index,
        support,
        hs[0].index,
        support,
        hs[0],
        hs[-1],
        candles,
        confidence_val,
    )
    geometry.append(region_geom)

    results.append(
        {
            "pattern_type": pattern_type,
            "display_name": display_name,
            "status": status,
            "bias": bias,
            "direction_score": direction_score,
            "confidence": confidence_val,
            "quality": quality_val,
            "points": list(hs) + list(ls),
            "levels": {"resistance": resistance, "support": support},
            "reasons": reasons,
            "geometry": geometry,
            "bar_age": max(p.index for p in hs + ls),
            "score_breakdown": score_breakdown,
        }
    )
    return results


def detect_triangles(candles: list, highs: list[Pivot], lows: list[Pivot]) -> list[dict]:
    results: list[dict] = []
    if len(highs) < 4 or len(lows) < 4:
        return results
    return _fit_triangle(candles, highs[-4:], lows[-4:])


def _fit_triangle(candles, hs, ls, contraction=None):
    results = []
    last_close = to_float(candles[-1].close)
    tol = _adaptive_tolerance(candles)

    upper_slope, upper_intercept, upper_err = linear_fit(hs)
    lower_slope, lower_intercept, lower_err = linear_fit(ls)

    max_err = max(upper_err, lower_err)
    if max_err > tol * 2.0:
        return results

    span = max(hs[-1].index, ls[-1].index) - min(hs[0].index, ls[0].index)
    avg_price = sum(p.price for p in hs + ls) / len(hs + ls)
    upper_drift = _normalized_slope(upper_slope, avg_price, span)
    lower_drift = _normalized_slope(lower_slope, avg_price, span)
    upper_flat = abs(upper_drift) < tol * 0.3
    lower_flat = abs(lower_drift) < tol * 0.3
    upper_falling = upper_drift < -tol * 0.2
    lower_rising = lower_drift > tol * 0.2

    if upper_flat and lower_rising:
        pattern_type = "ascending_triangle"
        display_name = "上升三角形"
        bias = "bullish"
    elif lower_flat and upper_falling:
        pattern_type = "descending_triangle"
        display_name = "下降三角形"
        bias = "bearish"
    elif upper_falling and lower_rising:
        pattern_type = "symmetrical_triangle"
        display_name = "对称三角形"
        bias = "neutral"
    else:
        return results

    left_idx = hs[0].index
    right_idx = hs[-1].index
    if contraction:
        if pattern_type != "symmetrical_triangle":
            return []
        left_idx = min(hs[0].index, ls[0].index)
        right_idx = max(hs[-1].index, ls[-1].index)
        # Outer support/resistance bound every selected touch, including wicks.
        upper_intercept = max(p.price - upper_slope * p.index for p in hs)
        lower_intercept = min(p.price - lower_slope * p.index for p in ls)
    upper_left_price = upper_intercept + upper_slope * left_idx
    upper_right_price = upper_intercept + upper_slope * right_idx
    lower_left_price = lower_intercept + lower_slope * left_idx
    lower_right_price = lower_intercept + lower_slope * right_idx

    resistance_line_price = upper_intercept + upper_slope * (len(candles) - 1)
    support_line_price = lower_intercept + lower_slope * (len(candles) - 1)

    if contraction:
        width_ratio = (resistance_line_price - support_line_price) / (
            upper_left_price - lower_left_price
        )
        if not 0 < width_ratio <= 0.75:
            return []
        # Once a closed candle has escaped, the same anchors cannot relabel it as forming.
        if any(
            not lower_intercept + lower_slope * i
            <= to_float(candles[i].close)
            <= upper_intercept + upper_slope * i
            for i in range(left_idx, len(candles))
        ):
            return []
        contraction = {**contraction, "width_ratio": format(width_ratio, ".4f")}
        display_name = "三角收敛（VCP 候选）"
    all_points = list(hs) + list(ls)

    if bias == "bullish":
        confirmed = last_close > resistance_line_price
        direction_score = 0.64 if confirmed else 0.32
        reasons = [
            "上升三角形：上方压力基本持平，低点逐步抬高。",
            "收盘突破压力线，形态确认。" if confirmed else "尚未突破压力线，等待放量确认。",
        ]
    elif bias == "bearish":
        confirmed = last_close < support_line_price
        direction_score = -0.64 if confirmed else -0.32
        reasons = [
            "下降三角形：下方支撑基本持平，高点逐步降低。",
            "收盘跌破支撑线，形态确认。" if confirmed else "尚未跌破支撑线，等待放量确认。",
        ]
    else:
        confirmed = last_close > resistance_line_price or last_close < support_line_price
        bias = (
            "bullish"
            if last_close > resistance_line_price
            else "bearish"
            if last_close < support_line_price
            else "neutral"
        )
        direction_score = (0.64 if bias == "bullish" else -0.64) if confirmed else 0.0
        reasons = [
            "对称三角形：高点和低点同时收敛。",
            "收盘向上越过上边界。"
            if confirmed and bias == "bullish"
            else "收盘向下越过下边界。"
            if confirmed
            else "尚未突破任何边界，当前作为候选观察。",
        ]

    if contraction:
        reasons = [
            "高点逐步降低、低点逐步抬高，已完成的摆动振幅逐段收缩。",
            "价格仍在收敛边界内，等待收盘突破。",
        ]
    status = "confirmed" if confirmed else "candidate"
    confidence_val = 0.72 if confirmed else 0.54
    quality_val = 0.72
    bar_age = max(p.index for p in all_points)

    score_breakdown = {
        "touch_score": _touch_score(list(hs) + list(ls)),
        "fit_score": round(1.0 - max_err / max(tol * 2, 0.0001), 4),
        "duration_score": round(min((right_idx - left_idx) / max(len(candles) * 0.5, 1), 1.0), 4),
        "breakout_score": 1.0 if status == "confirmed" else 0.4,
        "volume_score": 0.5,
        "mtf_score": 0.5,
        "freshness_score": 0.8,
    }

    upper_line_points = [
        _point_at_index(candles, left_idx, upper_left_price, "三角形上边界")
        if contraction
        else _pt(hs[0], "三角形上边界", upper_left_price),
        _point_at_index(candles, right_idx, upper_right_price, "三角形上边界")
        if contraction
        else _pt(hs[-1], "三角形上边界", upper_right_price),
    ]
    lower_line_points = [
        _point_at_index(candles, left_idx, lower_left_price, "三角形下边界"),
        _point_at_index(candles, right_idx, lower_right_price, "三角形下边界"),
    ]

    geometry = [
        {
            "kind": "upper_boundary",
            "points": upper_line_points,
            "labels": ["上边界"],
            "meta_json": {
                "role": "upper_boundary",
                "layer": "primary",
                "priority": 10,
                "confidence": confidence_val,
                "visible_by_default": True,
                "style_hint": "solid",
            },
        },
        {
            "kind": "lower_boundary",
            "points": lower_line_points,
            "labels": ["下边界"],
            "meta_json": {
                "role": "lower_boundary",
                "layer": "primary",
                "priority": 10,
                "confidence": confidence_val,
                "visible_by_default": True,
                "style_hint": "solid",
            },
        },
    ]

    region_geom = _make_region_geometry(
        pattern_type,
        status,
        left_idx,
        upper_left_price,
        right_idx,
        upper_right_price,
        right_idx,
        lower_right_price,
        left_idx,
        lower_left_price,
        hs[0],
        hs[-1],
        candles,
        confidence_val,
    )
    geometry.append(region_geom)

    results.append(
        {
            "pattern_type": pattern_type,
            "display_name": display_name,
            "status": status,
            "bias": bias,
            "direction_score": direction_score,
            "confidence": confidence_val,
            "quality": quality_val,
            "points": all_points,
            **({"contraction": contraction} if contraction else {}),
            "levels": {
                "resistance_slope": upper_slope,
                "support_slope": lower_slope,
                "resistance_line": resistance_line_price,
                "support_line": support_line_price,
            },
            "reasons": reasons,
            "geometry": geometry,
            "bar_age": bar_age,
            "score_breakdown": score_breakdown,
        }
    )
    return results


def detect_wedges(candles: list, highs: list[Pivot], lows: list[Pivot]) -> list[dict]:
    results: list[dict] = []
    if len(highs) < 4 or len(lows) < 4:
        return results
    hs = highs[-4:]
    ls = lows[-4:]
    last_close = to_float(candles[-1].close)
    tol = _adaptive_tolerance(candles)

    upper_slope, upper_intercept, upper_err = linear_fit(hs)
    lower_slope, lower_intercept, lower_err = linear_fit(ls)

    max_err = max(upper_err, lower_err)
    if max_err > tol * 2.0:
        return results

    span = max(hs[-1].index, ls[-1].index) - min(hs[0].index, ls[0].index)
    avg_price = sum(p.price for p in hs + ls) / len(hs + ls)
    upper_drift = _normalized_slope(upper_slope, avg_price, span)
    lower_drift = _normalized_slope(lower_slope, avg_price, span)
    both_rising = upper_drift > tol * 0.2 and lower_drift > tol * 0.2
    both_falling = upper_drift < -tol * 0.2 and lower_drift < -tol * 0.2

    if both_rising and lower_slope > upper_slope * 1.2:
        pattern_type = "rising_wedge"
        display_name = "上升楔形"
        bias = "bearish"
    elif both_falling and upper_slope < lower_slope * 1.2:
        pattern_type = "falling_wedge"
        display_name = "下降楔形"
        bias = "bullish"
    else:
        return results

    left_idx = hs[0].index
    right_idx = hs[-1].index
    upper_left_price = upper_intercept + upper_slope * left_idx
    upper_right_price = upper_intercept + upper_slope * right_idx
    lower_left_price = lower_intercept + lower_slope * left_idx
    lower_right_price = lower_intercept + lower_slope * right_idx

    all_points = list(hs) + list(ls)
    bar_age = max(p.index for p in all_points)

    resistance_line_price = upper_intercept + upper_slope * (len(candles) - 1)
    support_line_price = lower_intercept + lower_slope * (len(candles) - 1)

    if bias == "bearish":
        confirmed = last_close < support_line_price
        direction_score = -0.68 if confirmed else -0.34
        reasons = [
            "上升楔形：两线同时上升但下轨更陡，看跌形态。",
            "收盘跌破楔形下轨，形态确认。" if confirmed else "尚未跌破下轨，作为楔形候选观察。",
        ]
    else:
        confirmed = last_close > resistance_line_price
        direction_score = 0.68 if confirmed else 0.34
        reasons = [
            "下降楔形：两线同时下降但上轨更陡，看涨形态。",
            "收盘突破楔形上轨，形态确认。" if confirmed else "尚未突破上轨，作为楔形候选观察。",
        ]

    status = "confirmed" if confirmed else "candidate"
    confidence_val = 0.70 if confirmed else 0.52
    quality_val = 0.68

    score_breakdown = {
        "touch_score": _touch_score(list(hs) + list(ls)),
        "fit_score": round(1.0 - max_err / max(tol * 2, 0.0001), 4),
        "duration_score": round(min((right_idx - left_idx) / max(len(candles) * 0.5, 1), 1.0), 4),
        "breakout_score": 1.0 if status == "confirmed" else 0.4,
        "volume_score": 0.5,
        "mtf_score": 0.5,
        "freshness_score": 0.8,
    }

    upper_line_points = [
        _pt(hs[0], "楔形上边界", upper_left_price),
        _pt(hs[-1], "楔形上边界", upper_right_price),
    ]
    lower_line_points = [
        _point_at_index(candles, left_idx, lower_left_price, "楔形下边界"),
        _point_at_index(candles, right_idx, lower_right_price, "楔形下边界"),
    ]

    geometry = [
        {
            "kind": "upper_boundary",
            "points": upper_line_points,
            "labels": ["上边界"],
            "meta_json": {
                "role": "upper_boundary",
                "layer": "primary",
                "priority": 10,
                "confidence": confidence_val,
                "visible_by_default": True,
                "style_hint": "solid",
            },
        },
        {
            "kind": "lower_boundary",
            "points": lower_line_points,
            "labels": ["下边界"],
            "meta_json": {
                "role": "lower_boundary",
                "layer": "primary",
                "priority": 10,
                "confidence": confidence_val,
                "visible_by_default": True,
                "style_hint": "solid",
            },
        },
    ]

    region_geom = _make_region_geometry(
        pattern_type,
        status,
        left_idx,
        upper_left_price,
        right_idx,
        upper_right_price,
        right_idx,
        lower_right_price,
        left_idx,
        lower_left_price,
        hs[0],
        hs[-1],
        candles,
        confidence_val,
    )
    geometry.append(region_geom)

    results.append(
        {
            "pattern_type": pattern_type,
            "display_name": display_name,
            "status": status,
            "bias": bias,
            "direction_score": direction_score,
            "confidence": confidence_val,
            "quality": quality_val,
            "points": all_points,
            "levels": {
                "resistance_slope": upper_slope,
                "support_slope": lower_slope,
                "resistance_line": resistance_line_price,
                "support_line": support_line_price,
            },
            "reasons": reasons,
            "geometry": geometry,
            "bar_age": bar_age,
            "score_breakdown": score_breakdown,
        }
    )
    return results


def detect_channels(candles: list, highs: list[Pivot], lows: list[Pivot]) -> list[dict]:
    """Keep distinct channel scales without letting a prior impulse force one fit.

    At most nine recent anchor windows plus the original expanding fit are tested.
    Existing parallelism, touch, containment and rendering gates still apply.
    Scale is observed time span, not a promise that one polygon contains another.
    """
    legacy = _detect_channel_fit(candles, highs, lows) if len(highs) >= 4 and len(lows) >= 4 else []
    candidates = list(legacy)
    for high_count in range(2, min(len(highs), 4) + 1):
        for low_count in range(2, min(len(lows), 4) + 1):
            candidates.extend(
                _detect_channel_fit(candles, highs[-high_count:], lows[-low_count:], expand=False)
            )
    valid = [item for item in candidates if _classic_quality_gate(candles, item)["renderable"]]
    if not valid:
        return legacy

    def span(item):
        indices = _candidate_indices(item)
        return max(indices) - min(indices)

    valid.sort(key=lambda item: (span(item), item["confidence"]), reverse=True)
    broad = valid[0]
    broad["channel_scale"] = "broad"
    result = [broad]
    upper, lower = broad["levels"]["resistance_line"], broad["levels"]["support_line"]
    width = max(abs(upper - lower), abs(upper) * 0.008)
    for item in sorted(
        valid[1:], key=lambda value: (value["confidence"], -span(value)), reverse=True
    ):
        levels = item["levels"]
        deviation = (
            max(abs(levels["resistance_line"] - upper), abs(levels["support_line"] - lower)) / width
        )
        if item["bias"] != broad["bias"] or span(item) > span(broad) * 0.9 or deviation < 0.10:
            continue
        item["channel_scale"] = "local"
        result.append(item)
        break
    return result


def _detect_channel_fit(
    candles: list, highs: list[Pivot], lows: list[Pivot], *, expand: bool = True
) -> list[dict]:
    results: list[dict] = []
    if len(highs) < 2 or len(lows) < 2:
        return results

    # 2026-07-28: walk the pivot window backwards from the most-recent
    # pivots, accumulating older pivots that still fit the channel
    # line within tolerance. The previous implementation always used
    # `highs[-4:] / lows[-4:]`, which clipped the polygon's left edge
    # to the 4th-from-last pivot — leaving a visible gap between the
    # actual swing low/high that started the range and the polygon's
    # left corner. We extend the window greedily as long as both the
    # upper/lower linear fits stay below `tol * 2.0` mean error and
    # the channel width stays above 0.8% of the average price.
    initial_hs = highs[-4:]
    initial_ls = lows[-4:]
    upper_slope, upper_intercept, upper_err = linear_fit(initial_hs)
    lower_slope, lower_intercept, lower_err = linear_fit(initial_ls)
    tol = _adaptive_tolerance(candles)
    max_err_threshold = tol * 2.0

    def parallel_over_span(high_points, low_points, upper, lower):
        # Slopes are price/bar; tolerance is dimensionless. Compare the full
        # observed drift, not a per-bar gap that shrinks on longer windows.
        average = sum(p.price for p in high_points + low_points) / (
            len(high_points) + len(low_points)
        )
        span = max(high_points[-1].index, low_points[-1].index) - min(
            high_points[0].index, low_points[0].index
        )
        return _normalized_slope(abs(upper - lower), average, span) <= tol * 0.45

    hs = list(initial_hs)
    ls = list(initial_ls)
    # Greedy expansion: for each older high/low pair (one at a time,
    # in reverse chronological order), prepend them and re-fit. If
    # the regression error stays below threshold, keep the expansion.
    older_highs = list(reversed(highs[:-4])) if expand else []
    older_lows = list(reversed(lows[:-4])) if expand else []
    while older_highs or older_lows:
        candidate_hs = ([older_highs[0]] if older_highs else []) + hs
        candidate_ls = ([older_lows[0]] if older_lows else []) + ls
        u_slope, u_int, u_err = linear_fit(candidate_hs)
        l_slope, l_int, l_err = linear_fit(candidate_ls)
        if max(u_err, l_err) <= max_err_threshold and parallel_over_span(
            candidate_hs, candidate_ls, u_slope, l_slope
        ):
            hs = candidate_hs
            ls = candidate_ls
            upper_slope, upper_intercept = u_slope, u_int
            lower_slope, lower_intercept = l_slope, l_int
            upper_err, lower_err = u_err, l_err
            if older_highs:
                older_highs = older_highs[1:]
            if older_lows:
                older_lows = older_lows[1:]
            continue
        # adding the older pivot breaks the fit — stop expansion.
        break
    tol = _adaptive_tolerance(candles)
    max_err = max(upper_err, lower_err)
    if max_err > tol * 2.0:
        return results

    avg_price = sum(p.price for p in hs + ls) / len(hs + ls) or 1.0
    if not parallel_over_span(hs, ls, upper_slope, lower_slope):
        return results

    left_idx = min(hs[0].index, ls[0].index)
    right_idx = max(hs[-1].index, ls[-1].index)
    if right_idx - left_idx < 12:
        return results

    upper_left_price = upper_intercept + upper_slope * left_idx
    upper_right_price = upper_intercept + upper_slope * right_idx
    lower_left_price = lower_intercept + lower_slope * left_idx
    lower_right_price = lower_intercept + lower_slope * right_idx
    channel_width = abs(
        ((upper_left_price + upper_right_price) - (lower_left_price + lower_right_price)) / 2.0
    )
    if channel_width / avg_price < 0.008:
        return results

    drift = _normalized_slope(upper_slope, avg_price, right_idx - left_idx)
    if drift > tol * 0.2:
        bias = "bullish"
        direction_score = 0.26
        display_name = "上升通道"
        reasons = ["高低点沿近似平行的上行边界运行，当前以趋势通道候选观察。"]
    elif drift < -tol * 0.2:
        bias = "bearish"
        direction_score = -0.26
        display_name = "下降通道"
        reasons = ["高低点沿近似平行的下行边界运行，当前以趋势通道候选观察。"]
    else:
        bias = "neutral"
        direction_score = 0.0
        display_name = "横向通道"
        reasons = ["上下边界近似平行，价格仍在通道内部运行，等待边界突破或回落确认。"]

    confidence_val = clamp(0.48 + (1.0 - max_err / max(tol * 2.0, 0.0001)) * 0.18, 0.40, 0.72)
    score_breakdown = {
        "touch_score": _touch_score(list(hs) + list(ls)),
        "fit_score": round(1.0 - max_err / max(tol * 2, 0.0001), 4),
        "duration_score": round(min((right_idx - left_idx) / max(len(candles) * 0.5, 1), 1.0), 4),
        "breakout_score": 0.35,
        "volume_score": 0.5,
        "mtf_score": 0.5,
        "freshness_score": 0.8,
    }
    upper_line_points = [
        _point_at_index(candles, left_idx, upper_left_price, "通道上沿"),
        _point_at_index(candles, right_idx, upper_right_price, "通道上沿"),
    ]
    lower_line_points = [
        _point_at_index(candles, left_idx, lower_left_price, "通道下沿"),
        _point_at_index(candles, right_idx, lower_right_price, "通道下沿"),
    ]
    geometry = [
        {
            "kind": "upper_boundary",
            "points": upper_line_points,
            "labels": ["通道上沿"],
            "meta_json": {
                "role": "upper_boundary",
                "layer": "primary",
                "priority": 10,
                "confidence": confidence_val,
                "visible_by_default": True,
                "style_hint": "solid",
            },
        },
        {
            "kind": "lower_boundary",
            "points": lower_line_points,
            "labels": ["通道下沿"],
            "meta_json": {
                "role": "lower_boundary",
                "layer": "primary",
                "priority": 10,
                "confidence": confidence_val,
                "visible_by_default": True,
                "style_hint": "solid",
            },
        },
        _make_region_geometry(
            "channel",
            "candidate",
            left_idx,
            upper_left_price,
            right_idx,
            upper_right_price,
            right_idx,
            lower_right_price,
            left_idx,
            lower_left_price,
            hs[0],
            hs[-1],
            candles,
            confidence_val,
        ),
    ]
    results.append(
        {
            "pattern_type": "channel",
            "display_name": display_name,
            "status": "candidate",
            "bias": bias,
            "direction_score": direction_score,
            "confidence": confidence_val,
            "quality": 0.64,
            "points": list(hs) + list(ls),
            "levels": {
                "upper_slope": upper_slope,
                "lower_slope": lower_slope,
                "resistance_line": upper_intercept + upper_slope * (len(candles) - 1),
                "support_line": lower_intercept + lower_slope * (len(candles) - 1),
            },
            "reasons": reasons,
            "geometry": geometry,
            "bar_age": right_idx,
            "score_breakdown": score_breakdown,
        }
    )
    # Detection owns the observed price event. Rendering quality must stay
    # pure and cannot secretly alter phase, bias or score after fusion reads it.
    candidate = results[-1]
    position = _channel_containment_check(candles, candidate)["latest_position"]
    if position in {"above", "below"}:
        candidate.update(
            status="confirmed",
            bias="bullish" if position == "above" else "bearish",
            direction_score=0.55 if position == "above" else -0.55,
            reasons=["收盘向上越过通道上沿。" if position == "above" else "收盘向下越过通道下沿。"],
        )
    return results


def detect_double_top_bottom(candles: list, highs: list[Pivot], lows: list[Pivot]) -> list[dict]:
    results: list[dict] = []
    last_close = to_float(candles[-1].close)

    for left, right in _recent_pairs(highs):
        mids = [p for p in lows if left.index < p.index < right.index]
        if not mids:
            continue
        neckline_pivot = min(mids, key=lambda p: p.price)
        neckline = neckline_pivot.price
        delta = abs(left.price - right.price) / ((left.price + right.price) / 2.0 or 1.0)
        tolerance = _local_tolerance(left.price, right.price, neckline)
        if delta > tolerance:
            continue
        confirmed = last_close < neckline
        direction_score = -0.72 if confirmed else -0.38
        conf = 0.80 if confirmed else 0.58
        qual = _pattern_quality(delta, tolerance, confirmed)

        score_breakdown = {
            "touch_score": 0.67,
            "fit_score": round(1.0 - delta / max(tolerance, 0.0001), 4),
            "duration_score": round(
                min((right.index - left.index) / max(len(candles) * 0.5, 1), 1.0), 4
            ),
            "breakout_score": 1.0 if confirmed else 0.4,
            "volume_score": 0.5,
            "mtf_score": 0.5,
            "freshness_score": 0.8,
        }

        neckline_points = _line_points(left, right, neckline, "颈线")

        geometry = [
            {
                "kind": "neckline",
                "points": neckline_points,
                "labels": ["双顶颈线"],
                "meta_json": {
                    "role": "neckline",
                    "layer": "primary",
                    "priority": 10,
                    "confidence": conf,
                    "visible_by_default": True,
                    "style_hint": "solid",
                },
            }
        ]
        results.append(
            {
                "pattern_type": "double_top",
                "display_name": "双顶",
                "status": "confirmed" if confirmed else "candidate",
                "bias": "bearish",
                "direction_score": direction_score,
                "confidence": conf,
                "quality": qual,
                "points": [left, neckline_pivot, right],
                "levels": {
                    "neckline": neckline,
                    "left_peak": left.price,
                    "right_peak": right.price,
                    "peak_delta_pct": delta,
                    "tolerance_pct": tolerance,
                },
                "reasons": [
                    "双顶形态路径已识别，两个高点接近且中间存在颈线低点。",
                    "收盘已跌破颈线，双顶形态得到确认。"
                    if confirmed
                    else "尚未跌破颈线，当前作为双顶候选观察。",
                ],
                "geometry": geometry,
                "bar_age": max(left.index, right.index),
                "score_breakdown": score_breakdown,
            }
        )
        break

    for left, right in _recent_pairs(lows):
        mids = [p for p in highs if left.index < p.index < right.index]
        if not mids:
            continue
        neckline_pivot = max(mids, key=lambda p: p.price)
        neckline = neckline_pivot.price
        delta = abs(left.price - right.price) / ((left.price + right.price) / 2.0 or 1.0)
        tolerance = _local_tolerance(left.price, right.price, neckline)
        if delta > tolerance:
            continue
        confirmed = last_close > neckline
        direction_score = 0.72 if confirmed else 0.38
        conf = 0.80 if confirmed else 0.58
        qual = _pattern_quality(delta, tolerance, confirmed)

        score_breakdown = {
            "touch_score": 0.67,
            "fit_score": round(1.0 - delta / max(tolerance, 0.0001), 4),
            "duration_score": round(
                min((right.index - left.index) / max(len(candles) * 0.5, 1), 1.0), 4
            ),
            "breakout_score": 1.0 if confirmed else 0.4,
            "volume_score": 0.5,
            "mtf_score": 0.5,
            "freshness_score": 0.8,
        }

        neckline_points = _line_points(left, right, neckline, "颈线")

        geometry = [
            {
                "kind": "neckline",
                "points": neckline_points,
                "labels": ["双底颈线"],
                "meta_json": {
                    "role": "neckline",
                    "layer": "primary",
                    "priority": 10,
                    "confidence": conf,
                    "visible_by_default": True,
                    "style_hint": "solid",
                },
            }
        ]
        results.append(
            {
                "pattern_type": "double_bottom",
                "display_name": "双底",
                "status": "confirmed" if confirmed else "candidate",
                "bias": "bullish",
                "direction_score": direction_score,
                "confidence": conf,
                "quality": qual,
                "points": [left, neckline_pivot, right],
                "levels": {
                    "neckline": neckline,
                    "left_trough": left.price,
                    "right_trough": right.price,
                    "peak_delta_pct": delta,
                    "tolerance_pct": tolerance,
                },
                "reasons": [
                    "双底形态路径已识别，两个低点接近且中间存在颈线高点。",
                    "收盘已突破颈线，双底形态得到确认。"
                    if confirmed
                    else "尚未突破颈线，当前作为双底候选观察。",
                ],
                "geometry": geometry,
                "bar_age": max(left.index, right.index),
                "score_breakdown": score_breakdown,
            }
        )
        break

    return results


def build_classic_patterns_payload(
    instrument_id: str,
    timeframe: str,
    candles: list,
    candidates: list[dict],
) -> dict[str, Any]:
    region_candidates = [
        candidate for candidate in candidates if _region_geometry(candidate) is not None
    ]
    gated_candidates = [
        (candidate, _classic_quality_gate(candles, candidate)) for candidate in region_candidates
    ]
    renderable_candidates = [item for item in gated_candidates if item[1]["renderable"]]
    hidden_candidates = [item for item in gated_candidates if not item[1]["renderable"]]
    selected = (
        renderable_candidates[: 1 + MAX_SECONDARY_CLASSIC_PATTERNS]
        + hidden_candidates[
            : max(0, 1 + MAX_SECONDARY_CLASSIC_PATTERNS - len(renderable_candidates))
        ]
    )
    candidate_payloads = [
        _classic_candidate_payload(
            instrument_id,
            timeframe,
            candles,
            candidate,
            index,
            "primary" if index == 0 and gate["renderable"] else "candidate",
            gate,
        )
        for index, (candidate, gate) in enumerate(selected)
    ]
    primary = next(
        (
            item
            for item in candidate_payloads
            if item["display_role"] == "primary" and item["renderable"]
        ),
        None,
    )
    secondary = [
        item for item in candidate_payloads if primary is None or item["id"] != primary["id"]
    ][:MAX_SECONDARY_CLASSIC_PATTERNS]
    return {
        "version": CLASSIC_PATTERN_CONTRACT_VERSION,
        "primary": primary,
        "candidates": secondary,
        "source": {
            "instrument_id": instrument_id,
            "timeframe": timeframe,
            "candidate_count": len(region_candidates),
            "max_projection_bars": 0,
        },
    }


def _classic_quality_gate(candles: list, candidate: dict) -> dict[str, Any]:
    reasons: list[str] = []
    region = _region_geometry(candidate) or {}
    region_points = region.get("points") or []
    polygon_prices = [
        float(point.get("price")) for point in region_points if point.get("price") is not None
    ]
    candle_prices = [
        value
        for candle in candles
        for value in (_candle_value(candle, "high"), _candle_value(candle, "low"))
        if value is not None and value > 0
    ]
    latest_close = _candle_value(candles[-1], "close") if candles else None
    confidence = float(candidate.get("confidence") or 0.0)
    quality = float(candidate.get("quality") or 0.0)
    score = candidate.get("score_breakdown") or {}
    touch_score = float(score.get("touch_score") or 0.0)
    fit_score = float(score.get("fit_score") or 0.0)
    point_indices = _candidate_indices(candidate)
    unique_indices = sorted(set(point_indices))
    pattern_type = _contract_pattern_type(candidate.get("pattern_type"))
    status = _contract_status(candidate)

    if len(region_points) < 4:
        reasons.append("形态区域点不足")
    if len(unique_indices) < MIN_TOTAL_TOUCHES:
        reasons.append("触碰证据不足")
    if touch_score < 0.45 and pattern_type not in {"double_top", "double_bottom"}:
        reasons.append("上下边界触点不足")
    boundaries = _observed_boundary_check(candles, candidate)
    if boundaries is not None and not boundaries["ordered"]:
        reasons.append("上下边界交叉或价格无效")
    if confidence < 0.35:
        reasons.append("置信度过低")
    if quality < 0.25:
        reasons.append("形态质量过低")
    if fit_score and fit_score < -0.5:
        reasons.append("边界拟合质量不足")

    if unique_indices:
        span_bars = max(unique_indices) - min(unique_indices) + 1
        if span_bars < MIN_SPAN_BARS:
            reasons.append("形态跨度过短")
        if (
            boundaries is None
            and candles
            and span_bars / max(len(candles), 1) > MAX_SPAN_RATIO_OF_WINDOW
        ):
            reasons.append("形态覆盖窗口过大")
        latest_index = len(candles) - 1
        recent_touch_age = latest_index - max(unique_indices)
        if recent_touch_age > RECENT_TOUCH_MAX_AGE_BARS:
            reasons.append("最近触碰距离当前过远")
        if (
            status in {"breakout_confirmed", "breakdown_confirmed"}
            and recent_touch_age > BREAKOUT_MAX_AGE_BARS
        ):
            reasons.append("突破确认已经过旧")

    if polygon_prices and candle_prices:
        pattern_span = max(polygon_prices) - min(polygon_prices)
        candle_span = max(candle_prices) - min(candle_prices)
        avg_price = sum(candle_prices) / max(len(candle_prices), 1)
        # A rising channel's total height includes its trend. Gate its local
        # width instead of rejecting a valid narrow channel for having risen.
        if boundaries is not None and boundaries["max_width_ratio"] > MAX_VERTICAL_RANGE_PCT:
            reasons.append("形态垂直高度过大")
        elif (
            boundaries is None
            and avg_price > 0
            and pattern_span / avg_price > MAX_VERTICAL_RANGE_PCT
        ):
            reasons.append("形态垂直高度过大")
        if candle_span > 0 and pattern_span / candle_span > 1.35:
            reasons.append("形态区域过宽")
        if latest_close is not None and boundaries is None:
            margin = max(pattern_span * 0.25, avg_price * 0.005)
            if (
                latest_close < min(polygon_prices) - margin
                or latest_close > max(polygon_prices) + margin
            ):
                reasons.append("最新价格已明显脱离形态区域")

    channel_check: dict[str, Any] | None = None
    if boundaries is not None:
        channel_check = _channel_containment_check(candles, candidate)
        if channel_check["containment_ratio"] < 0.55:
            reasons.append("边界对历史走势覆盖不足")
        if channel_check["recent_containment_ratio"] < 0.45:
            reasons.append("最近价格不再沿边界运行")

    display_range = _display_range_for_candidate(candles, candidate)
    if display_range["projection_end_index"] >= len(candles):
        reasons.append("投影超出已观察窗口")

    composite_score = confidence * 0.45 + quality * 0.35 + touch_score * 0.20
    if composite_score < MIN_RENDER_SCORE:
        reasons.append("综合质量未达到渲染门槛")

    renderable = not reasons and status not in {"invalidated", "expired"}
    return {
        "renderable": renderable,
        "hidden_reason": "；".join(reasons) if reasons else None,
        "checks": {
            "confidence": round(confidence, 4),
            "quality": round(quality, 4),
            "touch_score": round(touch_score, 4),
            "fit_score": round(fit_score, 4),
            "composite_score": round(composite_score, 4),
            "touch_count": len(unique_indices),
            **(
                {"channel" if pattern_type == "channel" else "boundaries": channel_check}
                if channel_check is not None
                else {}
            ),
            **({"boundary_shape": boundaries} if boundaries is not None else {}),
        },
    }


def _boundary_line(candidate: dict, role_name: str) -> tuple[float, float, int, int] | None:
    for geometry in candidate.get("geometry", []):
        meta = geometry.get("meta_json") or {}
        role = meta.get("role") or geometry.get("kind")
        if _contract_line_role(role) != role_name:
            continue
        points = geometry.get("points", [])
        if len(points) < 2:
            return None
        left, right = points[0], points[-1]
        left_index = int(left.get("index", left.get("pivot_index", 0)))
        right_index = int(right.get("index", right.get("pivot_index", left_index)))
        if right_index == left_index:
            return None
        left_price = float(left.get("price") or left.get("value"))
        right_price = float(right.get("price") or right.get("value"))
        slope = (right_price - left_price) / (right_index - left_index)
        intercept = left_price - slope * left_index
        return slope, intercept, left_index, right_index
    return None


def _observed_boundary_check(candles: list, candidate: dict) -> dict | None:
    """Validate the two model lines without changing the candidate's verdict."""
    upper = _boundary_line(candidate, "upper_boundary")
    lower = _boundary_line(candidate, "lower_boundary")
    if upper is None or lower is None or not candles:
        return None
    first = min(upper[2], lower[2])
    widths, ordered = [], True
    for index in (first, len(candles) - 1):
        high, low = upper[0] * index + upper[1], lower[0] * index + lower[1]
        if not all(isfinite(value) and value > 0 for value in (high, low)) or high <= low:
            ordered = False
        else:
            widths.append((high - low) / ((high + low) / 2))
    return {"ordered": ordered, "max_width_ratio": max(widths, default=0.0)}


def _channel_containment_check(candles: list, candidate: dict) -> dict[str, Any]:
    upper = _boundary_line(candidate, "upper_boundary")
    lower = _boundary_line(candidate, "lower_boundary")
    if upper is None or lower is None or not candles:
        return {
            "containment_ratio": 0.0,
            "recent_containment_ratio": 0.0,
            "latest_position": "unknown",
        }

    upper_slope, upper_intercept, upper_left, _upper_right = upper
    lower_slope, lower_intercept, lower_left, _lower_right = lower
    start_index = max(0, min(upper_left, lower_left))
    latest_index = len(candles) - 1
    window = candles[start_index : latest_index + 1]
    if not window:
        return {
            "containment_ratio": 0.0,
            "recent_containment_ratio": 0.0,
            "latest_position": "unknown",
        }

    # Tolerance is local to the channel width/price; a long price trend must
    # not create an ever larger tolerance merely by covering more history.
    high = upper_intercept + upper_slope * latest_index
    low = lower_intercept + lower_slope * latest_index
    margin = max(abs(high - low) * 0.05, abs((high + low) / 2) * 0.0025)

    def position_at(index: int, close: float, margin_value: float) -> str:
        upper_price = upper_intercept + upper_slope * index
        lower_price = lower_intercept + lower_slope * index
        high = max(upper_price, lower_price)
        low = min(upper_price, lower_price)
        if close > high + margin_value:
            return "above"
        if close < low - margin_value:
            return "below"
        return "inside"

    positions: list[str] = []
    recent_positions: list[str] = []
    recent_start = max(start_index, latest_index - 19)
    for absolute_index, candle in enumerate(candles):
        if absolute_index < start_index:
            continue
        close = _candle_value(candle, "close")
        if close is None:
            continue
        pos = position_at(absolute_index, close, margin)
        positions.append(pos)
        if absolute_index >= recent_start:
            recent_positions.append(pos)

    latest_close = _candle_value(candles[-1], "close")
    latest_position = (
        position_at(latest_index, latest_close, margin) if latest_close is not None else "unknown"
    )
    inside_count = sum(1 for item in positions if item == "inside")
    recent_inside_count = sum(1 for item in recent_positions if item == "inside")
    return {
        "containment_ratio": round(inside_count / max(len(positions), 1), 4),
        "recent_containment_ratio": round(recent_inside_count / max(len(recent_positions), 1), 4),
        "latest_position": latest_position,
        "margin": _price_text(margin),
    }


def _classic_candidate_payload(
    instrument_id: str,
    timeframe: str,
    candles: list,
    candidate: dict,
    index: int,
    role: str,
    quality_gate: dict[str, Any],
) -> dict[str, Any]:
    region = _region_geometry(candidate) or {}
    status = _contract_status(candidate)
    pattern_type = _contract_pattern_type(candidate.get("pattern_type"))
    bias = _contract_bias(candidate.get("bias"))
    display_range = _display_range_for_candidate(candles, candidate)
    lines = _line_payloads(candidate, candles, display_range)
    region_payload = _region_payload(candidate, region, status, role, candles, display_range)
    # Use the very same serialized endpoints for stroke and fill. Two separate
    # fits/interpolations can otherwise disagree even before pixel projection.
    if len(region_payload["polygon_points"]) == 4:
        for line in lines:
            if line["role"] == "upper_boundary":
                region_payload["polygon_points"][0] = dict(line["points"][0])
                region_payload["polygon_points"][1] = dict(line["points"][-1])
            elif line["role"] == "lower_boundary":
                region_payload["polygon_points"][2] = dict(line["points"][-1])
                region_payload["polygon_points"][3] = dict(line["points"][0])
    level_candidate = {**candidate, "levels": dict(candidate.get("levels") or {})}
    for line in lines:
        if line["role"] in {"upper_boundary", "lower_boundary"}:
            base = "resistance" if line["role"] == "upper_boundary" else "support"
            key = base if base in level_candidate["levels"] else base + "_line"
            level_candidate["levels"][key] = line["points"][-1]["price"]
    levels = _contract_levels(level_candidate)
    confidence = round(float(candidate.get("confidence") or 0.0), 4)
    channel_scale = candidate.get("channel_scale")
    context_visible = (
        role != "primary"
        and pattern_type == "channel"
        and bias != "neutral"
        and channel_scale in {"broad", "local"}
        and bool(quality_gate.get("renderable"))
        and _channel_containment_check(candles, candidate)["latest_position"] == "inside"
    )
    contraction = candidate.get("contraction")
    if contraction:
        # The same observed legs survive a rolling window. A new instrument or
        # revised turn must never inherit another candidate's target progress.
        pattern_id = build_structure_id(
            "volatility-contraction-v1",
            instrument_id,
            timeframe,
            *(f"{p['time']}/{p['kind']}/{p['price']}" for p in contraction["anchors"]),
        )
    else:
        pattern_id = build_structure_id(
            "classic-pattern", timeframe, pattern_type, display_range["start_index"], index
        )
    return {
        "id": pattern_id,
        **({"contraction": candidate["contraction"]} if candidate.get("contraction") else {}),
        "symbol": instrument_id,
        "timeframe": timeframe,
        "pattern_type": pattern_type,
        "source_pattern_type": candidate.get("pattern_type"),
        "display_name": _contract_display_name(candidate),
        "status": status,
        "direction_bias": bias,
        "confidence": confidence,
        "display_role": role,
        "channel_scale": channel_scale,
        "context_visible": context_visible,
        "renderable": bool(quality_gate.get("renderable")),
        "hidden_reason": quality_gate.get("hidden_reason"),
        "quality_gate": quality_gate,
        "display_range": display_range,
        "region": region_payload,
        "lines": lines,
        "levels": levels,
        "level_as_of": display_range["projection_end_time"],
        "score_breakdown": candidate.get("score_breakdown") or {},
        "explanation": _contract_explanation(candidate, status, bias, levels),
    }


def _apply_display_role(candidate: dict, role: str) -> None:
    status = _contract_status(candidate)
    fill_alpha, boundary_alpha = _alphas_for(role, status)
    for geometry in candidate.get("geometry", []):
        meta = geometry.setdefault("meta_json", {})
        meta["display_role"] = role
        meta["fill_alpha"] = (
            fill_alpha
            if meta.get("role") == "pattern_region"
            else meta.get("fill_alpha", fill_alpha)
        )
        meta["boundary_alpha"] = boundary_alpha
        meta["visible_by_default"] = role == "primary"


def _region_geometry(candidate: dict) -> dict | None:
    for geometry in candidate.get("geometry", []):
        meta = geometry.get("meta_json") or {}
        if geometry.get("kind") == "region" or meta.get("role") == "pattern_region":
            return geometry
    return None


def _contract_pattern_type(pattern_type: Any) -> str:
    value = str(pattern_type or "unknown")
    if value.startswith("rectangle_"):
        return "rectangle"
    return value


def _contract_status(candidate: dict) -> str:
    raw_status = str(candidate.get("status") or "candidate")
    bias = str(candidate.get("bias") or "neutral")
    if raw_status == "confirmed":
        return (
            "breakout_confirmed"
            if bias == "bullish"
            else "breakdown_confirmed"
            if bias == "bearish"
            else "near_breakout"
        )
    if raw_status in {"invalidated", "expired"}:
        return raw_status
    return "forming"


def _contract_bias(value: Any) -> str:
    text = str(value or "neutral")
    return text if text in {"bullish", "bearish", "neutral", "mixed"} else "neutral"


def _display_range_for_candidate(candles: list, candidate: dict) -> dict[str, Any]:
    point_indices = _candidate_indices(candidate)
    start_index = max(0, min(point_indices) if point_indices else 0)
    end_index = max(point_indices) if point_indices else max(len(candles) - 1, 0)
    # This extension covers already observed closed candles, never future bars.
    # Long, still-contained channels need not stop six candles after a pivot.
    # The quality gate separately checks recent containment and touch age.
    projection_end_index = max(len(candles) - 1, 0)
    upper = _boundary_line(candidate, "upper_boundary")
    lower = _boundary_line(candidate, "lower_boundary")
    if upper and lower and candidate.get("status") == "confirmed":
        margin = (
            float(_channel_containment_check(candles, candidate)["margin"])
            if candidate.get("pattern_type") == "channel"
            else 0.0
        )
        side = candidate.get("bias")
        for index in range(end_index + 1, len(candles)):
            close = _candle_value(candles[index], "close")
            if close is not None and (
                side == "bullish"
                and close > upper[0] * index + upper[1] + margin
                or side == "bearish"
                and close < lower[0] * index + lower[1] - margin
            ):
                projection_end_index = index
                break
    return {
        "start_index": start_index,
        "end_index": end_index,
        "projection_end_index": projection_end_index,
        "start_time": _candle_time(candles, start_index),
        "end_time": _candle_time(candles, end_index),
        "projection_end_time": _candle_time(candles, projection_end_index),
        "extend_policy": "observed_candles_only",
        "max_projection_bars": 0,
    }


def _candidate_indices(candidate: dict) -> list[int]:
    indices: list[int] = []
    for pivot in candidate.get("points", []):
        index = getattr(pivot, "index", None)
        if isinstance(index, int):
            indices.append(index)
    for geometry in candidate.get("geometry", []):
        for point in geometry.get("points", []):
            index = point.get("index", point.get("pivot_index"))
            if isinstance(index, int):
                indices.append(index)
    return indices


def _region_payload(
    candidate: dict, region: dict, status: str, role: str, candles, display_range
) -> dict[str, Any]:
    fill_alpha, boundary_alpha = _alphas_for(role, status)
    meta = region.get("meta_json") or {}
    points = [_contract_point(point) for point in region.get("points", [])]
    if len(points) == 4:
        # Preserve sloping edges: both the fill and its boundary lines are
        # evaluated at the same observed endpoint, rather than sliding x only.
        top = _project_line_points(points[:2], candles, display_range)
        bottom = _project_line_points([points[3], points[2]], candles, display_range)
        points = [top[0], top[-1], bottom[-1], bottom[0]]
    return {
        "polygon_points": points,
        "fill_token": meta.get("fill_token") or _fill_token_for(candidate.get("bias")),
        "fill_alpha": fill_alpha,
        "boundary_alpha": boundary_alpha,
        "closure_score": round(float(candidate.get("quality") or 0.0), 4),
    }


def _line_payloads(
    candidate: dict, candles: list, display_range: dict[str, Any]
) -> list[dict[str, Any]]:
    lines: list[dict[str, Any]] = []
    for geometry in candidate.get("geometry", []):
        meta = geometry.get("meta_json") or {}
        role = meta.get("role") or geometry.get("kind")
        if role == "pattern_region" or geometry.get("kind") == "region":
            continue
        if _contract_line_role(role) not in {"upper_boundary", "lower_boundary", "neckline"}:
            continue
        points = [_contract_point(point) for point in geometry.get("points", [])]
        if len(points) < 2:
            continue
        projected_points = _project_line_points(
            points, candles, display_range, start_index=display_range["start_index"]
        )
        lines.append(
            {
                "role": _contract_line_role(role),
                "label": _line_label(role),
                "points": projected_points,
                "style": "solid" if candidate.get("display_role") == "primary" else "dashed",
                "extend_policy": "observed_candles_only",
                "confidence": round(float(candidate.get("confidence") or 0.0), 4),
            }
        )
    return lines


def _project_line_points(
    points: list[dict[str, Any]], candles: list, display_range: dict[str, Any], *, start_index=None
) -> list[dict[str, Any]]:
    if len(points) < 2:
        return points
    first, last = points[0], points[-1]
    target_index = display_range["projection_end_index"]
    if start_index is None and target_index <= int(last.get("index") or 0):
        return points
    first_index = int(first.get("index") or 0)
    last_index = int(last.get("index") or first_index)
    if last_index == first_index:
        return points
    with localcontext() as context:
        context.prec = 34
        start, finish = Decimal(str(first["price"])), Decimal(str(last["price"]))
        slope = (finish - start) / (last_index - first_index)
        projected_price = finish + slope * (target_index - last_index)
        left_index = first_index if start_index is None else start_index
        left_price = start + slope * (left_index - first_index)
    return [
        {
            "index": left_index,
            "time": _candle_time(candles, left_index),
            "price": _price_text(left_price),
        },
        {
            "index": target_index,
            "time": _candle_time(candles, target_index),
            "price": _price_text(projected_price),
        },
    ]


def _contract_levels(candidate: dict) -> dict[str, Any]:
    levels = dict(candidate.get("levels") or {})
    if "resistance" in levels:
        levels.setdefault("breakout_confirm", levels["resistance"])
    if "support" in levels:
        levels.setdefault("breakdown_confirm", levels["support"])
    if "resistance_line" in levels:
        levels.setdefault("breakout_confirm", levels["resistance_line"])
    if "support_line" in levels:
        levels.setdefault("breakdown_confirm", levels["support_line"])
    if "neckline" in levels:
        if candidate.get("bias") == "bullish":
            levels.setdefault("breakout_confirm", levels["neckline"])
        else:
            levels.setdefault("breakdown_confirm", levels["neckline"])
    if "breakout_confirm" in levels and "breakdown_confirm" in levels:
        with localcontext() as context:
            context.prec = 34
            high, low = (
                Decimal(str(levels["breakout_confirm"])),
                Decimal(str(levels["breakdown_confirm"])),
            )
            height = abs(high - low)
            if candidate.get("bias") == "bullish":
                levels.setdefault("invalidation", low)
                levels.setdefault("stop_loss", low)
                levels.setdefault("take_profit_1", high + height)
                levels.setdefault("take_profit_2", high + height * Decimal("1.618"))
            elif candidate.get("bias") == "bearish":
                levels.setdefault("invalidation", high)
                levels.setdefault("stop_loss", high)
                levels.setdefault("take_profit_1", low - height)
                levels.setdefault("take_profit_2", low - height * Decimal("1.618"))
    return _decimal_levels(levels)


def _contract_explanation(
    candidate: dict, status: str, bias: str, levels: dict[str, Any]
) -> dict[str, Any]:
    reasons = [str(item) for item in candidate.get("reasons", []) if item]
    status_text = {
        "forming": "\u5f62\u6001\u5f62\u6210\u4e2d",
        "near_breakout": "\u63a5\u8fd1\u7a81\u7834",
        "breakout_confirmed": "\u5411\u4e0a\u7a81\u7834\u5df2\u786e\u8ba4",
        "breakdown_confirmed": "\u5411\u4e0b\u8dcc\u7834\u5df2\u786e\u8ba4",
        "invalidated": "\u5f62\u6001\u5df2\u5931\u6548",
        "expired": "\u5f62\u6001\u5df2\u8fc7\u671f",
    }.get(status, "\u5f62\u6001\u89c2\u5bdf\u4e2d")
    bias_text = {
        "bullish": "\u504f\u591a",
        "bearish": "\u504f\u7a7a",
        "neutral": "\u4e2d\u6027",
        "mixed": "\u6df7\u5408",
    }.get(bias, "\u4e2d\u6027")
    summary = f"{_contract_display_name(candidate)}\uff1a{status_text}\uff0c\u65b9\u5411\u503e\u5411\u4e3a{bias_text}\u3002"
    key_levels = []
    for key, label in [
        ("breakout_confirm", "\u7a81\u7834\u786e\u8ba4\u4f4d"),
        ("breakdown_confirm", "\u8dcc\u7834\u786e\u8ba4\u4f4d"),
        ("invalidation", "\u5931\u6548\u4f4d"),
        ("stop_loss", "\u6b62\u635f\u4f4d"),
        ("take_profit_1", "\u7b2c\u4e00\u6b62\u76c8\u4f4d"),
        ("take_profit_2", "\u7b2c\u4e8c\u6b62\u76c8\u4f4d"),
    ]:
        if key in levels:
            key_levels.append({"key": key, "label": label, "value": levels[key]})
    return {
        "summary": summary,
        "status_text": status_text,
        "direction_text": bias_text,
        "evidence": reasons[:3],
        "key_levels": key_levels,
        "tooltip": _tooltip_text(candidate, status_text, bias_text, key_levels),
    }


def _tooltip_text(
    candidate: dict, status_text: str, bias_text: str, key_levels: list[dict[str, Any]]
) -> str:
    levels_text = "\uff1b".join(f"{item['label']} {item['value']}" for item in key_levels[:4])
    score = candidate.get("score_breakdown") or {}
    touch = score.get("touch_score", "-")
    fit = score.get("fit_score", "-")
    return (
        f"{_contract_display_name(candidate)}\uff5c{status_text}\uff5c{bias_text}\uff5c"
        f"\u7f6e\u4fe1\u5ea6 {round(float(candidate.get('confidence') or 0.0), 2)}\uff5c"
        f"\u89e6\u78b0 {touch}\uff5c\u62df\u5408 {fit}"
        + (f"\uff5c{levels_text}" if levels_text else "")
    )


def _contract_display_name(candidate: dict) -> str:
    if (
        candidate.get("pattern_type") == "channel" or candidate.get("contraction")
    ) and candidate.get("display_name"):
        return str(candidate["display_name"])
    pattern_type = _contract_pattern_type(candidate.get("pattern_type"))
    mapping = {
        "rectangle": "\u77e9\u5f62\u6574\u7406",
        "ascending_triangle": "\u4e0a\u5347\u4e09\u89d2\u5f62",
        "descending_triangle": "\u4e0b\u964d\u4e09\u89d2\u5f62",
        "symmetrical_triangle": "\u5bf9\u79f0\u4e09\u89d2\u5f62",
        "rising_wedge": "\u4e0a\u5347\u6954\u5f62",
        "falling_wedge": "\u4e0b\u964d\u6954\u5f62",
        "channel": "\u4ef7\u683c\u901a\u9053",
        "double_top": "\u53cc\u9876",
        "double_bottom": "\u53cc\u5e95",
    }
    return mapping.get(pattern_type, str(candidate.get("display_name") or pattern_type))


def _contract_point(point: dict[str, Any]) -> dict[str, Any]:
    return {
        "index": int(point.get("index", point.get("pivot_index", 0)) or 0),
        "time": point.get("time")
        or point.get("ts")
        or point.get("timestamp")
        or point.get("ts_open"),
        "price": _price_text(point.get("price", point.get("value", 0))),
    }


def _alphas_for(role: str, status: str) -> tuple[float, float]:
    if status in {"invalidated", "expired"}:
        return INVALIDATED_FILL_ALPHA, INVALIDATED_BOUNDARY_ALPHA
    if role == "primary":
        return PRIMARY_FILL_ALPHA, PRIMARY_BOUNDARY_ALPHA
    return CANDIDATE_FILL_ALPHA, CANDIDATE_BOUNDARY_ALPHA


def _fill_token_for(bias: Any) -> str:
    return {
        "bullish": "patternBullish",
        "bearish": "patternBearish",
        "neutral": "patternNeutral",
        "mixed": "patternMixed",
    }.get(str(bias or "neutral"), "patternNeutral")


def _contract_line_role(role: Any) -> str:
    mapping = {
        "resistance": "upper_boundary",
        "support": "lower_boundary",
        "upper_boundary": "upper_boundary",
        "lower_boundary": "lower_boundary",
        "neckline": "neckline",
    }
    return mapping.get(str(role), str(role or "boundary"))


def _line_label(role: Any) -> str:
    return {
        "resistance": "上边界",
        "support": "下边界",
        "upper_boundary": "上边界",
        "lower_boundary": "下边界",
        "neckline": "颈线",
    }.get(str(role), "边界")


def _candle_value(candle: Any, key: str) -> float | None:
    raw = candle.get(key) if isinstance(candle, dict) else getattr(candle, key, None)
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _candle_time(candles: list, index: int) -> str | None:
    if not candles:
        return None
    safe_index = max(0, min(index, len(candles) - 1))
    candle = candles[safe_index]
    value = candle.get("ts_open") if isinstance(candle, dict) else getattr(candle, "ts_open", None)
    return (
        value.isoformat()
        if hasattr(value, "isoformat")
        else str(value)
        if value is not None
        else None
    )


def _point_at_index(candles: list, index: int, price: float, label: str) -> dict[str, Any]:
    return {
        "index": index,
        "pivot_index": index,
        "ts": _candle_time(candles, index),
        "time": _candle_time(candles, index),
        "price": price,
        "label": label,
    }


def _make_structure_geometry(
    instrument_id: str, timeframe: str, geo_dict: dict, pattern_dict: dict
) -> StructureGeometry:
    pattern_type = pattern_dict["pattern_type"]
    status = pattern_dict["status"]
    confidence_val = pattern_dict["confidence"]

    meta_json = dict(geo_dict.get("meta_json", {}))
    meta_json.update(
        {
            "pattern_type": pattern_type,
            "confidence": confidence_val,
        }
    )

    geometry_id = build_structure_id(
        "classic", timeframe, pattern_type, geo_dict.get("kind"), uuid4().hex[:8]
    )

    return StructureGeometry(
        geometry_id=geometry_id,
        instrument_id=instrument_id,
        timeframe=timeframe,
        snapshot_version="pending",
        system="classic",
        kind=geo_dict.get("kind", pattern_type),
        status=status,
        visible=True,
        points_json=[
            {**point, "price": _price_text(point["price"])} for point in geo_dict.get("points", [])
        ],
        labels_json=geo_dict.get("labels", [pattern_dict.get("display_name", "")]),
        meta_json=meta_json,
        created_at=datetime.now(timezone.utc),
    )


def _make_active_item(
    instrument_id: str, timeframe: str, pattern_dict: dict
) -> StructureActiveItem:
    pattern_type = pattern_dict["pattern_type"]
    status = pattern_dict["status"]
    generated_at = datetime.now(timezone.utc)

    structure_id = build_structure_id("classic", timeframe, pattern_type, uuid4().hex[:8])

    return StructureActiveItem(
        structure_id=structure_id,
        instrument_id=instrument_id,
        timeframe=timeframe,
        snapshot_version="pending",
        system="classic",
        structure_type=pattern_type,
        display_name=pattern_dict["display_name"],
        lifecycle_status=status,
        directional_bias=pattern_dict["bias"],
        confidence=to_decimal(pattern_dict["confidence"]),
        event_ts=generated_at,
        confirmation_ts=generated_at if status == "confirmed" else None,
        invalidation_ts=None,
        summary=pattern_dict["reasons"][0] if pattern_dict["reasons"] else "",
        reasoning_json=pattern_dict["reasons"],
        key_levels_json=_decimal_levels(pattern_dict["levels"]),
        payload_json={"pattern": pattern_type},
        is_active=True,
    )


def _pt(p: Pivot, label: str | None = None, price: float | None = None) -> dict:
    return {
        "ts": p.ts.isoformat(),
        "price": p.price if price is None else price,
        "label": label or p.kind,
        "pivot_index": p.index,
    }


def _price_text(value) -> str:
    """Serialize estimated geometry as decimal text, without a cent-size tick.

    The legacy line fit remains approximate. This preserves its available
    precision; it does not turn a fitted boundary into an exact traded price.
    """
    number = Decimal(str(value))
    if not number.is_finite():
        raise ValueError("classic_geometry_price_not_finite")
    text = format(number, "f")
    return (text.rstrip("0").rstrip(".") if "." in text else text) if number else "0"


def _decimal_levels(levels: dict) -> dict:
    return {
        key: _price_text(value) if isinstance(value, (float, int, Decimal)) else value
        for key, value in levels.items()
    }


def _line_points(left: Pivot, right: Pivot, price: float, label: str) -> list[dict]:
    return [_pt(left, label, price), _pt(right, label, price)]


def _adaptive_tolerance(candles: list) -> float:
    recent = candles[-60:]
    closes = [to_float(c.close) for c in recent if to_float(c.close) > 0]
    if len(closes) < 5:
        return 0.018
    near_range = (
        (max(closes[-20:]) - min(closes[-20:])) / (sum(closes[-20:]) / 20)
        if len(closes) >= 20
        else 0.0
    )
    ranges = [(to_float(c.high) - to_float(c.low)) / (to_float(c.close) or 1.0) for c in recent]
    avg_range = sum(ranges) / max(len(ranges), 1)
    window_range = (max(closes) - min(closes)) / (sum(closes) / len(closes))
    base = max(0.012, avg_range * 0.8, window_range * 0.12)
    relaxed = clamp(base * 1.20 if near_range > 0.04 else base, 0.012, 0.040)
    return relaxed


def _local_tolerance(price_a: float, price_b: float, neckline: float) -> float:
    avg_price = (abs(price_a) + abs(price_b) + abs(neckline)) / 3.0 or 1.0
    pattern_height = abs(((price_a + price_b) / 2.0) - neckline) / avg_price
    return clamp(max(0.006, min(0.035, pattern_height * 0.35)), 0.006, 0.035)


def _pattern_quality(delta: float, tolerance: float, confirmed: bool) -> float:
    tolerance = max(tolerance, 0.0001)
    base = 0.82 - (delta / tolerance) * 0.28
    if confirmed:
        base += 0.08
    return clamp(base, 0.35, 0.95)


def _recent_pairs(pivots: list[Pivot]) -> list[tuple[Pivot, Pivot]]:
    pairs = []
    window = max(7, len(pivots) // 3)
    recent = pivots[-window:]
    for i in range(len(recent) - 1):
        for j in range(i + 1, len(recent)):
            if 3 <= recent[j].index - recent[i].index <= 120:
                pairs.append((recent[i], recent[j]))
    return list(reversed(pairs))
