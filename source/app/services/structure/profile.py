from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from .common import (
    DetectionBundle,
    ScoreBundle,
    StructureActiveItem,
    StructureEvent,
    StructureGeometry,
    build_structure_dedupe_key,
    build_structure_id,
    clamp,
    direction_from_score,
    event_name,
    isoformat,
    to_decimal,
)
from .profile_math import (
    PROFILE_FORMULA_VERSION,
    build_profile,
)
from .profile_math import _continuous_value_area as _continuous_value_area

UTC = timezone.utc


class ProfileScorer:
    def detect(self, instrument_id: str, timeframe: str, candles: list) -> DetectionBundle:
        generated_at = candles[-1].ts_open if candles else datetime.now(timezone.utc)
        profile = build_profile(candles, timeframe=timeframe)
        if profile["availability"] != "ready":
            return DetectionBundle(
                score=ScoreBundle(
                    system="profile",
                    direction="unavailable",
                    direction_score=0.0,
                    confidence=0.0,
                    quality=0.0,
                    freshness=0.0,
                    top_reasons=profile["reasons"],
                    metadata={
                        "availability": profile["availability"],
                        "formula_version": PROFILE_FORMULA_VERSION,
                    },
                )
            )
        bias = (
            direction_from_score(profile["direction_score"])
            if profile["direction_available"]
            else "unavailable"
        )
        confidence = (
            clamp(0.42 + profile["structure_strength"] * 0.45, 0.08, 0.92)
            if profile["direction_available"]
            else 0.0
        )
        quality = clamp(
            0.45 + profile["bucket_quality"] * 0.35 + (profile["imbalance"] or 0) * 0.20,
            0.10,
            1.0,
        )
        # The folded system card has two lines: retain both the observation
        # (including half-window migration) and the approximation's meaning.
        reasons = [" ".join(profile["reasons"][:-1]), profile["approximation"]]
        score = ScoreBundle(
            system="profile",
            direction=bias,
            direction_score=profile["direction_score"],
            confidence=confidence,
            quality=quality,
            freshness=clamp(profile["freshness"], 0.20, 1.0),
            evidence_count=profile["positive_volume_candles"],
            top_reasons=reasons,
            conflict_flags=["balance_state"] if profile["balance_score"] >= 0.60 else [],
            metadata={
                "availability": "ready",
                "formula_version": PROFILE_FORMULA_VERSION,
                "status": "observed",
                "direction_availability": "ready"
                if profile["direction_available"]
                else "ambiguous_poc",
                "regime_hint": "balance" if profile["balance_score"] >= 0.60 else "transition",
                "balance_score": profile["balance_score"],
                **({"imbalance": profile["imbalance"]} if profile["imbalance"] is not None else {}),
            },
        )
        structure_type = profile["structure_type"]
        structure_id = build_structure_id("profile", timeframe, structure_type)
        active_item = StructureActiveItem(
            structure_id=structure_id,
            instrument_id=instrument_id,
            timeframe=timeframe,
            snapshot_version="pending",
            system="profile",
            structure_type=structure_type,
            display_name=profile["display_name"],
            lifecycle_status="observed",
            directional_bias=bias,
            confidence=to_decimal(confidence),
            event_ts=generated_at,
            confirmation_ts=None,
            invalidation_ts=None,
            summary=reasons[0],
            reasoning_json=reasons,
            key_levels_json={"poc": profile["poc"], "vah": profile["vah"], "val": profile["val"]},
            payload_json=profile,
            is_active=True,
        )
        points = _profile_points(candles, generated_at, profile)
        geometry = [
            StructureGeometry(
                geometry_id=build_structure_id("profile", timeframe, "levels"),
                instrument_id=instrument_id,
                timeframe=timeframe,
                snapshot_version="pending",
                system="profile",
                kind="value_area",
                status="observed",
                visible=True,
                points_json=points,
                labels_json=["POC", "VAH", "VAL"],
                meta_json={"poc": profile["poc"], "vah": profile["vah"], "val": profile["val"]},
                created_at=generated_at,
            )
        ]
        event = StructureEvent(
            event_id=f"evt:{uuid4().hex}",
            instrument_id=instrument_id,
            timeframe=timeframe,
            system="profile",
            event_name=event_name("profile", profile["event_key"], "observed"),
            structure_id=structure_id,
            bias=bias,
            status="observed",
            confidence=to_decimal(confidence),
            anchor_bar_ts=generated_at,
            confirmation_bar_ts=None,
            event_ts=generated_at,
            detection_ts=datetime.now(timezone.utc),
            dedupe_key=build_structure_dedupe_key(
                "profile",
                instrument_id,
                timeframe,
                PROFILE_FORMULA_VERSION,
                profile["event_key"],
                bias,
                isoformat(profile.get("anchor_ts") or generated_at),
            ),
            payload_json={
                "levels": {"poc": profile["poc"], "vah": profile["vah"], "val": profile["val"]},
                "reasons": reasons,
                "formula_version": PROFILE_FORMULA_VERSION,
                "approximation": profile["approximation"],
            },
        )
        return DetectionBundle(
            score=score,
            active_items=[active_item],
            geometry=geometry,
            events=[event],
        )


def _profile_points(candles: list, generated_at: datetime, profile: dict) -> list[dict]:
    start_ts = (
        candles[max(len(candles) - 24, 0)].ts_open.isoformat()
        if candles
        else generated_at.isoformat()
    )
    end_ts = generated_at.isoformat()
    return [
        {
            "ts": start_ts,
            "price": profile["poc"],
            "label": "POC（并列参考）" if profile["poc_tie_count"] > 1 else "POC",
        },
        {
            "ts": end_ts,
            "price": profile["poc"],
            "label": "POC（并列参考）" if profile["poc_tie_count"] > 1 else "POC",
        },
        {"ts": end_ts, "price": profile["vah"], "label": "VAH"},
        {"ts": end_ts, "price": profile["val"], "label": "VAL"},
    ]
