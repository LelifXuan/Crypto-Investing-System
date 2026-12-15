"""Close-direction volume and unbounded deviation must not imply fund flows or reversal."""

import json
import subprocess
from pathlib import Path

import pytest

MODULE = (Path(__file__).parents[1] / "app/static/pages/analysisMaturity.js").as_uri()
ANALYSIS_MODULE = (Path(__file__).parents[1] / "app/static/pages/analysis.js").as_uri()


def run(script):
    result = subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            "import assert from 'node:assert/strict';"
            f"import {{describeReferenceObv as obv,describeReferenceCci as cci}} from '{MODULE}';"
            f"import {{classifyDirectionalBias,readAnalysisEvidence}} from '{ANALYSIS_MODULE}';"
            + script,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("price_sign", [-1, 0, 1])
@pytest.mark.parametrize("volume_sign", [-1, 0, 1])
def test_obv_zero_anchor_and_all_price_volume_combinations(price_sign, volume_sign):
    run(
        f"const prices=Array.from({{length:6}},(_,i)=>100+i*{price_sign});"
        f"const volumes=Array.from({{length:6}},(_,i)=>i*{volume_sign});"
        "const before=JSON.stringify([volumes,prices]);const text=obv(volumes,prices);"
        "assert.notEqual(text,'—');assert.equal(JSON.stringify([volumes,prices]),before);"
        f"assert.equal(text.includes('同步'),{json.dumps(price_sign * volume_sign > 0)});"
        f"assert.equal(text.includes('量价分歧'),{json.dumps(price_sign * volume_sign < 0)});"
        "assert.doesNotMatch(text,/吸筹|资金流入|主动买入|确认反转|底部/);"
        # The zero from which OBV is initialized is arbitrary; translating it
        # must never change this relative interpretation.
        "assert.equal(obv(volumes.map(v=>v-1000),prices),text);"
    )


def test_missing_obv_is_not_zero_or_neutral_and_only_comparable_tail_is_used():
    run(
        "const p=[100,101,102,103,104,105],v=[0,1,2,3,4,5];"
        "for(const invalid of [[],[1,2],[0,1,2,3,4,null],[0,1,NaN,3,4,5],"
        "[0,1,2,3,4,Infinity]]) assert.equal(obv(invalid,p),'—');"
        "assert.equal(obv(v,[100,101,102,103,null,105]),'—');"
        "assert.equal(obv(v,p.slice(1)),'—');"
        "assert.equal(obv([null,...v],[null,...p]),obv(v,p));"
        "assert.match(obv([-5,-4,-3,-2,-1,0],p),/同步上升/);"
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (-201, "负向偏离较大"),
        (-200, "负向偏离较大"),
        (-199.99, "负向偏离，"),
        (-100, "负向偏离，"),
        (-99.99, "负100至零之间"),
        (0, "CCI为零"),
        (99.99, "零至100之间"),
        (100, "正向偏离，"),
        (199.99, "正向偏离，"),
        (200, "正向偏离较大"),
        (201, "正向偏离较大"),
    ],
)
def test_cci_thresholds_describe_deviation_without_predicting_reversal(value, expected):
    run(
        f"const text=cci({value});assert.ok(text.includes({json.dumps(expected)}));"
        "assert.doesNotMatch(text,/吸筹|超跌修复|反弹弹性|必涨|必跌|买入|卖出/);"
    )


def test_missing_cci_is_distinct_from_real_zero():
    run(
        "for(const x of [null,undefined,NaN,Infinity,-Infinity,'0'])"
        "assert.equal(cci(x),'—');assert.notEqual(cci(0),'—');"
    )


@pytest.mark.parametrize("value,expected", [(1, "高于"), (-1, "低于")])
def test_reference_aggregate_does_not_relabel_obv_as_fund_flows(value, expected):
    run(
        f"const result=classifyDirectionalBias({{obvLatest:{value},obvBaseline:0}});"
        f"assert.ok(result.summary.includes('OBV{expected}20根均值'));"
        "assert.doesNotMatch(result.summary,/流入|流出|资金|吸筹/);"
    )


def test_direction_does_not_rank_missing_ema_or_directional_index_as_zero():
    run("""
      const bias = input => classifyDirectionalBias({rsi:60,...input});
      assert.equal(bias({ema6:10,ema24:9,ema52:null}).score,0.5);
      assert.equal(bias({ema6:null,ema24:9,ema52:10}).score,0.5);
      assert.equal(bias({adx:30,plusDi:20,minusDi:null}).score,0.5);
      assert.equal(bias({adx:30,plusDi:20,minusDi:0}).score,2);
      assert.equal(bias({ema6:10,ema24:9,ema52:8}).score,2.5);
    """)


def test_volume_evidence_keeps_zero_bars_and_rejects_incomplete_windows():
    run("""
      const read=volumes=>readAnalysisEvidence({
        timeframe:'1d',candles:volumes.map((volume,i)=>({
          open:100+i,low:99+i,high:103+i,close:101+i,volume
        }))
      },{includeCharts:true}).find(row=>row.key==='volume');
      const base=[...Array(20).fill(100),400,100,100,100,100];
      assert.match(read([...base,0]).text,/本根成交量为零/);
      for (const v of [null,-1,undefined]) {
        assert.match(read([...base,v]).text,/不完整/);
      }
      assert.doesNotMatch(read([...base.slice(0,-1),0,100]).text,/放大/);
      assert.match(read([...base,400]).text,/明显放量/);
      assert.match(read([...Array(20).fill(0),1,2,3,4,5]).text,/基准期没有/);
      assert.match(read(Array(9).fill(100)).text,/样本不足/);
      assert.doesNotMatch(read(Array(10).fill(100)).text,/样本不足/);
    """)
