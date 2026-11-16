"""Stress verdicts distinguish exercised controls from missing fixture data."""

import pytest
from stress_test import _check_action_coverage


@pytest.mark.parametrize("fixtures,expected", [(True, "FAIL"), (False, "WARN")])
def test_missing_matrix_is_not_a_pass(fixtures, expected):
    result = {
        "verdict": "PASS",
        "issues": [],
        "actions": [{"label": "matrix", "status": "matrix-cells-not-found"}],
    }
    _check_action_coverage(result, {"actions": [{"label": "matrix"}]}, fixtures=fixtures)
    assert result["verdict"] == expected
    assert "matrix-cells-not-found" in result["issues"][0]


def test_disabled_retries_are_allowed_after_a_real_success():
    result = {
        "verdict": "PASS",
        "issues": [],
        "actions": [
            {"label": "refresh[0]", "ok": True},
            {"label": "refresh", "status": "skipped-disabled[9/10]"},
        ],
    }
    _check_action_coverage(result, {"actions": [{"label": "refresh"}]}, fixtures=True)
    assert result["verdict"] == "PASS"
    assert result["issues"] == []


def test_fixture_selection_disappearing_during_stress_is_a_failure():
    result = {
        "verdict": "PASS",
        "issues": [],
        "actions": [
            {"label": "selection[0]", "ok": True},
            {"label": "selection[1]", "status": "selection-no-longer-visible"},
        ],
    }
    _check_action_coverage(result, {"actions": [{"label": "selection"}]}, fixtures=True)
    assert result["verdict"] == "FAIL"
    assert "selection-no-longer-visible" in result["issues"][0]


def test_all_disabled_actions_do_not_prove_coverage():
    result = {
        "verdict": "PASS",
        "issues": [],
        "actions": [{"label": "refresh", "status": "skipped-disabled[3/3]"}],
    }
    _check_action_coverage(result, {"actions": [{"label": "refresh"}]}, fixtures=True)
    assert result["verdict"] == "FAIL"
    assert "no successful action" in result["issues"][0]
