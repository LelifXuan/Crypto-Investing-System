"""Reject malformed or stale calendar comparisons before drawing the daily chart."""

import subprocess
from pathlib import Path


def test_daily_etf_plot_requires_consistent_paired_sessions():
    module = Path(__file__).resolve().parents[1] / "app/static/pages/equityComparison.js"
    script = r"""
import assert from "node:assert/strict";
import {alignedPair, flowRun, matchesMarket, relativeValue} from "MODULE";

const days = Array.from({length:20}, (_,i) => ({
  day:new Date(Date.UTC(2026,10,2 + i + 2*Math.floor(i/5))).toISOString().slice(0,10),
  stock_pct:"1.02", benchmark_pct:"0", spread_pp:"1.02"
}));
const eligible = (values, status="ready", calendar=days) =>
  alignedPair({status,days:values},calendar,days.at(-1).day);
assert.ok(eligible(days));
const current = days.at(-1).day;
const board = days.map(d=>({day:d.day,net_pct:{WDC:"1.0200",AMD:"-3",SPY:"0"}}));
const match = (pair,stock="WDC",calendar=board) => matchesMarket(pair,calendar,current,stock);
const pair = {benchmark:"SPY",status:"ready",days,
  windows:[5,10,20].map(n=>({sessions:n,start:days.at(-n).day,count:n}))};
assert.ok(match(pair));
assert.ok(!match(pair,"AMD"));
assert.ok(!match({...pair,benchmark:"QQQ"}));
assert.ok(!match({...pair,windows:[{...pair.windows[0],count:4}]}));
assert.ok(!match({...pair,windows:[{...pair.windows[0],start:days.at(-6).day}]}));
assert.ok(!match({...pair,windows:pair.windows.slice(1)}));
const preciseDays = days.map(d=>({...d,stock_pct:"1."+"3".repeat(80)}));
const preciseBoard = days.map(d=>({day:d.day,net_pct:{WDC:"1."+"3".repeat(44),SPY:"0"}}));
assert.ok(match({...pair,days:preciseDays},"WDC",preciseBoard));
const missing = board.map(d=>({...d,net_pct:{WDC:"1.02",SPY:null}}));
assert.ok(!match(pair,"WDC",missing));
const run = (data, index) => flowRun(data,index,"WDC","SPY");
assert.equal(run(days,19).length,20);
assert.match(run(days,19).text,/净流入至少 20 个交易日/);
const seq = [[1,1],[null,1],["1E-12",null],[1,0],[1,2],[0,1],[-1,-1]]
  .map(([stock_pct,benchmark_pct],i) => ({day:days[i].day,stock_pct,benchmark_pct}));
assert.equal(run(seq,1).length,0);
assert.equal(run(seq,4).length,3);
assert.match(run(seq,4).text,
  /净流入至少 3 个交易日.*SPY 同向 1 天.*仅 WDC 净流入 1 天.*SPY 缺 1 天/);
assert.equal(run(seq,5).length,0);
assert.equal(run(seq,6).length,1);
assert.doesNotMatch(run(seq,6).text,/至少/);
assert.deepEqual(run(seq,3),run(seq.slice(0,4),3));
assert.ok(!eligible(days,"calendar_unavailable"));
assert.ok(!eligible(days,"not_current"));
assert.ok(!eligible(days.slice(1),"ready",days.slice(1)));
assert.ok(!eligible(days,"ready",days.slice().reverse()));
const replace = (i,d) => days.map((x,n) => n === i ? d : x);
const duplicate = replace(3,days[2]);
assert.ok(!eligible(duplicate,"incomplete",duplicate));
for (const value of [true,["1"]," ","0x1","NaN",undefined]) {
  assert.ok(!eligible(replace(2,{...days[2],stock_pct:value})));
}
assert.ok(!eligible(replace(2,{...days[2],spread_pp:null})));
const gap = i => replace(i,{...days[i],stock_pct:null,spread_pp:null});
assert.ok(!eligible(gap(0)));
assert.ok(eligible(gap(0),"incomplete"));
assert.ok(!eligible(gap(19),"incomplete"));
assert.equal(relativeValue(0),"0%");
assert.equal(relativeValue("-0.0001"),"-0.0001%");
assert.notEqual(relativeValue("-1E-12"),relativeValue("1E-12"));
assert.notEqual(relativeValue(null),relativeValue("0"));
"""
    subprocess.run(
        ["node", "--input-type=module", "-e", script.replace("MODULE", module.as_uri())],
        check=True,
    )
