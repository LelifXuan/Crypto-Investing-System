"""Exact native report parsing using preserved public provider fixtures."""

import hashlib
import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from app.integrations.coinmetrics_parser import (
    CoinMetricsSourceError,
    exact_quantity,
    row_fact,
    timestamp_ns,
)

AUDIT = Path(__file__).parent / "fixtures/coinmetrics"
REFERENCE = json.loads((AUDIT / "reference-direct.json").read_bytes())
ROWS = json.loads((AUDIT / "flows-direct.json").read_bytes())["data"]
NOW = datetime(2026, 10, 20, 1, tzinfo=UTC)


@pytest.mark.parametrize("row", ROWS)
def test_real_archived_rows_keep_native_units_review_and_first_observed(row):
    fact, raw = row_fact(row, REFERENCE, asset=row["asset"].upper(), received_at=NOW)
    assert fact.values["inflow"] == Decimal(row["FlowInExNtv"])
    assert fact.values["outflow"] == Decimal(row["FlowOutExNtv"])
    assert fact.unit == fact.asset and fact.family == "onchain"
    assert fact.quality == "reported" and fact.availability_basis == "first_observed"
    assert fact.metadata["review"]["inflow"]["status"] == "flash"
    assert fact.metadata["input_document"] == hashlib.sha256(raw).hexdigest() == fact.revision
    again, same = row_fact(row, REFERENCE, asset=fact.asset, received_at=NOW + timedelta(hours=1))
    assert same == raw and again.revision == fact.revision
    assert again.available_at != fact.available_at
    assert again.model_dump(exclude={"available_at"}) == fact.model_dump(exclude={"available_at"})
    # An unrelated asset, USD conversion or extra response field does not alter
    # an immutable normalized native-unit input or force an identity conflict.
    extra = {**row, "future_optional_field": "ignored", "FlowInExUSD": "1"}
    other, unchanged = row_fact(extra, REFERENCE, asset=fact.asset, received_at=NOW)
    assert other == fact and unchanged == raw


@pytest.mark.parametrize("bad", [1.2, True, None, "-1", "NaN", "Infinity", "1e999", "1" * 65])
def test_inexact_negative_nonfinite_or_unbounded_measurements_are_rejected(bad):
    with pytest.raises(CoinMetricsSourceError):
        exact_quantity(bad)


@pytest.mark.parametrize(
    "defect",
    [
        "asset",
        "future_report",
        "intraday_label",
        "unknown_status",
        "nanosecond_future",
        "old_review",
        "missing_metric",
        "unit",
        "duplicate_definition",
    ],
)
def test_unknown_scope_clocks_units_and_review_state_are_not_promoted(defect):
    row, reference = deepcopy(ROWS[0]), deepcopy(REFERENCE)
    if defect == "asset":
        row["asset"] = "eth"
    elif defect == "future_report":
        row["time"] = "2026-10-20T00:00:00.000000000Z"
    elif defect == "intraday_label":
        row["time"] = "2026-10-17T12:00:00Z"
    elif defect == "unknown_status":
        row["FlowInExNtv-status"] = "final"
    elif defect == "nanosecond_future":
        row["FlowInExNtv-status-time"] = "2026-10-20T01:00:00.000000001Z"
    elif defect == "old_review":
        row["FlowInExNtv-status-time"] = "2026-10-16T23:59:59Z"
    elif defect == "missing_metric":
        del row["FlowOutExNtv"]
    elif defect == "unit":
        next(r for r in reference["data"] if r["metric"] == "FlowInExNtv")["unit"] = "USD"
    else:
        reference["data"].append(reference["data"][0])
    with pytest.raises(CoinMetricsSourceError):
        row_fact(row, reference, asset="BTC", received_at=NOW)


def test_review_revisions_have_distinct_inputs_and_do_not_change_event_identity():
    before, _ = row_fact(ROWS[0], REFERENCE, asset="BTC", received_at=NOW)
    row = {
        **ROWS[0],
        "FlowInExNtv-status": "reviewed",
        "FlowInExNtv-status-time": "2026-10-19T23:00:00Z",
    }
    after, _ = row_fact(row, REFERENCE, asset="BTC", received_at=NOW)
    assert before.source_event_id == after.source_event_id and before.revision != after.revision
    assert before.values == after.values and before.event_time == after.event_time
    assert after.metadata["decision_use"] == "descriptive_daily_transfers_only_no_direction"


def test_nanoseconds_are_not_rounded_into_previously_known_clocks():
    assert (
        timestamp_ns("2026-10-20T01:00:00.000000001Z") == timestamp_ns("2026-10-20T01:00:00Z") + 1
    )
