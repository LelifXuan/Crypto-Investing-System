"""Display windows preserve published UTC dates, missing values and source bytes."""

import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("days", "expected"),
    [
        (0, ["all"]),
        (1, ["all"]),
        (16, ["all"]),
        (30, ["all"]),
        (31, ["30D", "all"]),
        (90, ["30D", "all"]),
        (91, ["30D", "90D", "all"]),
        (180, ["30D", "90D", "all"]),
        (181, ["30D", "90D", "180D", "all"]),
        (366, ["30D", "90D", "180D", "365D", "all"]),
    ],
)
def test_window_choices_require_distinct_real_history(days, expected):
    module = (Path(__file__).parents[1] / "app/static/pages/btcChartScope.js").as_uri()
    script = f"""
      import assert from 'node:assert/strict';
      import {{historyWindowState}} from {module!r};
      const asOf='2026-10-29T12:00:00Z';
      const labels=Array.from({{length:{days}}},(_,i)=>
        new Date(Date.parse(asOf)-({days}-1-i)*86400000).toISOString());
      const chart={{labels,datasets:[{{data:labels.map((_,i)=>i)}}]}};
      const before=JSON.stringify(chart);
      const state=historyWindowState(chart,{{selected:'365D',asOf}});
      assert.deepEqual(state.values,{expected!r});
      assert.equal(state.selected,{("365D" if days == 366 else "all")!r});
      assert.equal(state.points,{days});
      assert.equal(JSON.stringify(chart),before);
    """
    subprocess.run(["node", "--input-type=module", "-e", script], check=True)


def test_history_range_counts_values_keeps_gaps_and_rejects_future_samples():
    module = (Path(__file__).parents[1] / "app/static/pages/btcChartScope.js").as_uri()
    script = f"""
      import assert from 'node:assert/strict';
      import {{historyWindowState,historyCoverage,historyRangeLabel,
        projectBtcChart}} from {module!r};
      const asOf='2026-10-29T12:00:00Z';
      const chart={{labels:['2025-01-01','2026-10-28T16:00:00Z','2026-10-28T10:00:00Z',
        '2026-10-29T11:00:00Z','2026-10-29T13:00:00Z','bad','2026-10-29T10:00:00Z'],
        datasets:[{{data:[null,0,'2',3,4,5,false]}}]}};
      const state=historyWindowState(chart,{{selected:'365D',asOf}});
      assert.deepEqual(state.values,['all']);
      assert.equal(state.points,3);
      assert.equal(historyRangeLabel(state),'2026-10-28 10:00 至 2026-10-29 11:00 UTC');
      assert.equal(historyRangeLabel(historyCoverage({{labels:['2026-10-28'],
        datasets:[{{data:[1]}}]}},asOf)),'2026-10-28 UTC');
      const view=projectBtcChart(chart,{{window:'all',asOf}});
      assert.equal(view.datasets[0].data[0],null);
      assert(!view.labels.includes('2026-10-29T13:00:00Z'));
      assert(!view.labels.includes('bad'));
      const sparse={{labels:['2025-01-01','2026-10-28','2026-10-29'],
        datasets:[{{data:[1,2,3]}}]}};
      assert.deepEqual(historyWindowState(sparse,{{asOf}}).values,['all']);
      assert.deepEqual(historyWindowState(sparse,{{asOf:'unknown'}}).values,['all']);
      assert.equal(historyWindowState({{labels:sparse.labels,datasets:[{{data:[null,'',false]}}]}},
        {{asOf}}).points,0);
    """
    subprocess.run(["node", "--input-type=module", "-e", script], check=True)


