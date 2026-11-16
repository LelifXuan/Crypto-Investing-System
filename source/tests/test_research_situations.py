"""Exhaustive discrete rule contracts; adapters and rendered integration are separate."""

import subprocess
from pathlib import Path

import pytest

MODULE = (Path(__file__).parents[1] / "app/static/pages/research/situations.js").as_uri()


def run(assertions: str) -> None:
    result = subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            "import assert from 'node:assert/strict';"
            f"import {{classifySituation,classifyTrend,classifyFlow,classifyActivity,"
            "classifyVolatility,classifyCosts,classifyLiquidations,classifyBackground}"
            f" from '{MODULE}';"
            "const base={availability:'current',trend:{availability:'current',daily:'up',"
            "fourHour:'up'},structure:{availability:'current',long:'unbroken',short:'unbroken'}};"
            + assertions,
        ],
        text=True,
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr


def test_all_trend_pairs_classified_without_treating_mixed_as_range() -> None:
    run("""
      let count=0;
      for(const daily of ['up','down','mixed','unknown']) {
        for(const fourHour of ['up','down','mixed','unknown']) {
          const input={availability:'current',daily,fourHour};
          const r=classifyTrend(input);
          assert.ok(['aligned','counter_daily','timing_unresolved','daily_unresolved',
            'transition','incomplete'].includes(r.state));
          assert.ok(!JSON.stringify(r).includes('range'));
          if(daily==='unknown'||fourHour==='unknown') assert.equal(r.state,'incomplete');
          if(daily===fourHour && ['up','down'].includes(daily)) assert.equal(r.state,'aligned');
          count++;
        }
      }
      assert.equal(count,16);
      assert.equal(classifyTrend({availability:'stale',daily:'up',fourHour:'up'}).state,'unknown');
    """)


def test_all_81_flow_combinations_are_total_and_do_not_identify_position_owners() -> None:
    run("""
      let count=0;
      for(const price of [-1,0,1]) for(const spot of [-1,0,1])
      for(const swap of [-1,0,1]) for(const oi of [-1,0,1]) {
        const input={availability:'current',price,spot,swap,oi};
        const before=JSON.stringify(input),r=classifyFlow(input);
        assert.equal(JSON.stringify(input),before);
        assert.equal(r.state,'observed');
        if(spot*swap===-1) {
          assert.equal(r.relation,'divergent');assert.equal(r.supports,'unknown');
        }
        if(r.supports!=='unknown') {assert.equal(price,spot);assert.equal(spot,swap);}
        assert.ok(!/确定|必然|净流入|胜率/.test(r.text));
        count++;
      }
      assert.equal(count,81);
    """)


@pytest.mark.parametrize(
    ("price", "swap", "oi", "expected"),
    [
        (1, 1, -1, "short_covering_candidate"),
        (-1, -1, -1, "long_exit_candidate"),
        (1, 1, 1, "buy_expansion_candidate"),
        (-1, -1, 1, "sell_expansion_candidate"),
        (0, -1, 1, "buy_absorption_candidate"),
        (0, 1, 1, "sell_absorption_candidate"),
        (1, -1, -1, "buy_absorption_candidate"),
        (-1, 1, -1, "sell_absorption_candidate"),
        (0, 0, 0, "unresolved"),
    ],
)
def test_participation_explanations_are_conditional(price, swap, oi, expected) -> None:
    run(
        f"assert.equal(classifyFlow({{availability:'current',price:{price},"
        f"spot:0,swap:{swap},oi:{oi}}}).participation,'{expected}');"
    )


def test_unavailable_or_invalid_flow_cannot_contribute_evidence() -> None:
    run("""
      for(const availability of ['missing','stale','unverified',null]) {
        assert.equal(classifyFlow({availability,price:1,spot:1,swap:1,oi:1}).state,'unknown');
      }
      for(const bad of [null,undefined,true,'1',2,0.1,NaN,Infinity]) {
        for(const field of ['price','spot','swap','oi']) {
          assert.equal(classifyFlow({availability:'current',price:1,spot:1,swap:1,oi:1,
            [field]:bad}).state,'unknown');
        }
      }
    """)


def test_global_availability_overrides_all_market_classification() -> None:
    run("""
      for(const availability of ['missing','stale','unverified',undefined,'nonsense']) {
        const r=classifySituation({...base,availability,
          structure:{availability:'current',long:'retest',short:'invalidated'},
          flow:{availability:'current',price:1,spot:1,swap:1,oi:1}});
        assert.ok(r.id.startsWith('availability_'));
        assert.equal(r.groups.trend.state,'unknown');
        assert.equal(r.groups.flow.state,'unknown');
        assert.equal(r.support.length,0);
      }
    """)


def test_structural_failure_cannot_be_repaired_by_flow_or_volume() -> None:
    run("""
      const r=classifySituation({...base,
        structure:{availability:'current',long:'invalidated',short:'unbroken'},
        flow:{availability:'current',price:1,spot:1,swap:1,oi:1},
        activity:{availability:'current',ratioToPrior20:1}});
      assert.equal(r.id,'setup_invalidated');
      assert.match(r.next,/失效价/);
      assert.match(r.explanation,/不能恢复/);
    """)


def test_opposite_structural_conditions_are_not_arbitrarily_chosen() -> None:
    run("""
      for(const long of ['breakout','retest']) for(const short of ['breakout','retest']) {
        const r=classifySituation({...base,structure:{availability:'current',long,short}});
        assert.equal(r.id,'structure_conflict');
        assert.ok(r.conflicts.length);
      }
    """)


