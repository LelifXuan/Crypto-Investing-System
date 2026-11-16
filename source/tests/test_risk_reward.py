"""Risk/reward uses plan geometry, not an invented win probability."""

import pytest

from app.services.strategy_signal.risk_reward import compute_risk_reward, risk_reward_score


@pytest.mark.parametrize(
    ("rr", "expected"),
    [(None, 0), (-1, 0), (0, 0), (0.9, 20), (1.0, 40), (1.5, 60), (2.0, 80), (3.0, 90)],
)
def test_risk_reward_score_uses_documented_ratio_brackets(rr, expected):
    assert risk_reward_score(rr) == expected


def test_long_short_ratio_uses_entry_stop_and_target():
    assert compute_risk_reward("long", 100, 96, 106) == 1.5
    assert compute_risk_reward("short", 100, 104, 94) == 1.5
    assert compute_risk_reward("long", 100, 101, 106) is None
    assert compute_risk_reward("short", 100, 99, 94) is None
    assert compute_risk_reward("long", None, 96, 106) is None