def test_history_projection_uses_snapshot_utc_day_and_preserves_alignment():
    module = (Path(__file__).parents[1] / "app/static/pages/btcChartScope.js").as_uri()
    script = f"""
      import assert from 'node:assert/strict';
      import {{projectBtcChart}} from {module!r};
      const chart={{labels:['2026-09-25','2026-09-26','2026-10-24','2026-10-26','2026-10-27'],
        datasets:[{{label:'OI',data:[1,2,null,4,5]}},{{label:'IV',data:[6,7,8]}}],
        annotations:[{{type:'horizontalLine',value:1}}],metadata:{{actual_window:'365D'}}}};
      const original=JSON.stringify(chart);
      const view=projectBtcChart(chart,{{window:'30D',asOf:'2026-10-26T23:00:00Z'}});
      assert.deepEqual(view.labels,['2026-10-24','2026-10-26']);
      assert.deepEqual(view.datasets[0].data,[null,4]);
      assert.deepEqual(view.datasets[1].data,[8,null]);
      assert.equal(view.metadata.actual_window,'30D');
      assert.equal(view.metadata.data_points,2);
      assert.equal(JSON.stringify(chart),original);
      assert.deepEqual(projectBtcChart(chart,{{window:'365D',asOf:'2026-10-26'}}).labels,
        chart.labels.slice(0,-1));
      assert.deepEqual(projectBtcChart(chart,{{window:'30D',asOf:'bad'}}).labels,chart.labels);
    """
    subprocess.run(["node", "--input-type=module", "-e", script], check=True)


def test_strike_projection_keeps_edges_and_does_not_modify_other_charts():
    module = (Path(__file__).parents[1] / "app/static/pages/btcChartScope.js").as_uri()
    script = f"""
      import assert from 'node:assert/strict';
      import {{projectBtcChart}} from {module!r};
      const chart={{labels:[75000,90000,100000,110000,125000],
        datasets:[{{label:'Call OI',data:[1,2,3,4,5]}}]}};
      const original=JSON.stringify(chart);
      assert.deepEqual(projectBtcChart(chart,{{spotPrice:100000,strikeRangePct:'10'}}).labels,
        [90000,100000,110000]);
      assert.deepEqual(projectBtcChart(chart,{{spotPrice:100000,strikeRangePct:'all'}}),
        {{...chart,metadata:{{data_points:5}}}});
      assert.deepEqual(projectBtcChart(chart,{{spotPrice:null,strikeRangePct:'10'}}).labels,
        chart.labels);
      assert.equal(JSON.stringify(chart),original);
    """
    subprocess.run(["node", "--input-type=module", "-e", script], check=True)


def test_option_history_trims_empty_edges_but_preserves_interior_gaps_and_raw_clocks():
    module = (Path(__file__).parents[1] / "app/static/pages/btcChartScope.js").as_uri()
    script = f"""
      import assert from 'node:assert/strict';
      import {{projectBtcChart,historyCoverage}} from {module!r};
      const chart={{labels:['2026-06-07','2026-11-17','2026-11-18','2026-11-19','2026-11-20'],
        datasets:[{{data:[null,0,null,'0.031',null],observed_at:['a','b','c','d','e']}}],metadata:{{}}}};
      const before=JSON.stringify(chart);
      const value=projectBtcChart(chart,{{window:'all',asOf:'2026-11-20',trimEmptyEdges:true}});
      assert.deepEqual(value.labels,['2026-11-17','2026-11-18','2026-11-19']);
      assert.deepEqual(value.datasets[0].data,[0,null,'0.031']);
      assert.deepEqual(value.datasets[0].observed_at,['b','c','d']);
      assert.equal(historyCoverage(value,'2026-11-20').points,2);
      assert.equal(JSON.stringify(chart),before);
      assert.equal(projectBtcChart(chart,{{window:'all',asOf:'2026-11-20'}}).labels.length,5);
      const missing={{...chart,datasets:[{{data:[null,'',false,undefined,null]}}]}};
      assert.deepEqual(projectBtcChart(missing,{{trimEmptyEdges:true}}).labels,[]);
    """
    subprocess.run(["node", "--input-type=module", "-e", script], check=True)
