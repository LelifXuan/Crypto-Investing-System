"""Finite context states, priority, unknowns, and source-isolated adaptation."""

import json
import subprocess
from datetime import timedelta
from pathlib import Path

import pytest
from test_research_indicator_context import sample

from app.schemas.research_indicator_context import CONTEXT_STATES, ResearchIndicatorContextInputs
from app.services.research_indicator_context import indicator_context_frame

ROOT = Path(__file__).parents[1] / "app/static/pages/research"


@pytest.fixture
def context_state():
    four, history = sample([100 + i % 13 for i in range(120)])
    day, day_history = sample([100 + i % 7 for i in range(20)], timeframe="1d")
    cutoff = max(four.published_at, day.published_at) + timedelta(seconds=1)
    context = ResearchIndicatorContextInputs(
        as_of=cutoff,
        four_hour=indicator_context_frame(four, history),
        daily_snapshot_id=day.snapshot_id,
        daily_status="projected",
        daily=indicator_context_frame(day, day_history),
        volume_unit="base_asset",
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
                for s in (day, four)
            ],
        ),
        observations=dict(
            snapshot_id=four.snapshot_id,
            input_hash=four.analysis.input_hash,
            as_of=cutoff.isoformat(),
            price=dict(to_close_ms=four.analysis.event_time_ms),
            indicator_context=context.model_dump(mode="json"),
        ),
    )


