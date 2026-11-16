"""Recorded public documents plus explicitly synthetic forecast/corruption cases."""

import hashlib
import json
import re
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from app.integrations.macro_public_parser import (
    MacroSourceError,
    forecasts,
    latest_statement,
    policy_fact,
    rate,
)
from app.schemas.research_macro import VendorForecast

ROOT = Path(__file__).parent / "fixtures/macro"
RSS = (ROOT / "fed-monetary.xml").read_bytes()
HTML = (ROOT / "fed-statement.html").read_text(encoding="utf-8")
WEEK = (ROOT / "ff-week.json").read_bytes()
NOW = datetime(2026, 10, 20, 3, 30, tzinfo=UTC)


def synthetic_row():
    return {
        "country": "USD",
        "title": "CPI m/m",
        "date": "2026-10-21T08:30:00-04:00",
        "forecast": "0.3%",
        "previous": "0.2%",
        "impact": "High",
    }


def test_real_statement_keeps_official_range_clocks_and_current_document_limit():
    head = latest_statement(RSS, received_at=NOW)
    assert head["url"].endswith("monetary20260916a.htm")
    fact, raw = policy_fact(HTML, head, received_at=NOW)
    assert fact.values == {"lower": Decimal("3.75"), "upper": Decimal("4")}
    assert fact.event_time == datetime(2026, 9, 16, 18, tzinfo=UTC)
    assert fact.available_at == NOW and fact.asset == "GLOBAL"
    assert fact.metadata["action"] == "raise"
    assert fact.metadata["original_first_print"] == "not_independently_proven"
    assert fact.metadata["input_document"] == hashlib.sha256(raw).hexdigest()
    later, same = policy_fact(HTML, head, received_at=NOW + timedelta(hours=1))
    assert same == raw and later.model_dump(exclude={"available_at"}) == fact.model_dump(
        exclude={"available_at"}
    )


@pytest.mark.parametrize(
    "value,expected",
    [
        ("0", "0"),
        ("3-3/4", "3.75"),
        ("4-1/2", "4.5"),
        ("4.125", "4.125"),
        ("0-1/8", "0.125"),
        ("1/4", "0.25"),
        ("3/4", "0.75"),
    ],
)
def test_decimal_and_fractional_rates_are_exact(value, expected):
    assert rate(value) == Decimal(expected)


@pytest.mark.parametrize("bad", ["NaN", "1e9", "3-4/4", "3-1/3", "-1", "101", "3¾"])
def test_unknown_or_unbounded_rates_are_not_guessed(bad):
    with pytest.raises(MacroSourceError):
        rate(bad)


@pytest.mark.parametrize(
    "defect", ["wrong_host", "future_feed", "xml_entity", "naive_clock", "old_clock"]
)
def test_feed_identity_and_known_time_are_required(defect):
    raw, at = RSS, NOW
    if defect == "wrong_host":
        raw = raw.replace(
            b"www.federalreserve.gov/newsevents/pressreleases/monetary20260916a.htm",
            b"example.com/newsevents/pressreleases/monetary20260916a.htm",
        )
    elif defect == "future_feed":
        raw = raw.replace(b"Wed, 16 Sep 2026 18:00:00 GMT", b"Wed, 16 Sep 2027 18:00:00 GMT")
    elif defect == "xml_entity":
        raw = b'<!DOCTYPE rss [<!ENTITY x SYSTEM "file:///test">]>' + raw
    elif defect == "naive_clock":
        at = at.replace(tzinfo=None)
    else:
        at = NOW - timedelta(days=40)
    with pytest.raises(ValueError):
        latest_statement(raw, received_at=at)


