"""Different-speed systems are contexts, not a consensus gate."""

import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).parents[1] / "app/static/pages/research"
PRIMARY = json.dumps((ROOT / "primary_context.js").as_uri())
SITUATIONS = json.dumps((ROOT / "situations.js").as_uri())
IMPORTS = (
    "import assert from 'node:assert/strict';"
    f"import{{classifyPrimarySystems,classifyPriceContext,applyPrimaryContext}}from {PRIMARY};"
    f"import{{classifyFlow}}from {SITUATIONS};"
)
FRAME = """
function frame(tf,ema,vegas) {
  const series={asset:'BTC',product:'SPOT',timeframe:tf};
  return {series,trend_systems:{formula_version:'ema-vegas-arrangement-v3',
    confirmation_basis:'period_complete_arrangement',history_contiguous:true,
    ema_maturity:'ready',vegas_maturity:'ready',ema_direction:ema,vegas_direction:vegas},
    snapshot:{snapshot_id:tf,analysis:{series,event_time_ms:100}}};
}
"""


def node(script):
    result = subprocess.run(
        ["node", "--input-type=module", "-e", IMPORTS + FRAME + script],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stderr


def test_all_primary_and_price_context_combinations_preserve_filter():
    node("""
const d=['bullish_alignment','bearish_alignment','mixed'],ids=new Set();
for(const ema of d) for(const vegas of d) {
  const input=frame('4h',ema,vegas).trend_systems,before=JSON.stringify(input);
  const r=classifyPrimarySystems(input);
  assert.equal(JSON.stringify(input),before);assert.ok(r.known);ids.add(r.state);
  assert.equal(r.filter,vegas===d[0]?'no_short':vegas===d[1]?'no_long':'none');
}
assert.equal(ids.size,9);
for(const a of ['above','at','below','unknown'])
for(const b of ['above','at','below','unknown'])
for(const l of ['positive','zero','negative','unknown'])
for(const h of ['positive','zero','negative','unknown']) {
  const r=classifyPriceContext({
    indicatorContext:{fourHour:{vwap50Position:a,vwap100Position:b}},
    momentum:{fourHour:{macdLine:l,macdHistogram:h}}});
  assert.ok(r.state);assert.equal(r.family,'same_price_volume_input');
  assert.ok(!('score'in r));
}
""")


def test_price_repair_is_distinct_from_reversal_and_missing_is_not_neutral():
    node("""
const r=classifyPriceContext({
  indicatorContext:{fourHour:{vwap50Position:'below',vwap100Position:'below'}},
  momentum:{fourHour:{macdLine:'negative',macdHistogram:'positive'}}});
assert.equal(r.state,'weak_position_repair');assert.match(r.text,/尚不足以确认反转/);
assert.equal(classifyPriceContext({}).state,'unknown');
const incomplete=frame('4h','bearish_alignment','unavailable').trend_systems;
incomplete.vegas_maturity='immature';
const c=classifyPrimarySystems(incomplete);
assert.equal(c.ema,'down');assert.equal(c.vegas,'unknown');
assert.equal(c.state,'incomplete');assert.equal(c.filter,'none');
""")


def test_transition_retains_shape_and_cross_family_consequences():
    node("""
const state={asset:'BTC',product:'SPOT',data:{prices:['1d','4h'].map(
  tf=>frame(tf,'bearish_alignment','mixed'))}};
const reading={availability:'published',inputIds:['1d','4h'],
  reasons:[{id:'market_situation',text:'old'}],
  scenarios:['long','short'].map(side=>({side,status:'waiting_structure',
    label:'等待结构',next:'核验边界'})),situation:{id:'trend_transition',
    groups:{structure:{long:'unknown',short:'unknown'},
      classic:{fourHour:{state:'inside',text:'上升楔形尚在边界内部'}}},
    conflicts:['ETF报告日方向与日线背景相反'],
    alternatives:['链上转移不等于实际卖出'],support:[],
    nextCheck:{kind:'structure',text:'观察边界'}}};
const r=applyPrimaryContext(reading,state);
assert.ok(r.primaryContext.fourHour.known);
assert.match(r.implication,/上升楔形尚在边界内部/);
const row=r.reasons.find(x=>x.id==='market_situation');
assert.match(row.text,/ETF报告日/);assert.match(row.text,/链上转移/);
""")


def test_729_primary_flow_cases_preserve_filter_and_structure_priority():
    node("""
const d=['bullish_alignment','bearish_alignment','mixed'];
for(const ema of d) for(const vegas of d) for(const price of [-1,0,1])
for(const spot of [-1,0,1]) for(const swap of [-1,0,1]) for(const oi of [-1,0,1]) {
  const state={asset:'BTC',product:'SPOT',data:{prices:[
    frame('1d',d[0],d[0]),frame('4h',ema,vegas)]}};
  const before=JSON.stringify(state),groups={structure:{long:'unknown',short:'unknown'},
    flow:classifyFlow({availability:'current',price,spot,swap,oi})};
  const reading={availability:'published',title:'原主线',regime:'unresolved',
    next:'原下一步',implication:'原解释',inputIds:['1d','4h'],reasons:[],
    scenarios:['long','short'].map(side=>({side,
      status:(side==='long'&&vegas===d[1]||side==='short'&&vegas===d[0])
        ?'vegas_filtered':'waiting_structure',label:'等待结构确认',
      next:side==='long'?'收复110，回踩守住':'失守90，反抽受阻'})),
    situation:{id:'trend_transition',groups,
      nextCheck:{kind:'structure',text:'核验结构'}}};
  const r=applyPrimaryContext(reading,state);
  assert.ok(r.primaryContext.fourHour.known);
  assert.equal(JSON.stringify(state),before);assert.equal(r.scenarios.length,2);
  assert.doesNotMatch(r.next,/EMA.*VEGAS.*排列一致/);
  assert.ok(!('permission'in r)&&!('leverage'in r)&&!('probability'in r));
  if(vegas===d[0])assert.equal(r.scenarios[1].status,'vegas_filtered');
  if(vegas===d[1])assert.equal(r.scenarios[0].status,'vegas_filtered');
  const failed={...r,title:'原结构已失效',next:'等待新结构',situation:{...r.situation,
    id:'setup_invalidated',nextCheck:{kind:'structure',text:'等待新结构'}}};
  applyPrimaryContext(failed,state);
  assert.equal(failed.title,'原结构已失效');assert.equal(failed.next,'等待新结构');
}
""")
