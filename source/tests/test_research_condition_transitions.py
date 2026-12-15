"""Price-condition transitions require adjacency, exact anchors and point clocks."""

import json
import subprocess
from pathlib import Path

import pytest
from test_research_publication import publisher as publisher
from test_research_temporal import CLOSE, publish, read

from app.services.research_temporal import condition_frame

ROOT = Path(__file__).parents[1] / "app/static/pages/research"
PRELUDE = """
const H=14400000,D=86400000,T=Date.UTC(2026,9,2,12),asOf=new Date(T+60000).toISOString();
const id='research-price:'+ 'a'.repeat(64),hash='b'.repeat(64);
const clone=(o)=>structuredClone(o);
function frame(time=T,timeframe='4h') {
  const event=timeframe==='4h'?time:Math.floor(time/D)*D;
  const duration=timeframe==='4h'?H:D;
  const levels=['support','resistance'].map((role,i)=>({role,price:i?'110':'90',
    anchor_open_ms:event-duration*12,confirmed_at_ms:event-duration*9,
    formula:'unique_fractal_2_2',state:'unbreached_anchor'}));
  return {basis:'published_input',source_snapshot_id:id,source_input_hash:hash,
    source_available_at:new Date(T+1000).toISOString(),
    source_published_at:new Date(T+2000).toISOString(),
    series:{provider:'okx',asset:'BTC',quote:'USDT',product:'SPOT',timeframe,bar_timezone:'UTC'},
    event_time_ms:event,input_hash:hash,price_formula_version:'crypto-price-v2',closed_bars:1000,
    close:'100',ema_30:'95',natr_14:'1',atr_14:'1',quote_volume_ratio_20:'1',
    trend_systems:{formula_version:'ema-vegas-arrangement-v3',confirmation_basis:'period_complete_arrangement',
      history_contiguous:true,ema_periods:[30,60,90],vegas_reference_period:12,
      ema_maturity:'ready',vegas_maturity:'ready',ema_direction:'bullish_alignment',
      vegas_direction:'bullish_alignment',combined_direction:'bullish_alignment',confirmed:true},
    key_levels:levels,retests:['long','short'].map((side,i)=>({side,status:'waiting_break',
      anchor:clone(levels[i===0?1:0]),formula_version:'confirmed-anchor-close-retest-v1',
      breakout_close_ms:null,retest_close_ms:null,invalidated_close_ms:null,bars_since_retest:null}))};
}
function pair() {
  const current={four_hour:frame(),daily:frame(T,'1d')};
  const previous={four_hour:frame(T-H),daily:frame(T-H,'1d')};
  // Same anchors across adjacent 4H; do not silently follow a new pivot.
  previous.four_hour.key_levels=clone(current.four_hour.key_levels);
  previous.four_hour.retests=clone(current.four_hour.retests);
  for(const f of Object.values(previous)) f.basis='truncated_current_history';
  previous.four_hour.input_hash='c'.repeat(64);
  return {previous,current};
}
function setDirection(f,d) {
  Object.assign(f.trend_systems,{ema_direction:d,vegas_direction:d,combined_direction:d,
    confirmed:['bullish_alignment','bearish_alignment'].includes(d)});
}
function setup(f,side,status,extra={}) {
  const r=f.retests.find((r)=>r.side===side);
  const active=['waiting_retest','retest_latest','retest_held'].includes(status);
  f.close=active?(side==='long'?'112':'88'):'100';
  for(const l of f.key_levels) {
    const beyond=compareDecimal(f.close,l.price)===(l.role==='resistance'?1:-1);
    l.state=beyond?'closed_breach':'unbreached_anchor';
  }
  Object.assign(r,{status,anchor:clone(f.key_levels.find((l)=>l.role===(side==='long'?'resistance':'support'))),
    breakout_close_ms:status==='waiting_break'?null:T-3*H,
    retest_close_ms:status==='retest_latest'?f.event_time_ms:status==='retest_held'?T-2*H:null,
    invalidated_close_ms:status==='invalidated'?f.event_time_ms:null,
    bars_since_retest:status==='retest_latest'?0:status==='retest_held'?(f.event_time_ms-(T-2*H))/H:null,...extra});
  return r;
}
function known(p) {
  for(const f of Object.values(p.previous)) {
    f.basis='published_input';f.source_published_at=new Date(T-1000).toISOString();
    f.source_available_at=new Date(T-2000).toISOString();
    f.source_input_hash=f.input_hash;
  }
  return p;
}
const compare=(p,options={})=>
  comparePriceConditions(p.previous,p.current,compareDecimal,{asOf,...options});
"""


