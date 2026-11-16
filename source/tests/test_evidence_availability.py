import pytest

from app.core.evidence_availability import finite_score, macro_judgement_available


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {},
        {"status": "unavailable", "total_score": 50},
        {"regime_key": "unavailable", "operation_bias": "unavailable", "total_score": None},
        {"total_score": 50, "data_completeness": {"effective_count": 0}},
        {"total_score": 70, "confidence": "unavailable"},
        {"total_score": "NaN"},
        {"total_score": "Infinity"},
    ],
)
def test_missing_macro_does_not_become_neutral_or_directional(payload):
    assert not macro_judgement_available(payload)


def test_zero_and_stale_real_evidence_are_preserved():
    assert finite_score(0) == 0
    assert macro_judgement_available({"status": "stale", "total_score": 0})
    assert macro_judgement_available(
        {"total_score": 50, "data_completeness": {"effective_count": 1}}
    )
    assert macro_judgement_available({"regime_key": "risk_off"})
    assert finite_score(None) is None
