"""Cross-family classification is descriptive and never replaces structure gates."""

from copy import deepcopy
from datetime import datetime

import pytest
from test_research_calendar import calendar
from test_research_eth_staking_browser import synthetic_view
from test_research_eth_withdrawal_browser import flow_view
from test_research_flow import joint_state
from test_research_liquidity_browser import liquidity_view
from test_research_macro_browser import macro_view
from test_research_onchain_browser import onchain_view
from test_research_publication import publisher as publisher
from test_research_readings import capture_request, reading_output
from test_research_reasoning import NOW
from test_research_situations import run

from app.services.research_reading_inputs import ReadingError
from app.services.research_readings import ReadingService
from app.services.research_supply_schedule import BUILTIN_HYPE_SCHEDULE


def test_background_families_classify_only_current_well_scoped_states():
    run("""
      const cases={
        etf:{availability:'current',direction:1},
        calendar:{availability:'current',state:'within_4h',eventName:'美国 CPI'},
        liquidity:{availability:'current',book:'within_capture',tape:'partial_messages'},
        onchain:{availability:'current',state:'in_excess',retrospectiveLabels:true},
        staking:{availability:'current',state:'protocol_waiting_stages',sale:'not_observed'},
        withdrawals:{availability:'current',state:'executed_withdrawals',sale:'not_observed'},
        supplyPlan:{availability:'current',state:'planned_unlock',sameDay:true},
        buyback:{availability:'current',state:'single_gross_buyback'},
        macro:{policy:{availability:'current',recent:true}},
        vegas:{availability:'current',state:'channel_contact',channels:['fast']},
        fibonacci:{availability:'current',state:'price_reference'},
      };
      const before=JSON.stringify(cases),groups=classifyBackground(cases);
      assert.equal(JSON.stringify(cases),before);
      assert.equal(Object.keys(groups).length,11);
      for(const [name,input] of Object.entries(cases)) {
        assert.notEqual(groups[name].state,'unknown',name);
        for(const availability of ['stale','missing','unverified']) {
          const bad=name==='macro' ? {policy:{availability}} : {...input,availability};
          assert.equal(classifyBackground({[name]:bad})[name].state,'unknown',name);
        }
      }
    """)


def test_etf_daily_reports_add_context_without_changing_structure_or_trend():
    run("""
      for(const daily of ['up','down']) for(const direction of [-1,0,1]) {
        const input={...base,trend:{availability:'current',daily,fourHour:daily}};
        const before=classifySituation(input),r=classifySituation({...input,
          background:{etf:{availability:'current',direction}}});
        assert.equal(r.id,before.id);assert.deepEqual(r.groups.trend,before.groups.trend);
        if(direction && (direction===1)!==(daily==='up')) {
          assert.ok(r.conflicts.some(t=>t.includes('ETF报告日')));
          assert.ok(r.conflicts.some(t=>t.includes('不是同一4H')));
        } else if(direction) assert.ok(r.support.some(t=>t.includes('不能替代4H')));
        assert.equal(r.nextCheck.kind,'structure');
      }
    """)


def test_event_priority_preserves_invalidations_and_does_not_freeze_old_events():
    run("""
      for(const state of ['within_4h','date_only_today','release_unverified','upcoming']) {
        const background={calendar:{availability:'current',state,eventName:'美国 CPI',recent:true}};
        const waiting=classifySituation({...base,background});
        assert.equal(waiting.nextCheck.kind,state==='upcoming' ? 'structure' : 'event');
        const failed=classifySituation({...base,background,
          structure:{availability:'current',long:'invalidated',short:'unbroken'}});
        assert.equal(failed.id,'setup_invalidated');assert.equal(failed.nextCheck.kind,'structure');
      }
      const older=classifySituation({...base,background:{calendar:{availability:'current',
        state:'release_unverified',recent:false,eventName:'美国 CPI'}}});
      assert.equal(older.nextCheck.kind,'structure');
      const missing=classifySituation({...base,availability:'missing',
        background:{calendar:{availability:'current',state:'within_4h',eventName:'美国 CPI'}}});
      assert.equal(missing.nextCheck.kind,'data');
    """)


def test_spot_perpetual_disagreement_selects_a_test_but_not_over_pending_retest():
    run("""
      const flow={availability:'current',price:1,spot:1,swap:-1,oi:1};
      assert.equal(classifySituation({...base,flow}).nextCheck.kind,'participation');
      const breakout=classifySituation({...base,flow,
        structure:{availability:'current',long:'breakout',short:'unbroken'}});
      assert.equal(breakout.nextCheck.kind,'structure');assert.match(breakout.next,/另一根闭合/);
    """)