@pytest.mark.parametrize(
    "defect", ["header_clock", "wrong_dst", "range", "title", "date", "updated", "url"]
)
def test_statement_layout_clock_and_rate_ambiguities_are_rejected(defect):
    text, head = HTML, latest_statement(RSS, received_at=NOW)
    if defect == "header_clock":
        text = text.replace("2:00 p.m. EDT", "3:00 p.m. EDT")
    elif defect == "wrong_dst":
        text = text.replace("2:00 p.m. EDT", "2:00 p.m. EST")
    elif defect == "range":
        text = text.replace("to 3-3/4", "to 4-1/2")
    elif defect == "title":
        text = text.replace("Federal Reserve issues FOMC statement", "Minutes of the FOMC")
    elif defect == "date":
        text = text.replace("September 16, 2026", "September 17, 2026")
    elif defect == "updated":
        text = text.replace("Last Update:", "Unknown Update:")
    else:
        head = {**head, "url": head["url"].replace("20260916", "20260917")}
    with pytest.raises(ValueError):
        policy_fact(text, head, received_at=NOW)


def test_actual_week_has_no_target_reports_and_does_not_invent_forecast_values():
    assert forecasts(WEEK, received_at=NOW) == []


def test_document_update_date_uses_new_york_day_rather_than_utc_midnight():
    # NOW is Oct 20 UTC but still Oct 19 in New York. A local Oct 20 update
    # is future metadata and cannot be promoted into this observation.
    changed = re.sub(
        r'(id="lastUpdate"[^>]*>\s*Last Update:\s*)September 16, 2026',
        r"\g<1>October 20, 2026",
        HTML,
    )
    assert changed != HTML
    with pytest.raises(MacroSourceError, match="update_date_invalid"):
        policy_fact(changed, latest_statement(RSS, received_at=NOW), received_at=NOW)


def test_synthetic_future_and_later_reads_preserve_forecast_identity_and_separate_clocks():
    row = synthetic_row()
    raw = json.dumps([row]).encode()
    first, normalized = forecasts(raw, received_at=NOW)[0]
    assert first.value == Decimal("0.3") and first.unit == "percentage_points"
    assert first.available_at < first.scheduled_at
    assert first.original_publication_time == "unknown" and first.survey_method == "not_exposed"
    later, same = forecasts(raw, received_at=NOW + timedelta(days=2))[0]
    assert same == normalized and later.available_at > later.scheduled_at
    assert first.model_dump(exclude={"available_at"}) == later.model_dump(exclude={"available_at"})
    assert VendorForecast.model_validate(first.model_dump(mode="json")) == first


@pytest.mark.parametrize(
    "value,expected",
    [("0%", "0"), ("", "missing"), ("-0.1%", "-0.1"), ("+0.3%", "0.3")],
)
def test_empty_zero_and_signed_forecasts_are_distinct(value, expected):
    row = {**synthetic_row(), "forecast": value}
    fact, _ = forecasts(json.dumps([row]).encode(), received_at=NOW)[0]
    assert fact.value == (None if expected == "missing" else Decimal(expected))


def test_employment_count_units_do_not_mix_with_percentages_or_actuals():
    row = {
        **synthetic_row(),
        "title": "Non-Farm Employment Change",
        "forecast": "-12.5K",
        "previous": "1.3M",
        "actual": "123K",
    }
    fact, _ = forecasts(json.dumps([row]).encode(), received_at=NOW)[0]
    assert fact.value == Decimal(-12500) and fact.previous == Decimal(1300000)
    assert fact.unit == "persons" and not hasattr(fact, "actual")


@pytest.mark.parametrize(
    "defect",
    [
        "float",
        "percent_unit",
        "nan",
        "duplicate",
        "naive",
        "missing",
        "past",
        "future",
        "schema",
    ],
)
def test_forecast_bad_scope_units_dates_and_duplicates_are_rejected(defect):
    row = synthetic_row()
    rows = [row]
    if defect == "float":
        row["forecast"] = 0.3
    elif defect == "percent_unit":
        row["forecast"] = "1K"
    elif defect == "nan":
        row["forecast"] = "NaN%"
    elif defect == "duplicate":
        rows.append(deepcopy(row))
    elif defect == "naive":
        row["date"] = "2026-10-21T08:30:00"
    elif defect == "missing":
        del row["forecast"]
    elif defect == "past":
        row["date"] = "2026-09-01T08:30:00-04:00"
    elif defect == "future":
        row["date"] = "2027-09-01T08:30:00-04:00"
    else:
        rows = [{"country": "USD"}]
    with pytest.raises(ValueError):
        forecasts(json.dumps(rows).encode(), received_at=NOW)
