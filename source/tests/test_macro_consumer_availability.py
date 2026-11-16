from types import SimpleNamespace

from app.services.gold_macro_adapter import macro_overview_to_gold_macro
from app.services.strategy_unified.macro_regime import MacroRegimeEngine


def context(payload, *, event=None):
    return {
        "1d": SimpleNamespace(
            macro_overview=payload,
            macro_features={},
            event_features=event or {},
            cache_meta={"cache_state": "fresh"},
        )
    }


def test_unavailable_macro_survives_gold_and_strategy_adapters():
    payload = {
        "status": "unavailable",
        "regime_key": "unavailable",
        "total_score": 50,
        "layers": [{"layer_key": "rates_policy", "score": 50, "effective_count": 0}],
    }
    gold = macro_overview_to_gold_macro(payload)
    assert gold["total_score"] is None and gold["rates_policy_score"] is None
    assert gold["status"] == "unavailable"
    dimension = MacroRegimeEngine().compute(context(payload))
    assert dimension.state == "DATA_MISSING"
    assert dimension.bias == "UNKNOWN" and dimension.score is None
    assert dimension.confidence == 0


def test_genuine_neutral_and_zero_are_different_from_unavailable():
    neutral = MacroRegimeEngine().compute(context({"total_score": 50, "regime_key": "neutral"}))
    assert neutral.state == "MACRO_NEUTRAL" and neutral.score == 50
    zero = {
        "total_score": 0,
        "regime_key": "risk_off",
        "layers": [{"layer_key": "rates_policy", "score": 0, "effective_count": 1}],
    }
    assert macro_overview_to_gold_macro(zero)["total_score"] == 0
    assert macro_overview_to_gold_macro(zero)["rates_policy_score"] == 0
    assert MacroRegimeEngine().compute(context(zero)).score == 0
    qualitative = MacroRegimeEngine().compute(context({"regime_key": "risk_on"}))
    assert qualitative.bias == "LONG" and qualitative.score is None


def test_verified_event_lock_remains_independent_of_missing_macro_score():
    dimension = MacroRegimeEngine().compute(
        context({"status": "unavailable"}, event={"event_window_state": "locked"})
    )
    assert dimension.state == "EVENT_LOCKED"
