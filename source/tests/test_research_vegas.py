"""Contact evidence and direction filters are separate from entry permission."""

import json
import subprocess
from decimal import Decimal
from pathlib import Path

import pytest
from test_research_chart import snapshot
from test_research_price import candle, history

from app.services.research_chart import build_research_chart
from app.services.research_technical import trend_systems
from app.services.research_vegas import vegas_observation


def observation(
    *,
    price="130",
    low="125",
    high="135",
    reference="120",
    previous="130",
    previous_reference="120",
    reverse=False,
    immature=False,
    timeframe="4h",
):
    analysis = snapshot(
        history([candle(i) for i in range(700)]), formula_version="crypto-price-v2"
    ).analysis
    values = {
        12: reference,
        30: "125",
        60: "120",
        90: "115",
        144: "110",
        169: "105",
        576: "100",
        676: "95",
    }

    def convert(v):
        return Decimal(300) - Decimal(v) if reverse else Decimal(v)

    current = {str(k): convert(v) for k, v in values.items()}
    if immature:
        current["676"] = None
    ema = {
        key: analysis.ema[key].model_copy(
            update={"value": value, "status": "immature" if value is None else "warming"}
        )
        for key, value in current.items()
    }
    analysis = analysis.model_copy(
        update={
            "ema": ema,
            "close": convert(price),
            "series": analysis.series.model_copy(update={"timeframe": timeframe}),
        }
    )
    a, b = sorted((convert(low), convert(high)))
    latest = candle(699).model_copy(update={"close": convert(price), "low": a, "high": b})
    old = candle(698).model_copy(update={"close": convert(previous)})
    points = [
        {"candle": old, "ema": {**current, "12": convert(previous_reference)}},
        {"candle": latest, "ema": current},
    ]
    systems = trend_systems(analysis, version="ema-vegas-confirmation-v2")
    return vegas_observation(analysis, systems, points), systems


@pytest.mark.parametrize("reverse", [False, True])
def test_warming_alignment_excludes_opposite_without_claiming_entry(reverse):
    value, systems = observation(reverse=reverse)
    assert value.excluded_direction == ("long" if reverse else "short")
    assert value.maturity == "warming" and not systems.confirmed
    assert not value.contacts
    assert value.decision_use == "potential_stall_or_reversal_requires_confirmation"


@pytest.mark.parametrize(
    "reference,relation", [("110", "inside"), ("105", "inside"), ("104", "crossed_between_closes")]
)
def test_ema12_inclusive_contact_and_endpoint_crossing(reference, relation):
    value, _ = observation(reference=reference)
    contact = next(c for c in value.contacts if c.subject == "ema12")
    assert contact.channel == "fast" and contact.relation == relation
    assert contact.approach == "above"
    assert contact.lower == Decimal("105") and contact.upper == Decimal("110")
    assert value.excluded_direction == "none"  # contact isn't confirmed reversal


@pytest.mark.parametrize("reverse", [False, True])
def test_price_wick_overlap_does_not_require_ema12_touch_or_override_filter(reverse):
    value, _ = observation(low="110", reverse=reverse)
    assert value.excluded_direction == ("long" if reverse else "short")
    assert len(value.contacts) == 1
    touch = value.contacts[0]
    assert touch.subject == "price_range" and touch.relation == "range_overlap"
    assert touch.approach == ("below" if reverse else "above")


def test_gap_over_channel_not_fabricated_as_price_touch_and_slow_is_independent():
    value, _ = observation(price="103", low="101", high="104")
    assert not value.contacts  # previous close is 130; intervening trading unknown
    value, _ = observation(price="98", low="96", high="99")
    assert [(c.channel, c.subject) for c in value.contacts] == [("slow", "price_range")]


def test_fast_contact_survives_missing_slow_history_without_direction_filter():
    value, _ = observation(low="105", immature=True)
    assert value.status == "history_insufficient"
    assert value.excluded_direction == "unavailable"
    assert [(c.channel, c.subject) for c in value.contacts] == [("fast", "price_range")]


def test_observation_is_full_input_and_own_timeframe_and_legacy_is_not_reinterpreted():
    from app.schemas.research_price import ResearchPriceAnalysis
    from app.services.research_price import analyze_history

    source = history([candle(i) for i in range(700)])
    published = snapshot(source)
    small = build_research_chart(published, source, 20)
    large = build_research_chart(published, source, 120)
    assert small.technical.vegas_observation == large.technical.vegas_observation
    assert small.technical.vegas_observation.event_time_ms == published.analysis.event_time_ms
    assert small.technical.vegas_observation.timeframe == source.series.timeframe
    legacy = published.model_copy(
        update={
            "analysis": ResearchPriceAnalysis.model_validate(
                analyze_history(source, formula_version="crypto-price-v1")
            )
        }
    )
    old = build_research_chart(legacy, source, 20).technical.vegas_observation
    assert old.status == "legacy_profile" and not old.contacts
    assert old.excluded_direction == "unavailable"
    assert observation(timeframe="1d")[0].timeframe == "1d"


def test_ui_observed_alignment_and_filters_are_per_timeframe_and_legacy_stays_frozen():
    module = (Path(__file__).parents[1] / "app/static/pages/research/model.js").as_uri()
    script = """
      import assert from 'node:assert/strict';
      import {observedTrend, confirmedTrend, vegasFilter, systemsLabel} from MODULE;
      const day={snapshot:{analysis:{}},trend_systems:{formula_version:'ema-vegas-confirmation-v2',
        ema_maturity:'warming',vegas_maturity:'warming',confirmed:false,
        ema_direction:'bullish_alignment',vegas_direction:'bullish_alignment',combined_direction:'bullish_alignment'}};
      const four=structuredClone(day);four.trend_systems.vegas_direction='bearish_alignment';
      four.trend_systems.combined_direction='conflict';
      assert.equal(observedTrend(day),'bullish_alignment');
      assert.equal(confirmedTrend(day),'unavailable');
      assert.equal(vegasFilter(day),'不看空');assert.equal(vegasFilter(four),'不看多');
      assert.equal(observedTrend(four),'conflict');
      assert.match(systemsLabel(day),/仍在预热，排列可观察/);
      day.trend_systems.vegas_maturity='immature';
      assert.equal(observedTrend(day),'unavailable');
      day.trend_systems.formula_version='ema-vegas-confirmation-v1';
      assert.equal(vegasFilter(day),'');assert.equal(observedTrend(day),'unavailable');
    """.replace("MODULE", json.dumps(module))
    subprocess.run(["node", "--input-type=module", "-e", script], check=True, capture_output=True)
