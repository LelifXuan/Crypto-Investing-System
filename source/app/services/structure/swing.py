from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from .common import (
    DetectionBundle,
    Pivot,
    ScoreBundle,
    ScoringConfig,
    StructureActiveItem,
    StructureEvent,
    StructureGeometry,
    build_structure_dedupe_key,
    build_structure_id,
    clamp,
    direction_from_score,
    event_name,
    isoformat,
    parse_timeframe_hours,
    to_decimal,
)
from .pivots import detect_pivots
from .swing_math import (
    SWING_FORMULA_VERSION,
    candle_close_at,
    measure,
    price_text,
    validated_pivot_point,
)

UTC = timezone.utc


def pivot_lag_bars(candles, pivots):
    if not pivots or not candles or len(candles) <= 1:
        return 0
    return len(candles) - 1 - pivots[-1].index


class SwingScorer:
    def __init__(self, config: ScoringConfig) -> None:
        self.config = config

    def detect(
        self,
        instrument_id: str,
        timeframe: str,
        candles: list,
        pivots: list[Pivot] | None = None,
    ) -> DetectionBundle:
        generated_at = candles[-1].ts_open if candles else datetime.now(timezone.utc)
        if pivots is None:
            preflight = measure(candles, [], timeframe)
            pivots = (
                detect_pivots(candles) if preflight["availability"] == "insufficient_sample" else []
            )
        measured = measure(candles, pivots, timeframe)
        availability = measured["availability"]
        metadata = {
            "availability": availability,
            "formula_version": SWING_FORMULA_VERSION,
            "status": "observed" if availability == "ready" else "unavailable",
            "pivot_count": len(measured["points"]),
            "score_uses_provisional_tail": False,
            "anchor_basis": "source_candle_validated_detector_pivots",
            "measurement_is_break_confirmation": False,
        }
        geometry = (
            self._build_geometry(instrument_id, timeframe, candles, pivots, generated_at)
            if availability
            in {
                "ready",
                "insufficient_sample",
                "invalid_anchors",
                "degenerate_range",
            }
            else []
        )
        if availability != "ready":
            reason = {
                "insufficient_sample": "已确认摆动锚点或完整K线不足，暂不判断摆动方向。",
                "degenerate_range": "近期价格区间退化，暂不判断摆动方向。",
                "discontinuous_history": "K线历史不连续，暂不比较摆动结构。",
                "invalid_anchors": "摆动锚点尚不能完整核对，暂不判断方向。",
                "ambiguous_anchor_order": "摆动锚点先后关系不明确，暂不判断方向。",
            }.get(availability, "摆动数据暂不可核验，方向待确认。")
            return DetectionBundle(
                score=ScoreBundle(
                    system="swing",
                    direction="unavailable",
                    direction_score=0.0,
                    confidence=0.0,
                    quality=0.0,
                    freshness=0.0,
                    top_reasons=[reason],
                    metadata=metadata,
                ),
                geometry=geometry,
            )
        direction_score = measured["direction_score"]
        confidence = clamp(
            0.40 + min(len(pivots), 10) * 0.04 + abs(direction_score) * 0.20, 0.05, 0.95
        )
        quality = clamp(0.45 + measured["symmetry"] * 0.20 + measured["room"] * 0.35, 0.10, 1.0)
        freshness = self._freshness(
            timeframe,
            pivots[-1].ts if pivots else generated_at,
            generated_at,
        )
        lag_bars = pivot_lag_bars(candles, pivots) if pivots and candles else 0
        cap_config = {"1h": 4, "4h": 4, "1d": 5, "1w": 2, "30d": 2}
        max_lag = cap_config.get(timeframe, 4)
        lag = pivot_lag_bars(candles, pivots) if pivots else 0
        if lag > max_lag * 2:
            freshness = clamp(min(freshness, 0.55), 0.20, 1.0)
        elif lag > max_lag:
            freshness = clamp(min(freshness, 0.72), 0.20, 1.0)
        bias = direction_from_score(direction_score)
        top_reasons = self._top_reasons(
            bias,
            measured["higher_highs"],
            measured["higher_lows"],
            measured["lower_highs"],
            measured["lower_lows"],
            measured["displacement"],
        )
        score = ScoreBundle(
            system="swing",
            direction=bias,
            direction_score=direction_score,
            confidence=confidence,
            quality=quality,
            freshness=freshness,
            evidence_count=len(pivots),
            top_reasons=top_reasons,
            conflict_flags=["swing_range"] if abs(direction_score) < 0.12 else [],
            metadata={
                **metadata,
                "close_displacement_state": measured["close_displacement_state"],
                "regime_hint": "trend" if abs(direction_score) >= 0.35 else "balance",
                "pivot_count": len(pivots),
                "lag_bars": lag_bars,
                "has_live_leg": lag_bars > 0,
                "score_uses_provisional_tail": False,
            },
        )
        structure_type = (
            "trend_up" if bias == "bullish" else "trend_down" if bias == "bearish" else "range"
        )
        # The observed sequence is not a closed break/retest confirmation.
        # Identity follows exact anchors, never a transient score or random ID.
        structure_id = build_structure_id(
            "swing",
            SWING_FORMULA_VERSION,
            instrument_id,
            timeframe,
            *[f"{point['ts']}:{point['label']}:{point['price']}" for point in measured["points"]],
        )
        observed_at = candle_close_at(generated_at, timeframe)
        active_items = [
            StructureActiveItem(
                structure_id=structure_id,
                instrument_id=instrument_id,
                timeframe=timeframe,
                snapshot_version="pending",
                system="swing",
                structure_type=structure_type,
                display_name={"bullish": "上升摆动", "bearish": "下降摆动"}.get(
                    bias,
                    "震荡摆动",
                ),
                lifecycle_status="observed",
                directional_bias=bias,
                confidence=to_decimal(confidence),
                event_ts=observed_at,
                confirmation_ts=None,
                invalidation_ts=None,
                summary=top_reasons[0] if top_reasons else "摆动结构待确认",
                reasoning_json=top_reasons,
                key_levels_json={"last_close": price_text(candles[-1].close)},
                payload_json={
                    "pivot_count": len(pivots),
                    "formula_version": SWING_FORMULA_VERSION,
                    "anchors": measured["points"],
                },
                is_active=True,
            )
        ]
        events = [
            StructureEvent(
                event_id=f"evt:{uuid4().hex}",
                instrument_id=instrument_id,
                timeframe=timeframe,
                system="swing",
                event_name=event_name("swing", structure_type, "observed"),
                structure_id=active_items[0].structure_id,
                bias=bias,
                status="observed",
                confidence=to_decimal(confidence),
                anchor_bar_ts=pivots[-1].ts if pivots else generated_at,
                confirmation_bar_ts=None,
                event_ts=observed_at,
                detection_ts=datetime.now(timezone.utc),
                dedupe_key=build_structure_dedupe_key(
                    "swing",
                    SWING_FORMULA_VERSION,
                    structure_id,
                    isoformat(observed_at),
                    instrument_id,
                    timeframe,
                    structure_type,
                    pivots[-1].kind if pivots else None,
                    isoformat(pivots[-1].ts if pivots else generated_at),
                ),
                payload_json={"top_reasons": top_reasons, "direction_score": direction_score},
            )
        ]
        return DetectionBundle(
            score=score,
            active_items=active_items,
            geometry=geometry,
            events=events,
        )

    def _build_geometry(
        self,
        instrument_id: str,
        timeframe: str,
        candles: list,
        pivots: list[Pivot],
        generated_at: datetime,
    ) -> list[StructureGeometry]:
        if len(pivots) < 2:
            return []
        validated_points: list[dict] = []
        validation_errors: list[dict[str, object]] = []
        for pivot in pivots[-12:]:
            point, error = self._validated_pivot_point(pivot, candles)
            if point is not None:
                validated_points.append(point)
            elif error is not None:
                validation_errors.append(error)
        if len(validated_points) < 2:
            return []
        geometry = [
            StructureGeometry(
                geometry_id=build_structure_id("swing", timeframe, "zigzag"),
                instrument_id=instrument_id,
                timeframe=timeframe,
                snapshot_version="pending",
                system="swing",
                kind="zigzag",
                status="confirmed",
                visible=True,
                points_json=validated_points,
                labels_json=["zigzag"],
                meta_json={
                    "role": "swing_zigzag",
                    "pivot_count": len(pivots),
                    "validated_point_count": len(validated_points),
                    "invalid_point_count": len(validation_errors),
                    "geometry_validation": "valid" if not validation_errors else "partial",
                    "validation_errors": validation_errors,
                    "extend_to_latest": False,
                },
                created_at=generated_at,
            )
        ]
        if pivots and candles:
            last_pivot = pivots[-1]
            validated_last_pivot, _ = self._validated_pivot_point(last_pivot, candles)
            latest_idx = len(candles) - 1
            lag_bars = latest_idx - last_pivot.index
            if lag_bars > 0 and validated_last_pivot is not None:
                latest = candles[-1]
                geometry.append(
                    StructureGeometry(
                        geometry_id=build_structure_id("swing", timeframe, "live-leg"),
                        instrument_id=instrument_id,
                        timeframe=timeframe,
                        snapshot_version="pending",
                        system="swing",
                        kind="swing_live_leg",
                        status="provisional",
                        visible=True,
                        points_json=[
                            validated_last_pivot,
                            {
                                "ts": latest.ts_open.isoformat(),
                                "price": price_text(latest.close),
                                "label": "latest_close",
                                "index": latest_idx,
                                "confirmed": False,
                            },
                        ],
                        labels_json=["provisional live swing leg"],
                        meta_json={
                            "role": "swing_live_leg",
                            "pivot_count": len(pivots),
                            "last_confirmed_index": last_pivot.index,
                            "latest_index": latest_idx,
                            "lag_bars": lag_bars,
                            "lag_ratio": round(lag_bars / max(len(candles) - 1, 1), 4),
                            "extend_to_latest": False,
                            "provisional": True,
                            "score_uses_provisional_tail": False,
                            "display_hint": "虚线尾段为最新收盘观察线，不参与确认评分。",
                        },
                        created_at=generated_at,
                    )
                )
        return geometry

    @staticmethod
    def _validated_pivot_point(
        pivot: Pivot,
        candles: list,
    ) -> tuple[dict | None, dict[str, object] | None]:
        return validated_pivot_point(pivot, candles)

    def _freshness(self, timeframe: str, signal_ts: datetime, latest_ts: datetime) -> float:
        age_hours = max((latest_ts - signal_ts).total_seconds() / 3600.0, 0.0)
        window = self.config.freshness_windows.get(timeframe, 12) * parse_timeframe_hours(timeframe)
        return clamp(1.0 - age_hours / max(window, 1.0), 0.2, 1.0)

    def _top_reasons(
        self,
        bias: str,
        higher_highs: int,
        higher_lows: int,
        lower_highs: int,
        lower_lows: int,
        break_strength: float,
    ) -> list[str]:
        if bias == "bullish":
            return [
                f"更高高点 {higher_highs} 次，更高低点 {higher_lows} 次。",
                f"近期收盘净位移/区间为 {break_strength:.2f}；摆动偏上行，不代表已确认突破。",
            ]
        if bias == "bearish":
            return [
                f"更低高点 {lower_highs} 次，更低低点 {lower_lows} 次。",
                f"近期收盘净位移/区间为 {break_strength:.2f}；摆动偏下行，不代表已确认跌破。",
            ]
        return [
            "摆动高低点暂未形成清晰趋势。",
            "等待后续 K 线给出 BOS 或 CHoCH 确认。",
        ]