def test_new_episode_can_supersede_old_failure_only_with_explicit_chronology() -> None:
    run("""
      const structure={availability:'current',long:'retest',short:'invalidated'};
      assert.equal(classifySituation({...base,structure}).id,'structure_conflict');
      assert.equal(classifySituation({...base,structure:{...structure,
        eventTimes:{long:200,short:100}}}).id,'structure_retest');
      assert.equal(classifySituation({...base,structure:{...structure,
        eventTimes:{long:100,short:200}}}).id,'setup_invalidated');
      assert.equal(classifySituation({...base,structure:{...structure,
        eventTimes:{long:200,short:200}}}).id,'structure_conflict');
    """)


def test_cross_group_conflicts_enter_joint_result_and_unknown_is_not_a_vote() -> None:
    run("""
      const input={...base,structure:{availability:'current',long:'breakout',short:'unbroken'},
        activity:{availability:'current',ratioToPrior20:-1},
        flow:{availability:'current',price:1,spot:1,swap:-1,oi:1}};
      const before=JSON.stringify(input),r=classifySituation(input);
      assert.equal(JSON.stringify(input),before);
      assert.equal(r.id,'breakout_pending_retest');
      assert.ok(r.conflicts.some(v=>v.includes('现货与合约')));
      assert.ok(r.conflicts.some(v=>v.includes('此前20根')));
      assert.match(r.next,/另一根闭合/);
      const missing=classifySituation({...base,flow:{availability:'missing'}});
      assert.equal(missing.id,'trend_aligned_waiting_structure');
      assert.equal(missing.conflicts.length,0);
    """)


def test_retest_against_trend_does_not_override_vegas_filter() -> None:
    run("""
      const r=classifySituation({...base,
        structure:{availability:'current',long:'unbroken',short:'retest'}});
      assert.equal(r.id,'structure_retest');
      assert.match(r.explanation,/逆日线/);
      assert.ok(r.conflicts.some(v=>v.includes('不解除VEGAS')));
      assert.ok(r.alternatives.length);
      const held=classifySituation({...base,
        structure:{availability:'current',long:'held',short:'unbroken'}});
      assert.equal(held.id,'prior_retest_held');
      assert.match(held.title,/没有新触发/);
    """)


def test_price_countermove_does_not_reclassify_ema_alignment() -> None:
    run("""
      for(const daily of ['up','down']) {
        const r=classifySituation({...base,
          trend:{availability:'current',daily,fourHour:daily},
          position:{availability:'current',relativeToEMA30:daily==='up' ? -1 : 1}});
        assert.equal(r.id,'aligned_price_pullback');
        assert.equal(r.groups.trend.state,'aligned');
        assert.ok(r.conflicts.some(t=>t.includes('相反一侧')));
      }
    """)


def test_volume_comparison_is_not_a_trend_or_a_fabricated_quantile() -> None:
    run("""
      for(const ratioToPrior20 of [-1,0,1]) {
        assert.notEqual(classifyActivity({availability:'current',ratioToPrior20}).state,'unknown');
      }
      assert.equal(classifyActivity({availability:'current',ratioToPrior20:'high'}).state,'unknown');
      assert.equal(classifyActivity({availability:'stale',ratioToPrior20:1}).state,'unknown');
    """)


def test_single_volatility_level_cannot_establish_expansion() -> None:
    run("""
      assert.equal(classifyVolatility({availability:'current',levelObserved:true,change:1}).state,'level_only');
      assert.equal(classifyVolatility({availability:'current',change:1}).state,'unknown');
      assert.equal(classifyVolatility({availability:'current',levelObserved:true,
        comparison:'adjacent_closed',change:-1}).state,'contracting');
      assert.equal(classifyVolatility({availability:'stale',comparison:'adjacent_closed',change:1}).state,'unknown');
    """)


def test_cost_and_liquidation_cases_never_claim_crowding_or_risk_exhaustion() -> None:
    run("""
      for(const level of [-1,0,1]) for(const change of [-1,0,1]) {
        const r=classifyCosts({availability:'current',level,change});
        assert.notEqual(r.state,'unknown');assert.equal(r.crowding,'unknown');
        assert.match(r.text,/不能据此判定拥挤/);
        const l=classifyLiquidations({availability:'current',side:level,totalChange:change});
        assert.notEqual(l.state,'unknown');assert.match(l.text,/不能据此确认风险出清/);
      }
      assert.equal(classifyCosts({availability:'stale',level:1,change:1}).state,'unknown');
      assert.equal(classifyLiquidations({availability:'current',side:0,
        totalChange:0,reportedZero:true}).state,'reported_zero');
      const r=classifySituation({...base,costs:{availability:'current',level:1,change:1},
        liquidation:{availability:'current',side:1,totalChange:1}});
      assert.equal(r.id,'trend_aligned_waiting_structure');
    """)


def test_all_576_trend_and_structure_pairs_are_deterministic_and_side_effect_free() -> None:
    run("""
      let count=0;
      const phases=['unbroken','breakout','retest','held','invalidated','unknown'];
      for(const daily of ['up','down','mixed','unknown'])
      for(const fourHour of ['up','down','mixed','unknown'])
      for(const long of phases) for(const short of phases) {
        const input={...base,trend:{availability:'current',daily,fourHour},
          structure:{availability:'current',long,short}};
        const before=JSON.stringify(input),r=classifySituation(input);
        assert.equal(JSON.stringify(input),before);
        assert.deepEqual(r,classifySituation(input));
        assert.ok(r.id && r.title && r.next && r.explanation);
        assert.ok(!['permission','position','leverage','probability'].some(k=>k in r));
        count++;
      }
      assert.equal(count,576);
    """)
