"""Leverage history must carry derivative evidence, including real small rates."""

from copy import deepcopy

from test_btc_derivatives_chart_consolidation import _inputs
from test_btc_history_inputs import AS_OF, inputs

from app.services.btc_derivatives.chart_builder import build_consolidated_dashboard_charts
from app.services.btc_derivatives.sources.history_inputs import normalize_binance_history


def test_settled_rate_exists_without_z_baseline_and_legacy_rate_is_not_promoted():
    facts = normalize_binance_history(inputs(), as_of=AS_OF)
    rows = [
        row for row in facts if row["funding_rate"] is not None and row["funding_zscore"] is None
    ]
    before = deepcopy(rows)
    chart = build_consolidated_dashboard_charts(**(_inputs() | {"price_history": rows}))["charts"][
        "leverage_pressure_timeline"
    ]
    series = {row["label"]: row for row in chart["datasets"]}
    assert any(value is not None for value in series["Funding Rate"]["data"])
    assert all(value is None for value in series["Funding Z"]["data"])
    assert series["Funding Rate"]["y_axis_id"] == "y_funding_rate"
    assert series["Funding Rate"]["value_format"] == "percent"
    assert rows == before
    legacy = [{"timestamp": "2026-09-05", "spot_price": "81000", "funding_rate": "0.001"}]
    old = build_consolidated_dashboard_charts(**(_inputs() | {"price_history": legacy}))["charts"][
        "leverage_pressure_timeline"
    ]
    assert next(s for s in old["datasets"] if s["label"] == "Funding Rate")["data"] == [None]