def run(assertions, *, data=None):
    script = (
        "import assert from 'node:assert/strict';"
        f"import {{comparePriceConditions}} from '{(ROOT / 'condition_transitions.js').as_uri()}';"
        f"import {{compareDecimal}} from '{(ROOT / 'reasoning.js').as_uri()}';"
        + PRELUDE
        + ("const data=" + json.dumps(data) + ";" if data is not None else "")
        + assertions
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert result.returncode == 0, result.stderr


def test_both_sides_have_new_break_retest_invalidation_and_continuation():
    run("""
      for(const side of ['long','short']) {
        let p=pair(); setup(p.current.four_hour,side,'waiting_retest',{breakout_close_ms:T});
        assert.equal(compare(p).change,'emerged');
        p=pair();setup(p.previous.four_hour,side,'waiting_retest');setup(p.current.four_hour,side,'retest_latest');
        assert.equal(compare(p).change,'advanced');
        p=pair();setup(p.previous.four_hour,side,'retest_latest');
        setup(p.current.four_hour,side,'retest_held',{retest_close_ms:T-H,bars_since_retest:1});
        assert.equal(compare(p).change,'continued');
        setup(p.current.four_hour,side,'retest_latest');
        assert.equal(compare(p).change,'retested');
        p=pair();setup(p.previous.four_hour,side,'retest_latest');setup(p.current.four_hour,side,'invalidated');
        const r=compare(p);assert.equal(r.change,'invalidated');assert.match(r.text,/不能/);
        assert.equal(r.structure.find((s)=>s.side===side).anchor.price,side==='long'?'110':'90');
      }
    """)


def test_repeated_old_failure_and_same_bar_reads_do_not_create_a_new_transition():
    run("""
      const p=pair();setup(p.previous.four_hour,'long','invalidated');
      setup(p.current.four_hour,'long','invalidated',{invalidated_close_ms:T-H});
      const before=JSON.stringify(p),a=compare(p),b=compare(p);
      assert.equal(a.change,'continued');assert.deepEqual(a,b);assert.equal(JSON.stringify(p),before);
      const reversed=clone(p);
      reversed.current.four_hour.series=Object.fromEntries(
        Object.entries(p.current.four_hour.series).reverse());
      assert.equal(compare(reversed).condition_key,a.condition_key);
      assert.equal(a.scope,'closed_price_conditions_only');assert.ok(!('permission' in a));
      assert.equal(compare({previous:p.current,current:p.current}).status,'unavailable');
    """)


@pytest.mark.parametrize("mutation", ["price", "open", "confirmation", "formula"])
def test_pivot_identity_changes_do_not_look_like_retest_progress(mutation):
    run(
        """
      const p=pair();setup(p.previous.four_hour,'long','waiting_retest');
      setup(p.current.four_hour,'long','retest_latest');
      const l=p.current.four_hour.key_levels.find((l)=>l.role==='resistance');
      """
        + {
            "price": "l.price='111';",
            "open": "l.anchor_open_ms-=H;",
            "confirmation": "l.confirmed_at_ms-=H;",
            "formula": "l.formula='unknown';",
        }[mutation]
        + """
      p.current.four_hour.retests[0].anchor=clone(l);
      const r=compare(p);assert.notEqual(r.change,'advanced');
      assert.equal(r.structure[0].change,"""
        + ("'unknown'" if mutation == "formula" else "'anchor_changed'")
        + ");"
    )


def test_decimal_equivalence_is_not_an_anchor_change_and_natr_comparison_is_exact():
    run("""
      const p=pair();setup(p.previous.four_hour,'long','waiting_retest');
      setup(p.current.four_hour,'long','retest_latest');
      p.previous.four_hour.key_levels[1].price='110.000';p.previous.four_hour.retests[0].anchor.price='1.10e2';
      p.previous.four_hour.natr_14='0.1234567890123456789012345';p.current.four_hour.natr_14='0.1234567890123456789012346';
      assert.equal(compare(p).change,'advanced');assert.equal(compare(p).volatility.change,'expanding');
      p.current.four_hour.natr_14=null;assert.equal(compare(p).volatility.change,'unknown');
      p.current.four_hour.natr_14='0';p.previous.four_hour.natr_14='0';assert.equal(compare(p).volatility.change,'unchanged');
    """)


@pytest.mark.parametrize(
    "mutation",
    [
        "p.previous.four_hour.event_time_ms-=H",
        "p.previous.four_hour.series.asset='ETH'",
        "p.previous.four_hour.series.product='SWAP'",
        "p.previous.four_hour.series.bar_timezone='Asia/Shanghai'",
        "p.previous.four_hour.source_snapshot_id='research-price:'+'f'.repeat(64)",
        "p.previous.four_hour.trend_systems.history_contiguous=false",
        "p.current.four_hour.source_published_at=new Date(T+120000).toISOString()",
        "p.previous.four_hour.trend_systems.formula_version='ema-vegas-confirmation-v2'",
    ],
)
def test_cross_market_gap_profile_source_and_future_clocks_stop_comparison(mutation):
    run("const p=pair();" + mutation + ";assert.equal(compare(p).status,'unavailable');")


def test_new_ema_positions_require_matching_formula_in_both_frames_and_timeframes():
    run("""
      const p=pair();
      function migrate(f) {
        f.price_formula_version='crypto-price-v3';
        Object.assign(f.trend_systems,{formula_version:'ema-vegas-arrangement-v4',
          ema_periods:[6,24,52]});
        f.ema_6='105';
      }
      migrate(p.current.four_hour);
      assert.equal(compare(p).status,'unavailable');
      migrate(p.previous.four_hour);
      assert.equal(compare(p).status,'four_hour_only');
      migrate(p.current.daily);migrate(p.previous.daily);
      const r=compare(p);
      assert.equal(r.status,'comparable');
      assert.equal(r.position.scope,'close_relative_to_own_ema6');
      assert.equal(r.position.after,-1);
    """)


def test_daily_must_already_be_closed_for_its_4h_without_blocking_valid_4h():
    run("""
      let p=pair();p.previous.daily.event_time_ms+=D;
      let r=compare(p);assert.equal(r.status,'four_hour_only');
      assert.equal(r.trend.daily.change,'unknown');
      assert.equal(r.previous.groups.trend.daily,'unknown');
      p=pair();p.previous.daily.series.product='SWAP';assert.equal(compare(p).status,'four_hour_only');
      p=pair();p.previous.daily.source_snapshot_id='research-price:'+'f'.repeat(64);
      assert.equal(compare(p).status,'four_hour_only');
      p=pair();delete p.previous.daily;setup(p.previous.four_hour,'long','waiting_retest');
      setup(p.current.four_hour,'long','retest_latest');r=compare(p);
      assert.equal(r.status,'four_hour_only');assert.equal(r.change,'advanced');
      assert.equal(r.current.groups.trend.daily,'unknown');
    """)


def test_newly_complete_periods_are_coverage_changes_rather_than_new_trends():
    run("""
      const p=pair();p.previous.four_hour.closed_bars=675;p.current.four_hour.closed_bars=676;
      p.previous.four_hour.trend_systems.vegas_maturity='immature';
      p.previous.four_hour.trend_systems.vegas_direction='unavailable';
      p.previous.four_hour.trend_systems.combined_direction='unavailable';
      p.previous.four_hour.trend_systems.confirmed=false;
      assert.equal(compare(p).change,'coverage_changed');assert.equal(compare(p).trend.four_hour.current,'up');
      p.previous.four_hour.trend_systems.ema_maturity='missing';assert.equal(compare(p).change,'coverage_changed');
    """)


def test_all_ordered_and_mixed_trend_pairs_have_finite_symmetric_meanings():
    run("""
      for(const before of ['bullish_alignment','bearish_alignment','mixed','conflict']) {
        for(const after of ['bullish_alignment','bearish_alignment','mixed','conflict']) {
          const p=pair();setDirection(p.previous.four_hour,before);
          setDirection(p.current.four_hour,after);
          const r=compare(p),mixed=(d)=>['mixed','conflict'].includes(d);
          const same=before===after || mixed(before)&&mixed(after);
          assert.equal(r.trend.four_hour.change,same?'continued':['mixed','conflict'].includes(before)||['mixed','conflict'].includes(after)?'alignment_changed':'direction_changed');
          assert.equal(r.change,same?'continued':'alignment_changed');
          assert.ok(!JSON.stringify(r).includes('箱体已确认'));
        }
      }
    """)


def test_impossible_episode_regression_and_future_retest_are_not_progress():
    run("""
      let p=pair();setup(p.previous.four_hour,'long','retest_latest');
      setup(p.current.four_hour,'long','waiting_retest');
      assert.equal(compare(p).structure[0].reason,'episode_not_continuous');assert.equal(compare(p).change,'unknown');
      p=pair();setup(p.previous.four_hour,'long','waiting_retest');
      setup(p.current.four_hour,'long','retest_latest',{retest_close_ms:T+H});
      assert.equal(compare(p).change,'unknown');
      p=pair();setup(p.previous.four_hour,'long','waiting_retest');
      setup(p.current.four_hour,'long','retest_latest',{breakout_close_ms:T});
      assert.equal(compare(p).change,'unknown');
    """)


def test_existing_challenge_masked_by_retest_title_is_not_called_new():
    run("""
      const p=pair();setup(p.previous.four_hour,'short','retest_latest');
      setup(p.current.four_hour,'short','retest_held',{retest_close_ms:T-H,bars_since_retest:1});
      const r=compare(p);assert.equal(r.previous.id,'structure_retest');
      assert.equal(r.current.id,'trend_structure_challenged');
      assert.equal(r.change,'continued');
    """)


def test_volume_baseline_and_ema_position_changes_stay_separate_from_trend():
    run("""
      const p=pair();p.previous.four_hour.quote_volume_ratio_20='0.999999999999999999';
      p.current.four_hour.quote_volume_ratio_20='1.000000000000000001';
      p.current.four_hour.ema_30='105';p.current.four_hour.natr_14='2';
      const r=compare(p);assert.equal(r.change,'continued');
      assert.equal(r.position.change,'classification_changed');assert.equal(r.position.before,1);assert.equal(r.position.after,-1);
      assert.equal(r.activity.change,'classification_changed');assert.equal(r.activity.before,-1);assert.equal(r.activity.after,1);
      assert.match(r.activity.scope,/not_raw_volume_growth/);assert.match(r.text,/不提供多空方向/);
      p.previous.four_hour.quote_volume_ratio_20=null;p.previous.four_hour.ema_30=null;
      assert.equal(compare(p).activity.change,'unknown');assert.equal(compare(p).position.change,'unknown');
    """)


@pytest.mark.parametrize(
    "mutation",
    [
        "p.previous.four_hour.key_levels=[null]",
        "p.previous.four_hour.retests=[null,null]",
        "p.previous.four_hour.source_published_at='2026-10-02T12:00:02'",
        "p.previous.four_hour.source_available_at='bad clock'",
    ],
)
def test_malformed_frames_are_unavailable_instead_of_throwing(mutation):
    run("const p=pair();" + mutation + ";assert.equal(compare(p).status,'unavailable');")


def test_known_input_changes_are_not_all_attributed_to_the_new_bar():
    run("""
      const p=known(pair());setup(p.previous.four_hour,'long','waiting_retest');
      setup(p.current.four_hour,'long','retest_latest');
      const options={basis:'known_published_inputs',inputRelation:'same_input'};
      assert.equal(compare(p,options).change,'advanced');
      assert.equal(compare(p,{...options,inputRelation:'equivalent_values'}).change,'advanced');
      assert.equal(compare(p,{...options,inputRelation:'overlap_revised'}).change,'inputs_revised');
      assert.equal(compare(p,{...options,inputRelation:'window_changed'}).change,'input_window_changed');
      assert.equal(compare(p,{basis:options.basis}).status,'unavailable');
      p.previous.daily.input_hash=p.previous.daily.source_input_hash='f'.repeat(64);
      assert.equal(compare(p,options).change,'inputs_revised');
      p.previous.four_hour.source_published_at=new Date(T).toISOString();
      assert.equal(compare(p,options).status,'unavailable');
    """)


async def test_real_published_prefix_contract_feeds_the_pure_transition(publisher):
    from datetime import timedelta

    four, history = await publish(publisher, CLOSE)
    day, daily_history = await publish(publisher, CLOSE.replace(hour=0), timeframe="1d")
    context = (await read(publisher, four, day)).condition_context
    current = {
        "four_hour": condition_frame(
            four, history, closed_by_ms=four.analysis.event_time_ms, basis="published_input"
        ).model_dump(mode="json"),
        "daily": condition_frame(
            day, daily_history, closed_by_ms=four.analysis.event_time_ms, basis="published_input"
        ).model_dump(mode="json"),
    }
    run(
        """
      const r=comparePriceConditions(data.previous,data.current,compareDecimal,{asOf:data.asOf});
      assert.equal(r.status,'comparable');assert.equal(r.change,'unknown');
      assert.equal(r.volatility.change,'unchanged');
      assert.equal(r.current.groups.trend.fourHour,'unknown');
      assert.equal(r.interpretation,'same_current_knowledge_recalculation');
      assert.equal(r.current.groups.flow.state,'unknown');
    """,
        data={
            "previous": {
                "four_hour": context.previous_four_hour.model_dump(mode="json"),
                "daily": context.previous_daily.model_dump(mode="json"),
            },
            "current": current,
            "asOf": (four.published_at + timedelta(minutes=1)).isoformat(),
        },
    )
