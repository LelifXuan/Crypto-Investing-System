"""Finite momentum bins and provenance guards; synthetic adapter values only.

Canonical numeric calculations/capture rejection have independent backend tests.
"""

import json
import subprocess
from datetime import timedelta
from pathlib import Path

import pytest
from test_research_momentum import projection

from app.schemas.research_momentum import ResearchMomentumInputs
from app.services.research_momentum import momentum_frame

ROOT = Path(__file__).parents[1] / "app/static/pages/research"


@pytest.fixture
def momentum_state():
    four, history = projection([100 + (i % 7) ** 2 for i in range(240)])
    daily, daily_history = projection([100 + (i % 5) ** 2 for i in range(40)], timeframe="1d")
    cutoff = max(four.published_at, daily.published_at) + timedelta(seconds=1)
    momentum = ResearchMomentumInputs(
        as_of=cutoff,
        four_hour=momentum_frame(four, history),
        daily_snapshot_id=daily.snapshot_id,
        daily_status="projected",
        daily=momentum_frame(daily, daily_history),
    )
    return {
        "asset": "BTC",
        "product": "SPOT",
        "timeframe": "4h",
        "observationsError": False,
        "priceReadError": False,
        "data": {
            "generated_at": cutoff.isoformat(),
            "prices": [
                dict(
                    series=s.analysis.series.model_dump(mode="json"),
                    snapshot=s.model_dump(mode="json"),
                    status="ready",
                )
                for s in (daily, four)
            ],
        },
        "observations": {
            "snapshot_id": four.snapshot_id,
            "input_hash": four.analysis.input_hash,
            "series": four.analysis.series.model_dump(mode="json"),
            "as_of": cutoff.isoformat(),
            "price": dict(
                status="paired",
                to_close_ms=four.analysis.event_time_ms,
                after_close=str(history.candles[-1].close),
                before_close=str(history.candles[-2].close),
            ),
            "momentum": momentum.model_dump(mode="json"),
        },
    }


def run(state, assertions):
    script = (
        "import assert from 'node:assert/strict';import{readFileSync}from'node:fs';"
        "import{buildMomentumInput,classifyMomentum,momentumConsequences,"
        "describeMomentumChange}from"
        f"'{(ROOT / 'momentum.js').as_uri()}';"
        f"import{{compareDecimal}}from'{(ROOT / 'reasoning.js').as_uri()}';"
        "const original=JSON.parse(readFileSync(0,'utf8'));let state=structuredClone(original);"
        "const adapt=()=>buildMomentumInput(state,compareDecimal,"
        "{current:true,bundle:state.observations});" + assertions
    )
    process = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        input=json.dumps(state),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert process.returncode == 0, process.stderr


def test_both_periods_and_chart_preferences_are_independent_and_side_effect_free(momentum_state):
    run(
        momentum_state,
        """
      const freeze=(v)=>{if(v&&typeof v==='object'){
        Object.values(v).forEach(freeze);Object.freeze(v);}};
      freeze(state);const before=JSON.stringify(state),input=adapt(),result=classifyMomentum(input);
      assert.equal(input.availability,'current');assert.equal(input.references.length,2);
      assert.equal(result.state,'observed');assert.match(result.summary,/4H：.*日线：/);
      assert.equal(JSON.stringify(state),before);
      state={...structuredClone(original),timeframe:'1d',chartLimit:480};
      assert.deepEqual(adapt(),input);
    """,
    )


def test_exact_legacy_rsi_zone_boundaries_keep_values_and_extremes_separate(momentum_state):
    run(
        momentum_state,
        """
      const rows=[['0','low'],['30','low'],['30.0000000000000000001','lower'],
        ['45','lower'],['45.0000000000000000001','middle'],
        ['59.9999999999999999999','middle'],['60','upper'],
        ['74.9999999999999999999','upper'],['75','high'],['100','high']];
      for(const [value,zone]of rows){
        state.observations.momentum.four_hour.current.rsi={status:'ready',value};
        assert.equal(classifyMomentum(adapt()).fourHour.rsiZone,zone);}
      for(const value of ['-1','101','NaN',50]){
        state.observations.momentum.four_hour.current.rsi={status:'ready',value};
        const result=classifyMomentum(adapt());assert.equal(result.fourHour.rsiZone,'unknown');
        assert.notEqual(result.fourHour.macdLine,'unknown');}
    """,
    )


