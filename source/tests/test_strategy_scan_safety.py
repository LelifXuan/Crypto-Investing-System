"""Cached scan reads must not promote malformed executable prices."""

from copy import deepcopy

from app.services.strategy_unified.scan_safety import guard_scan_execution


def _item(**changes):
    value = {
        "instrument_id": "btc-usdt-perp",
        "cache_state": "fresh",
        "qualified": True,
        "direction": "SHORT",
        "direction_label": "做空",
        "entry_zone": ["79000", "80000"],
        "stop_loss": "85000",
        "take_profit_1": "70000",
        "horizon_target": "60000",
        "position_cap": "standard",
        "leverage_hint": "2x",
        "score": 90,
        "qualification_reasons": [],
    }
    value.update(changes)
    return value


def test_bad_entry_is_withdrawn_while_valid_plan_and_source_are_retained():
    bad = _item(entry_zone=[None, "80000"])
    good = _item(instrument_id="eth-usdt-perp")
    payload = {"matrix": [bad, good], "ranked": [bad, good], "cache_meta": {}}
    original = deepcopy(payload)
    projected = guard_scan_execution(payload)
    assert payload == original
    assert projected["matrix"][0]["qualified"] is False
    assert projected["matrix"][0]["entry_zone"] == []
    assert projected["matrix"][0]["risk_reward"] is None
    assert projected["matrix"][1] == good
    assert projected["ranked"] == [good]


def test_stale_plan_keeps_historical_direction_without_permission():
    stale = _item(cache_state="stale")
    projected = guard_scan_execution({"matrix": [stale], "ranked": [stale]})
    cell = projected["matrix"][0]
    assert cell["cache_state"] == "stale"
    assert cell["direction"] == "SHORT"
    assert cell["qualified"] is False
    assert cell["entry_zone"] == []
    assert "data_not_fresh" in cell["qualification_reasons"]
    assert projected["ranked"] == []
