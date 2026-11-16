"""Finite geometry classification, priority and display independence."""

import json
import subprocess
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from test_research_classic import shape_projection

from app.schemas.research_classic import ResearchClassicInputs
from app.services.research_classic import classic_frame

ROOT = Path(__file__).parents[1] / "app/static/pages/research"


@pytest.fixture
def classic_state():
    four, history = shape_projection("channel", length=600)
    daily, day_history = shape_projection("rectangle_range", length=100, timeframe="1d")
    cutoff = max(four.published_at, daily.published_at) + timedelta(seconds=1)
    classic = ResearchClassicInputs(
        as_of=cutoff,
        four_hour=classic_frame(four, history),
        daily_snapshot_id=daily.snapshot_id,
        daily_status="projected",
        daily=classic_frame(daily, day_history),
    )
    return dict(
        asset="BTC",
        product="SPOT",
        timeframe="4h",
        observationsError=False,
        priceReadError=False,
        data=dict(
            generated_at=cutoff.isoformat(),
            prices=[
                dict(
                    series=s.analysis.series.model_dump(mode="json"),
                    snapshot=s.model_dump(mode="json"),
                    status="ready",
                )
                for s in (daily, four)
            ],
        ),
        observations=dict(
            snapshot_id=four.snapshot_id,
            input_hash=four.analysis.input_hash,
            as_of=cutoff.isoformat(),
            price=dict(to_close_ms=four.analysis.event_time_ms),
            classic=classic.model_dump(mode="json"),
        ),
    )


def run(state, assertions):
    script = (
        "import assert from 'node:assert/strict';import{readFileSync}from'node:fs';"
        "import{buildClassicInput,classifyClassic,classicConsequences,classicFrames}from"
        f"'{(ROOT / 'classic.js').as_uri()}';"
        f"import{{compareDecimal}}from'{(ROOT / 'reasoning.js').as_uri()}';"
        "const original=JSON.parse(readFileSync(0,'utf8'));let state=structuredClone(original);"
        "const adapt=()=>buildClassicInput(state,compareDecimal,"
        "{current:true,bundle:state.observations});" + assertions
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        input=json.dumps(state),
        text=True,
        capture_output=True,
        encoding="utf-8",
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_same_immutable_frames_ignore_chart_and_manual_fib_preferences(classic_state):
    run(
        classic_state,
        """
      const before=JSON.stringify(state),input=adapt(),group=classifyClassic(input);
      assert.equal(input.availability,'current');assert.equal(group.state,'observed');
      assert.match(group.summary,/4H.*通道/);assert.match(group.summary,/日线/);
      assert.equal(JSON.stringify(state),before);
      state.timeframe='1d';state.chartLimit=480;state.fibSelection={fake:'manual'};
      assert.deepEqual(adapt(),input);
    """,
    )


@pytest.mark.parametrize(
    "mutation",
    [
        "state.observationsError=true",
        "state.priceReadError=true",
        "state.observations.classic.as_of='2099-01-01T00:00:00Z'",
        "state.observations.classic.four_hour.input_hash='0'.repeat(64)",
        "state.observations.classic.four_hour.series.product='SWAP'",
        "state.observations.classic.four_hour.primary.polygon[0].price='1'",
        "state.observations.classic.four_hour.primary.position='above'",
        "state.observations.classic.four_hour.primary.current=false",
    ],
)
def test_bad_provenance_or_geometry_stays_unknown(classic_state, mutation):
    run(classic_state, mutation + ";assert.equal(classifyClassic(adapt()).state,'unknown');")


def test_no_model_and_unknown_remain_separate_and_daily_failure_keeps_four_hour(classic_state):
    run(
        classic_state,
        """
      state.observations.classic.four_hour.status='no_qualified_pattern';
      state.observations.classic.four_hour.primary=null;
      assert.equal(classifyClassic(adapt()).fourHour.state,'no_model');
      state=structuredClone(original);state.observations.classic.daily.input_hash='0'.repeat(64);
      const g=classifyClassic(adapt());assert.equal(g.state,'observed');
      assert.equal(g.daily.state,'unknown');
    """,
    )


def test_invalidated_structure_has_priority_and_touch_is_not_reverse_entry(classic_state):
    run(
        classic_state,
        """
      const g=classifyClassic(adapt());
      const hard=classicConsequences(g,{id:'setup_invalidated',groups:{trend:{fourHour:'down'}}});
      assert.deepEqual(hard,{conflicts:[],alternatives:[],next:''});
      const situation={id:'trend_transition',groups:{trend:{fourHour:'down'}}};
      const observed=classicConsequences(g,situation);
      assert.equal(observed.conflicts.length,1);assert.match(observed.next,/不确认反向交易/);
      g.fourHour.state='ended';assert.equal(classicConsequences(g,{id:'counter_daily'}).next,'');
    """,
    )


@pytest.mark.parametrize("position", ["above", "at_upper", "inside", "at_lower", "below"])
def test_five_price_positions_do_not_promote_forming_model_to_confirmed(classic_state, position):
    frame = classic_state["observations"]["classic"]["four_hour"]
    m = frame["primary"]
    upper, lower = (Decimal(m["lines"][i]["points"][1]["price"]) for i in (0, 1))
    value = {
        "above": upper + 1,
        "at_upper": upper,
        "inside": (upper + lower) / 2,
        "at_lower": lower,
        "below": lower - 1,
    }[position]
    m.update(position=position, boundary_close=str(value), phase="forming")
    next(
        v["snapshot"]["analysis"]
        for v in classic_state["data"]["prices"]
        if v["series"]["timeframe"] == "4h"
    )["close"] = str(value)
    run(
        classic_state,
        f"""
      const g=classifyClassic(adapt());assert.equal(g.fourHour.state,{json.dumps(position)});
      assert.equal(g.fourHour.phase,'forming');
      const effects=classicConsequences(g,{{id:'trend_transition'}});
      if(['above','below'].includes(g.fourHour.state))
        assert.match(effects.alternatives[0],/尚未确认有效越界/);
      else assert.match(effects.next,/不确认反向交易/);
    """,
    )


@pytest.mark.parametrize("status", ["stale", "stale_revalidating"])
def test_matching_lkg_keeps_geometry_for_display_but_not_current_classification(
    classic_state, status
):
    run(
        classic_state,
        f"""
      state.data.prices.forEach(p=>p.status={json.dumps(status)});
      state.observationsError=true;state.priceReadError=true;
      state.data.generated_at=new Date(Date.parse(state.data.generated_at)+60000).toISOString();
      assert.equal(classifyClassic(adapt()).state,'unknown');
      const scoped={{current:false,bundle:state.observations}};
      assert.ok(classicFrames(state,compareDecimal,scoped,{{displayOnly:true}}).four);
      state.data.prices.find(p=>p.series.timeframe==='4h').snapshot.snapshot_id='changed';
      assert.equal(classicFrames(state,compareDecimal,scoped,{{displayOnly:true}}).four,null);
    """,
    )