def test_all_75_macd_axis_histogram_transition_cases_keep_zero_and_crossings_explicit(
    momentum_state,
):
    run(
        momentum_state,
        """
      const side=(v)=>v>0?'positive':v<0?'negative':'zero';let count=0;
      for(const line of [-10,0,10])for(const now of [-3,-1,0,1,3])for(const old of [-3,-1,0,1,3]){
        const f=state.observations.momentum.four_hour;
        f.current.macd={status:'ready',line:String(line),signal:String(line-now),histogram:String(now)};
        f.previous.macd={status:'ready',line:'0',signal:String(-old),histogram:String(old)};
        const m=classifyMomentum(adapt()).fourHour;
        assert.equal(m.macdLine,side(line));assert.equal(m.macdHistogram,side(now));
        if(now>0&&old<0)assert.equal(m.macdMotion,'crossed_positive');
        if(now<0&&old>0)assert.equal(m.macdMotion,'crossed_negative');
        if(now===0&&old===0)assert.equal(m.macdMotion,'zero_unchanged');
        if(now===0&&old!==0)assert.equal(m.macdMotion,'returned_zero');
        if(old===0&&now!==0)assert.equal(m.macdMotion,'turned_'+side(now));
        if(now*old>0)assert.equal(m.macdMotion,Math.abs(now)>Math.abs(old)?'expanding':Math.abs(now)<Math.abs(old)?'contracting':'unchanged');
        count++;
      }assert.equal(count,75);
    """,
    )


def test_bollinger_positions_and_width_motion_are_not_a_fixed_width_squeeze(momentum_state):
    run(
        momentum_state,
        """
      const f=state.observations.momentum.four_hour;
      const a=state.data.prices.find(p=>p.series.timeframe==='4h').snapshot.analysis;
      f.current.bollinger={status:'ready',lower:'90',middle:'100',upper:'110',bandwidth:'0.2',percent_b:'0.5'};
      f.previous.bollinger={...f.current.bollinger,bandwidth:'0.1'};
      for(const [close,position]of [['80','below_lower'],['90','at_lower'],['95','lower_half'],
        ['100','at_middle'],['105','upper_half'],['110','at_upper'],['120','above_upper']]){
        a.close=close;state.observations.price.after_close=close;
        const m=classifyMomentum(adapt()).fourHour;
        assert.equal(m.bollPosition,position);assert.equal(m.bandwidthMotion,'expanding');}
      f.current.bollinger.bandwidth='0.05';
      assert.equal(classifyMomentum(adapt()).fourHour.bandwidthMotion,'contracting');
      f.previous.bollinger.upper='1';
      assert.equal(classifyMomentum(adapt()).fourHour.bandwidthMotion,'unknown');
    """,
    )


@pytest.mark.parametrize("bad", ["asset", "hash", "clock", "stale", "error", "profile", "schema"])
def test_mismatched_missing_or_failed_source_is_unknown_and_never_market_neutral(
    momentum_state, bad
):
    run(
        momentum_state,
        f"const bad={json.dumps(bad)};"
        + """
      const m=state.observations.momentum;
      if(bad==='asset')m.four_hour.series.asset='ETH';
      if(bad==='hash')m.four_hour.input_hash='f'.repeat(64);
      if(bad==='clock')m.as_of='2099-01-01T00:00:00Z';
      if(bad==='stale')state.data.prices.find(p=>p.series.timeframe==='4h').status='stale';
      if(bad==='error')state.observationsError=true;
      if(bad==='profile')m.formula_version='legacy';
      if(bad==='schema')state.observations.momentum=null;
      const result=classifyMomentum(adapt());assert.equal(result.state,'unknown');
      assert.equal(result.summary,'');assert.equal(result.fourHour.macdLine,'unknown');
    """,
    )


