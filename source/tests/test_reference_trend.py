"""Configured reference trend parameters and VEGAS boundary semantics."""

import subprocess
from pathlib import Path


def test_reference_vegas_orders_both_bands_and_separates_touch_from_direction():
    module = (Path(__file__).resolve().parents[1] / "app/static/pages/analysisVegas.js").as_uri()
    script = f"""
      import {{referenceVegas}} from {module!r};
      import assert from 'node:assert/strict';
      const a={{trendSampleCount:700,ema12:[120,120],vegasFastLow:[100,100],
        vegasFastHigh:[110,110],vegasSlowLow:[80,80],vegasSlowHigh:[90,90]}};
      const candle={{low:'119',high:'121',close:'120'}};
      let text=referenceVegas(a,candle);
      assert.ok(text.includes('多头排列，不看空'));
      assert.ok(!text.includes('触及'));
      text=referenceVegas(a,{{low:'109',high:'121',close:'120'}});
      assert.ok(text.includes('多头排列，不看空') && text.includes('触及快轨'));
      assert.ok(text.includes('仍需结构确认'));
      assert.ok(referenceVegas({{...a,ema12:[120,105]}},candle).includes('触及快轨'));
      assert.ok(referenceVegas({{...a,ema12:[120,95]}},candle).includes('触及快轨'));
      // A fast band partially overlaps the slow one: no whole-band ordering.
      const mixed=referenceVegas({{...a,vegasFastLow:[85,85]}},candle);
      assert.ok(mixed.includes('纠缠') && !mixed.includes('多头排列'));
      const bear={{...a,ema12:[70,70],vegasFastLow:[80,80],vegasFastHigh:[90,90],
        vegasSlowLow:[100,100],vegasSlowHigh:[110,110]}};
      assert.ok(referenceVegas(bear,{{low:69,high:71,close:70}}).includes('空头排列，不看多'));
      assert.ok(referenceVegas({{...a,trendSampleCount:675}},candle).includes('周期不足'));
      assert.ok(referenceVegas({{...a,ema12:[null,null]}},candle).includes('待确认'));
      assert.ok(referenceVegas(a,{{low:80,high:120,close:120}}).includes('触及快轨、慢轨'));
    """
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_reference_boll_width_is_a_ratio_and_levels_do_not_imply_changes():
    module = (
        Path(__file__).resolve().parents[1] / "app/static/pages/analysisVolatility.js"
    ).as_uri()
    script = f"""
      import {{bandwidthPercent,volatilityLevel}} from {module!r};
      import assert from 'node:assert/strict';
      assert.equal(bandwidthPercent(.06),6);
      assert.equal(bandwidthPercent(0),0);
      for(const absent of [null,undefined,NaN,Infinity,-1])
        assert.equal(bandwidthPercent(absent),null);
      const base=volatilityLevel(6,100,10000);
      assert.equal(base.label,'水平较低');
      assert.equal(base.text,'波动水平较低。');
      assert.ok(!/扩张|收缩/.test(base.text));
      assert.equal(volatilityLevel(6,.0001,.01).label,base.label);
      assert.equal(volatilityLevel(null,100,10000).label,'读数不全');
    """
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_reference_phase_does_not_turn_null_into_zero_or_bridge_a_gap():
    module = (Path(__file__).resolve().parents[1] / "app/static/pages/analysis.js").as_uri()
    script = f"""
      import {{classifyVolatilityPhase as phase}} from {module!r};
      import assert from 'node:assert/strict';
      const p=a=>phase({{bbands_width:a}});
      assert.equal(p([...Array(40).fill(1),null]),null);
      assert.equal(p([...Array(20).fill(1),null,...Array(20).fill(1)]),null);
      assert.equal(p(Array(40).fill(0)),null);
      assert.equal(p([...Array(40).fill(1),0]).key,'compression');
      assert.equal(p([...Array(19).fill(null),...Array(40).fill(1),1.5]).key,
                   'expansion_confirmed');
    """
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stdout + result.stderr