def test_known_cost_or_liquidation_level_survives_a_missing_change():
    run("""
      for(const level of [-1,0,1]) {
        const cost=classifyCosts({availability:'current',level,change:null});
        assert.notEqual(cost.state,'unknown');assert.equal(cost.change,null);
        assert.equal(cost.crowding,'unknown');
        const liquidation=classifyLiquidations({availability:'current',side:level,
          totalChange:null});
        assert.notEqual(liquidation.state,'unknown');assert.equal(liquidation.change,null);
      }
    """)


def test_participation_cost_and_liquidation_explanations_are_symmetric_and_conditional():
    run("""
      for(const movement of [-1,1]) {
        const expanding={...base,flow:{availability:'current',price:movement,spot:movement,
          swap:movement,oi:1},costs:{availability:'current',level:movement,change:movement}};
        const r=classifySituation(expanding);
        assert.ok(r.alternatives.some(t=>t.includes('费率')&&t.includes('不等于')));
        const unchanged=classifySituation({...expanding,costs:{availability:'current',
          level:movement,change:0}});
        assert.ok(!unchanged.alternatives.some(t=>t.includes('支付方向加深')||t.includes('成本也在上升')));
        const exit=classifySituation({...base,flow:{availability:'current',price:movement,
          spot:movement,swap:movement,oi:-1},liquidation:{availability:'current',
          side:-movement,totalChange:1}});
        assert.ok(exit.alternatives.some(t=>t.includes('清算')&&t.includes('参与')));
        assert.equal(exit.id,'trend_aligned_waiting_structure');
        assert.equal(exit.groups.trend.focus,'up');
      }
    """)


def test_supply_and_transfers_cannot_restore_invalidated_structure():
    run("""
      const background={supplyPlan:{availability:'current',state:'planned_unlock',sameDay:true},
        buyback:{availability:'current',state:'single_gross_buyback'},
        onchain:{availability:'current',state:'out_excess',retrospectiveLabels:true},
        withdrawals:{availability:'current',state:'executed_withdrawals',sameWindow:true,
          sale:'not_observed'},vegas:{availability:'current',state:'channel_contact',channels:['slow']}};
      const r=classifySituation({...base,background,
        structure:{availability:'current',long:'invalidated',short:'unbroken'}});
      assert.equal(r.id,'setup_invalidated');
      for(const word of ['计划解锁','单笔回购','转出','执行提款','VEGAS'])
        assert.ok(r.alternatives.some(t=>t.includes(word)),word);
      assert.match(r.next,/失效价/);
      assert.ok(!['permission','position','leverage'].some(k=>k in r));
    """)


@pytest.mark.parametrize("direction", [-1, 0, 1])
def test_actual_etf_projection_reaches_joint_explanation(direction):
    state = joint_state()
    state["coinglass"] = {
        "asset": "BTC",
        "sources": [
            {
                "metric": "etf",
                "status": "ready",
                "record": {
                    "fact_id": "fixture-etf",
                    "fact": {
                        "asset": "BTC",
                        "source": "coinglass",
                        "metric": "etf_net_flow_daily",
                        "unit": "USD",
                        "metadata": {"scope": "provider_etf_roster"},
                        "event_time": NOW,
                        "available_at": NOW,
                        "values": {"net_flow_usd": str(direction)},
                    },
                },
            }
        ],
    }
    result = reading_output(state)
    assert (
        result["situation"]["groups"]["background"]["etf"]["state"]
        == {-1: "outflow_report", 0: "zero_report", 1: "inflow_report"}[direction]
    )
    assert result["scenarios"] == reading_output({**state, "coinglass": None})["scenarios"]
    if direction == -1:
        assert "ETF报告日" in result["implication"]


def test_existing_source_validators_feed_context_without_parsing_display_prose():
    state = joint_state()
    chain = onchain_view("BTC", NOW)
    chain["publication_attempt_id"] = "research-attempt:fixture-chain"
    state.update(
        onchain=chain, liquidity=liquidity_view("BTC", "SPOT", NOW), macroContext=macro_view(NOW)
    )
    result = reading_output(state)
    background = result["situation"]["groups"]["background"]
    assert background["onchain"]["state"] != "unknown"
    assert background["onchain"]["scope"] == "daily_transfers_retrospective_labels"
    assert background["liquidity"]["persistence"] == "observed_samples"
    assert background["macro"]["state"] == "documents_and_forecasts"
    assert background["macro"]["actualConsensusPair"] == "unavailable"
    assert result["scenarios"] == reading_output(joint_state())["scenarios"]
    chain["publication_attempt_id"] = None
    result = reading_output(state)
    assert result["situation"]["groups"]["background"]["onchain"]["state"] == "unknown"


