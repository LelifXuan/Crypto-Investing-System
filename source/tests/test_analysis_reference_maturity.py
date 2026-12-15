"""Boundary semantics shared by the reference producer and browser fallback."""

import json
import subprocess
from decimal import Decimal
from pathlib import Path

import pytest

from app.services.computed_dataset_cache import ComputedDatasetCacheService

ROOT = Path(__file__).resolve().parents[1]


def series(closes, *, flat_range=False, zero_volume=False):
    rows = [
        dict(
            close=Decimal(c),
            high=Decimal(c) + (0 if flat_range else 1),
            low=Decimal(c) - (0 if flat_range else 1),
            volume=Decimal(0 if zero_volume else 1),
        )
        for c in closes
    ]
    service = ComputedDatasetCacheService(None)
    return [service._build_closed_indicator_series(rows, g) for g in ("core", "secondary")]


@pytest.mark.parametrize("length", [1, 8, 14, 15, 20, 26, 33, 34, 49, 50, 59, 60, 99, 100, 110])
def test_full_lookback_boundaries_and_true_zero_rsi(length):
    core, secondary = series([200 - i for i in range(length)])
    first = {
        "rsi_14": 15,
        "macd_line": 26,
        "macd_signal": 34,
        "macd_hist": 34,
        "bbands_middle": 20,
        "cci_20": 20,
        "kdj_k": 9,
        "vwap_50": 50,
        "vwap_100": 100,
        "vwap_slope_10": 60,
        "vwap_spread_pct": 100,
    }
    for key, n in first.items():
        values = {**core, **secondary}[key]
        assert values[: min(length, n - 1)] == [None] * min(length, n - 1), key
        if length >= n:
            assert values[n - 1] is not None, key
    if length >= 15:
        assert core["rsi_14"][-1] == "0"


def test_flat_is_not_overbought_oversold_or_zero_range_cci():
    core, secondary = series([100] * 120, flat_range=True)
    for key in ("rsi_14",):
        assert core[key] == [None] * 120
    for key in ("kdj_k", "kdj_d", "kdj_j", "cci_20", "percent_b"):
        assert secondary[key] == [None] * 120, key
    # A real zero width/momentum is distinct from an undefined ratio.
    assert secondary["bbands_width"][-1] == "0"
    assert core["macd_hist"][-1] == "0"


def test_zero_volume_has_no_cost_or_cost_relationship():
    _, secondary = series([100 + i for i in range(120)], zero_volume=True)
    for key in (
        "vwap_50",
        "vwap_100",
        "vwap_short",
        "vwap_long",
        "vwap_spread_pct",
        "price_vs_vwap_short_pct",
        "price_vs_vwap_long_pct",
        "vwap_slope_10",
    ):
        assert secondary[key] == [None] * 120, key


def test_browser_fallback_matches_closed_backend_boundaries_and_math():
    module = (ROOT / "app/static/pages/analysisMaturity.js").as_uri()
    vectors = []
    for closes, flat in [
        ([100] * 120, True),
        ([300 - i for i in range(120)], False),
        ([100 + i % 7 + (i % 3) / 4 for i in range(120)], False),
    ]:
        core, secondary = series([str(v) for v in closes], flat_range=flat)
        vectors.append(
            dict(
                closes=closes,
                highs=[v + (0 if flat else 1) for v in closes],
                lows=[v - (0 if flat else 1) for v in closes],
                expected={**core, **secondary},
            )
        )
    script = """import fs from 'node:fs';
import assert from 'node:assert/strict';
import {referenceRsi,referenceKdj,referenceCci,
  applyReferenceMaturity,describeReferenceMacd} from MODULE;
for(const row of VECTORS) {
  const kdj=referenceKdj(row.highs,row.lows,row.closes), expected=row.expected;
  for(const [key,values] of Object.entries({rsi_14:referenceRsi(row.closes),
      kdj_k:kdj.k,kdj_d:kdj.d,kdj_j:kdj.j,cci_20:referenceCci(row.highs,row.lows,row.closes)})) {
    assert.equal(values.length,120);
    values.forEach((v,i)=>expected[key][i]===null ? assert.equal(v,null,key+':'+i)
      : assert.ok(Math.abs(v-Number(expected[key][i]))<1e-8,key+':'+i));
  }
}
const periods={ema6:6,ema12:12,ema24:24,ema52:52,vegasFastLow:144,
  vegasFastHigh:169,vegasSlowLow:576,vegasSlowHigh:676};
const seed=Array.from({length:677},(_,i)=>100+i);
const original={rsiValues:Array(120).fill(0),
  ...Object.fromEntries(Object.keys(periods).map(key=>[key,seed])),
  boll:{upper:seed,lower:seed,middle:seed,width:seed,percentB:seed},
  macdValues:{line:Array(120).fill(1),signal:Array(120).fill(1),hist:Array(120).fill(0)},
  vwapValues:{vwap50:Array(120).fill(1),vwap100:Array(120).fill(1),
    spreadPct:Array(120).fill(0),slope10:Array(120).fill(0)}};
const result=applyReferenceMaturity(original);
for(const [key,n] of Object.entries(periods)){
  assert.deepEqual(result[key].slice(0,n-1),Array(n-1).fill(null));
  assert.deepEqual(result[key].slice(n-1),seed.slice(n-1));
  assert.equal(original[key][0],100);
}
for(const series of Object.values(result.boll)){
  assert.deepEqual(series.slice(0,19),Array(19).fill(null));
  assert.equal(series[19],119);
}
const obv=(obvValues)=>applyReferenceMaturity({obvValues});
assert.deepEqual(obv([0]).obvValues,[null]);
assert.deepEqual(obv([0,0]).obvValues,[0,0]);
assert.equal(obv(seed.slice(0,19)).obvBaseline,null);
assert.equal(obv([...seed,null]).obvBaseline,null);
assert.equal(obv(seed.slice(0,20)).obvBaseline,109.5);
assert.equal(obv([null,...seed.slice(0,20)]).obvBaseline,109.5);
assert.equal(obv(Array(20).fill(0)).obvBaseline,0);
for(const [values,n] of [[result.rsiValues,15],[result.macdValues.line,26],
  [result.macdValues.hist,34],
  [result.vwapValues.vwap50,50],[result.vwapValues.vwap100,100],
  [result.vwapValues.spreadPct,100],[result.vwapValues.slope10,60]]) {
  assert.ok(values.slice(0,n-1).every(v=>v===null));assert.notEqual(values[n-1],null);
}
assert.equal(original.rsiValues[0],0);assert.equal(result.rsiValues[14],0);
assert.match(describeReferenceMacd(null,null,null),/待确认/);
assert.equal(describeReferenceMacd(1,-2,-3,0),'MACD 零轴下方出现正柱，反弹动量改善。');
assert.equal(describeReferenceMacd(-1,2,3,0),'MACD 零轴上方出现负柱，上行动能回落。');
assert.match(describeReferenceMacd(1,2,1,2),/正柱收敛/);
assert.match(describeReferenceMacd(-1,-2,-1,-2),/负柱收敛/);
assert.match(describeReferenceMacd(1,2,1,null),/缺少可比前值/);
""".replace("MODULE", json.dumps(module)).replace(
        "VECTORS", "JSON.parse(fs.readFileSync(0,'utf8'))"
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        input=json.dumps(vectors),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