def run(state, assertions):
    script = (
        "import assert from'node:assert/strict';import{readFileSync}from'node:fs';"
        "import{buildIndicatorContextInput,classifyIndicatorContext,indicatorContextConsequences,describeIndicatorContextChange}from"
        f"'{(ROOT / 'indicator_context.js').as_uri()}';"
        f"import{{compareDecimal}}from'{(ROOT / 'reasoning.js').as_uri()}';"
        f"import{{compareSituationGroups}}from'{(ROOT / 'situation_transitions.js').as_uri()}';"
        f"import{{classifySituation}}from'{(ROOT / 'situations.js').as_uri()}';"
        "const original=JSON.parse(readFileSync(0,'utf8'));let state=structuredClone(original);"
        "const adapt=()=>buildIndicatorContextInput(state,compareDecimal,"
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


def test_same_source_current_daily_and_chart_preferences_do_not_change_classification(
    context_state,
):
    run(
        context_state,
        """
      const input=adapt(),before=JSON.stringify(state),g=classifyIndicatorContext(input);
      assert.equal(g.state,'observed');assert.equal(input.references.length,2);
      assert.match(g.summary,/ADX/);assert.match(g.summary,/滚动50根VWAP/);assert.match(g.summary,/KDJ/);
      assert.equal(g.daily.vwap50Position,'unknown');
      assert.equal(JSON.stringify(state),before);
      state.timeframe='1d';state.chartScale='log';state.chartWindow=480;state.manualFib=['x','y'];
      assert.deepEqual(classifyIndicatorContext(adapt()),g);
    """,
    )


@pytest.mark.parametrize(
    "alter",
    [
        "state.observationsError=true",
        "state.priceReadError=true",
        "state.asset='ETH'",
        "state.product='SWAP'",
        "state.data.prices[1].status='stale_revalidating'",
        "state.observations.indicator_context.four_hour.input_hash='f'.repeat(64)",
        "state.observations.indicator_context.volume_unit='contracts'",
        "state.observations.indicator_context.formula_version='unknown'",
        "state.observations.indicator_context.working_precision_digits=64",
        "state.observations.indicator_context.four_hour.source_published_at='2099-01-01T00:00:00Z'",
    ],
)
def test_scope_stale_missing_and_future_are_excluded(context_state, alter):
    run(context_state, alter + ";assert.equal(classifyIndicatorContext(adapt()).state,'unknown');")


@pytest.mark.parametrize(
    ("value", "zone"),
    [
        ("19.999", "weak"),
        ("20", "developing"),
        ("24.999", "developing"),
        ("25", "strong"),
        ("100", "strong"),
    ],
)
def test_adx_thresholds_are_explicit_and_never_direction(context_state, value, zone):
    run(
        context_state,
        f"state.observations.indicator_context.four_hour.current.dmi.adx='{value}';"
        f"assert.equal(classifyIndicatorContext(adapt()).fourHour.adxZone,'{zone}');",
    )


def test_all_supported_finite_states_and_unknown_never_become_new_votes(context_state):
    run(
        context_state,
        "const states="
        + json.dumps({k: sorted(v) for k, v in CONTEXT_STATES.items()})
        + """;
      for(const [key,values]of Object.entries(states)) for(const value of values) {
        const group=classifyIndicatorContext({availability:'current',fourHour:{[key]:value}});
        assert.equal(group.fourHour[key],value);assert.equal(group.state,'observed');
        assert.equal(Object.hasOwn(group,'permission'),false);assert.equal(Object.hasOwn(group,'score'),false);
        assert.equal(Object.keys(group.fourHour).length,14);
      }
      const missing=classifyIndicatorContext({availability:'stale',fourHour:{adxZone:'strong'}});
      assert.equal(missing.state,'unknown');assert.equal(missing.summary,'');
    """,
    )


def test_direction_conflict_and_obv_divergence_are_symmetric_without_restoring_structure(
    context_state,
):
    run(
        context_state,
        """
      for(const trend of ['up','down']) {
        const opposite=trend==='up'?'down':'up';
        const ctx=classifyIndicatorContext({availability:'current',fourHour:{
          diSide:opposite,adxZone:'strong',adxChange:'rising',
          obvPrice5:trend==='up'?'rising':'falling',obvBalance:trend==='up'?'down_volume':'up_volume'}});
        const situation={id:'trend_follow',groups:{trend:{fourHour:trend}}};
        const result=indicatorContextConsequences(ctx,situation);
        assert.equal(result.conflicts.length,1);assert.match(result.conflicts[0],/侧别相反/);
        assert.equal(result.alternatives.length,1);assert.match(result.alternatives[0],/不能覆盖.*主动成交/);
        for(const id of ['structure_conflict','setup_invalidated','trend_structure_challenged'])
          assert.deepEqual(indicatorContextConsequences(ctx,{...situation,id}),
            {conflicts:[],alternatives:[]});
      }
    """,
    )


def test_kdj_cci_only_folded_reference_and_do_not_change_scenario_or_permission(context_state):
    run(
        context_state,
        """
      const base={availability:'current',trend:{availability:'current',daily:'up',fourHour:'up'}};
      const before=classifySituation(base);
      for(const kdjBand of ['low','high','middle']) for(const cciZone of ['low','high','zero']) {
        const after=classifySituation({...base,indicatorContext:{
          availability:'current',fourHour:{kdjBand,cciZone}}});
        assert.equal(after.id,before.id);assert.deepEqual(after.support,before.support);
        assert.deepEqual(after.conflicts,before.conflicts);
        assert.deepEqual(after.alternatives,before.alternatives);
        assert.deepEqual(after.nextCheck,before.nextCheck);
        assert.match(after.groups.indicatorContext.summary,/KDJ/);
      }
    """,
    )


def test_transition_distinguishes_coverage_and_known_threshold_change(context_state):
    run(
        context_state,
        """
      const situation=(fourHour)=>({groups:{indicatorContext:classifyIndicatorContext({
        availability:'current',fourHour})}});
      const before=situation({adxZone:'weak'}),after=situation({adxZone:'developing'});
      const changed=compareSituationGroups(before,after).find((x)=>x.group==='indicatorContext4h');
      assert.equal(changed.kind,'changed');
      assert.match(changed.text,/ADX区间由低于20变为20至25之间/);
      const coverage=compareSituationGroups(situation({}),after)
        .find((x)=>x.group==='indicatorContext4h');
      assert.equal(coverage.kind,'coverage_changed');assert.match(coverage.text,/不能当作/);
    """,
    )
