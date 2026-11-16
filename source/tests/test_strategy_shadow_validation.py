from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from app.services.strategy_unified.shadow_validation import ShadowValidationService


def _row(index: int, *, mode: str, direction: str, return_value: str):
    decision = SimpleNamespace(
        decision_ts=datetime(2026, 1, 1, tzinfo=UTC) + timedelta(hours=4 * index),
        direction=direction,
        confidence_score=Decimal("70"),
        payload_json={"evaluation_mode": mode, "safety_gate_passed": True},
    )
    outcome = SimpleNamespace(
        bars_6_return=Decimal(return_value) + Decimal("0.001"),
        attribution_json={
            "outcome_version": "shadow-outcome-v3",
            "cost_assumption": {
                "kind": "combined_round_trip_fraction",
                "fraction": "0.001",
                "net_return": return_value,
            },
        },
    )
    return decision, outcome


def test_shadow_metrics_do_not_treat_overlapping_observations_as_equity() -> None:
    rows = [
        _row(0, mode="shadow", direction="LONG", return_value="0.02"),
        _row(1, mode="shadow", direction="SHORT", return_value="-0.01"),
        _row(2, mode="shadow", direction="SHORT", return_value="0.03"),
    ]

    metrics = ShadowValidationService._metrics(rows)

    assert metrics["evaluated_decisions"] == 3
    assert metrics["direction_hit_rate"] == 0.666667
    assert metrics["brier_score"] is None  # Evidence quality is not a probability.
    assert metrics["max_drawdown"] is None
    assert metrics["reversal_count"] == 1


def test_direction_hit_uses_gross_price_move_not_assumed_cost() -> None:
    metrics = ShadowValidationService._metrics(
        [_row(0, mode="shadow", direction="LONG", return_value="-0.0005")]
    )
    assert metrics["direction_hit_rate"] == 1
    assert metrics["net_expected_return"] == -0.0005