def test_zero_width_flat_rsi_and_missing_previous_sample_are_different_conditions(momentum_state):
    run(
        momentum_state,
        """
      const f=state.observations.momentum.four_hour;
      const a=state.data.prices.find(p=>p.series.timeframe==='4h').snapshot.analysis;
      a.close='100';state.observations.price.after_close='100';
      f.current.rsi={status:'flat_undefined',value:null};f.previous.rsi={...f.current.rsi};
      f.current.bollinger={status:'degenerate_band',lower:'100',middle:'100',upper:'100',bandwidth:'0',percent_b:null};
      f.previous.bollinger={...f.current.bollinger};
      let m=classifyMomentum(adapt()).fourHour;
      assert.equal(m.rsiZone,'flat_undefined');assert.equal(m.rsiChange,'undefined_flat');
      assert.equal(m.bollPosition,'degenerate');assert.equal(m.bandwidthMotion,'unchanged');
      f.previous=null;m=classifyMomentum(adapt()).fourHour;
      assert.equal(m.rsiZone,'flat_undefined');assert.equal(m.rsiChange,'unknown');
      assert.equal(m.bandwidthMotion,'unknown');assert.notEqual(m.macdLine,'unknown');
    """,
    )


def test_joint_explanation_is_symmetric_and_does_not_restore_invalidated_structure(momentum_state):
    run(
        momentum_state,
        """
      for(const [side,zone]of [['negative','low'],['positive','high']]){
        const m=classifyMomentum({availability:'current',fourHour:{rsiZone:zone,
          macdLine:side,macdHistogram:side,macdMotion:'expanding',
          bollPosition:side==='positive'?'above_upper':'below_lower',bandwidthMotion:'expanding'}});
        const situation={id:'trend_aligned',
          groups:{trend:{fourHour:side==='positive'?'down':'up'}}};
        const original=JSON.stringify([m,situation]),r=momentumConsequences(m,situation);
        assert.equal(r.conflicts.length,1);assert.ok(r.alternatives.some(t=>t.includes('单凭')));
        assert.ok(r.alternatives.some(t=>t.includes('带宽扩大')));
        assert.equal(JSON.stringify([m,situation]),original);
        assert.deepEqual(momentumConsequences(m,{...situation,id:'setup_invalidated'}),{conflicts:[],alternatives:[]});
        assert.equal(Object.hasOwn(r,'score'),false);assert.equal(Object.hasOwn(r,'permission'),false);
      }
    """,
    )


def test_axis_repair_and_pullback_include_price_and_histogram_motion(momentum_state):
    run(
        momentum_state,
        """
      for(const [line,hist,price,word]of [['negative','positive','down','修复放缓'],
        ['positive','negative','up','动量缓和']]){
        const momentum=classifyMomentum({availability:'current',priceChange:price,
          fourHour:{macdLine:line,macdHistogram:hist,macdMotion:'contracting'}});
        const text=momentumConsequences(momentum,{id:'unresolved',groups:{}}).alternatives[0];
        assert.ok(text.includes(word));assert.ok(text.includes('收缩'));
        assert.ok(text.includes('本根价格'));assert.ok(text.includes('不等于'));
      }
    """,
    )


def test_transition_explains_specific_before_and_after_without_internal_states(momentum_state):
    run(
        momentum_state,
        """
      const before={rsiZone:'lower',macdHistogram:'negative'},
        after={rsiZone:'middle',macdHistogram:'positive'};
      const text=describeMomentumChange(before,after,'4H动量',['rsiZone','macdHistogram']);
      assert.ok(text.includes('MACD柱由负变为正'));
      assert.ok(text.includes('RSI区间由偏低区间'));
      assert.ok(text.includes('原结构触发和失效'));assert.ok(!text.includes('macdHistogram'));
    """,
    )