@pytest.mark.parametrize("bad", [None, "bad", "0", "-1", "NaN"])
def test_malformed_book_does_not_turn_into_direction_or_erase_valid_trade_sample(bad):
    state = joint_state()
    value = liquidity_view("BTC", "SPOT", NOW)
    next(s for s in value["sources"] if s["kind"] == "book")["record"]["fact"]["values"][
        "best_bid"
    ] = bad
    state["liquidity"] = value
    result = reading_output(state)
    background = result["situation"]["groups"]["background"]
    assert background["liquidity"]["state"] == "tape_sample_only"
    assert result["situation"]["groups"]["flow"]["state"] == "observed"


def test_just_past_calendar_time_changes_next_check_but_an_old_missing_release_does_not():
    for stamp, expected in [
        ("2026-11-06T13:31:00+00:00", "event"),
        ("2026-11-06T18:00:00+00:00", "structure"),
    ]:
        state = joint_state()
        state["data"]["generated_at"] = stamp
        for view in state["data"]["prices"]:
            view["snapshot"]["analysis"]["available_at"] = stamp
        state["calendar"] = calendar(datetime.fromisoformat(stamp)).model_dump(mode="json")
        result = reading_output(state)
        assert result["situation"]["nextCheck"]["kind"] == expected
        assert result["scenarios"] == reading_output({**state, "calendar": None})["scenarios"]


def asset_state(asset, stamp=NOW):
    state = joint_state()
    state["asset"] = asset
    state["data"]["generated_at"] = stamp
    state["observations"] = None
    for view in state["data"]["prices"]:
        view["series"]["asset"] = asset
        view["snapshot"]["analysis"]["series"]["asset"] = asset
    return state


def test_protocol_waiting_execution_and_sale_stay_separate_in_joint_reading():
    stamp = "2026-10-20T08:30:00Z"
    state = asset_state("ETH", stamp)
    state.update(ethStaking=synthetic_view(stamp), ethWithdrawals=flow_view(stamp, "ETH"))
    result = reading_output(state)
    background = result["situation"]["groups"]["background"]
    assert background["staking"]["state"] == "waiting_not_sold"
    assert background["withdrawals"] == {"state": "executed_withdrawals", "sameWindow": True}
    assert any("去向与卖出尚未观察" in text for text in result["situation"]["alternatives"])
    assert result["scenarios"] == reading_output(asset_state("ETH", stamp))["scenarios"]
    state["asset"] = "BTC"
    for view in state["data"]["prices"]:
        view["series"]["asset"] = "BTC"
    result = reading_output(state)
    assert result["situation"]["groups"]["background"]["staking"]["state"] == "unknown"


def test_hype_plan_day_and_individual_buyback_do_not_become_sell_or_net_buy_flow():
    stamp = "2026-11-06T00:00:00Z"
    state = asset_state("HYPE", stamp)
    state["evidence"] = {
        "asset": "HYPE",
        "status": "ready",
        "supply_schedule": BUILTIN_HYPE_SCHEDULE.model_dump(mode="json"),
        "records": [
            {
                "fact_id": "fixture-buyback",
                "fact": {
                    "asset": "HYPE",
                    "source": "hyperliquid",
                    "metric": "assistance_buyback_gross",
                    "event_time": stamp,
                    "available_at": stamp,
                    "values": {"gross_quantity": "10"},
                },
            }
        ],
    }
    result = reading_output(state)
    background = result["situation"]["groups"]["background"]
    assert background["supplyPlan"] == {"state": "planned_not_sellable", "sameDay": True}
    assert background["buyback"]["state"] == "single_gross_not_daily_net"
    assert any("计划解锁" in text for text in result["situation"]["alternatives"])
    assert result["scenarios"] == reading_output(asset_state("HYPE", stamp))["scenarios"]


async def test_malformed_synthesis_or_background_is_rejected_by_capture_contract(publisher):
    request = await capture_request(publisher)
    output = deepcopy(request.output)
    output["situation"]["nextCheck"]["kind"] = "execute_order"
    bad = request.model_copy(update={"output": output})
    with pytest.raises(ReadingError, match="situation_background_invalid"):
        await ReadingService(publisher).capture(bad, tenant_id="test", actor_id="test")
