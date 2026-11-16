"""Decision-relevant reading of frozen inputs, without market seeds or network."""

import json
import subprocess
from copy import deepcopy
from pathlib import Path

import pytest

MODULE = (Path(__file__).parents[1] / "app/static/pages/research/reasoning.js").as_uri()
NOW = "2026-10-20T08:00:00Z"
STAMP = 1792483200000
BULL, BEAR = "bullish_alignment", "bearish_alignment"


def view(tf, direction=BULL):
    series = {"asset": "BTC", "product": "SPOT", "timeframe": tf}
    return {
        "series": series,
        "status": "ready",
        "trend_systems": {
            "formula_version": "ema-vegas-confirmation-v2",
            "confirmed": direction in (BULL, BEAR),
            "combined_direction": direction,
            "ema_direction": direction,
            "vegas_direction": direction,
            "ema_maturity": "ready",
            "vegas_maturity": "ready",
        },
        "snapshot": {
            "snapshot_id": f"snapshot:{tf}",
            "analysis": {
                "series": deepcopy(series),
                "formula_version": "crypto-price-v2",
                "input_hash": "a" * 64,
                "event_time_ms": STAMP,
                "available_at": NOW,
                "quality": "closed_candles",
                "gaps": [],
                "ema": {},
                "key_levels": [
                    {
                        "role": role,
                        "price": price,
                        "state": "unbreached_anchor",
                        "anchor_open_ms": STAMP - 14400000 * 4,
                        "confirmed_at_ms": STAMP - 14400000,
                    }
                    for role, price in (("support", "90"), ("resistance", "110"))
                ],
            },
        },
    }


def state(day=BULL, four=BULL):
    return {
        "asset": "BTC",
        "product": "SPOT",
        "timeframe": "4h",
        "data": {"generated_at": NOW, "prices": [view("1d", day), view("4h", four)]},
    }


def run(s, assertions):
    script = (
        "import assert from 'node:assert/strict';"
        f"import {{researchReading,compareDecimal}} from {json.dumps(MODULE)};"
        "let input='';for await(const chunk of process.stdin) input+=chunk;"
        "const s=JSON.parse(input), before=JSON.stringify(s), r=researchReading(s);"
        "assert.equal(JSON.stringify(s),before,'projection must not mutate inputs');" + assertions
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        input=json.dumps(s),
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("day", [BULL, BEAR])
@pytest.mark.parametrize("four", [BULL, BEAR, "mixed"])
def test_joint_background_timing_and_vegas_exclusions(day, four):
    regime = (
        "aligned" if day == four else "timing_unconfirmed" if four == "mixed" else "countertrend"
    )
    tone = ("bullish" if day == BULL else "bearish") if day == four else "neutral"
    run(
        state(day, four),
        f"assert.equal(r.regime,{json.dumps(regime)});"
        f"assert.equal(r.tone,{json.dumps(tone)});"
        "assert.ok(r.next.length>10);"
        "assert.ok(r.scenarios.every(s=>s.status!=='ready' && s.status!=='allowed'));"
        + (
            "assert.equal(r.scenarios.find(s=>s.side==='short').status,'vegas_filtered');"
            if four == BULL
            else "assert.equal(r.scenarios.find(s=>s.side==='long').status,'vegas_filtered');"
            if four == BEAR
            else "assert.ok(r.scenarios.every(s=>s.status==='waiting_structure'));"
        ),
    )


def test_break_does_not_claim_retest_or_reverse_existing_filter():
    s = state()
    s["data"]["prices"][1]["snapshot"]["analysis"]["key_levels"][0]["state"] = "closed_breach"
    run(
        s,
        "assert.equal(r.regime,'structure_challenge');assert.equal(r.tone,'neutral');"
        "assert.equal(r.scenarios[1].status,'vegas_filtered');"
        "assert.match(r.scenarios[0].invalidationText,/本版已被越过/);",
    )
    s["data"]["prices"][1]["snapshot"]["analysis"]["key_levels"][0]["state"] = "unbreached_anchor"
    s["data"]["prices"][1]["snapshot"]["analysis"]["key_levels"][1]["state"] = "closed_breach"
    run(
        s,
        "assert.equal(r.scenarios[0].status,'waiting_retest');assert.match(r.next,/尚未自动确认/);",
    )


@pytest.mark.parametrize("kind", ["missing", "stale", "warming", "legacy", "gaps", "future"])
def test_missing_stale_immature_and_quality_are_not_market_votes(kind):
    s = state()
    daily = s["data"]["prices"][0]
    if kind == "missing":
        daily["snapshot"] = None
    elif kind == "stale":
        daily["status"] = "stale_revalidating"
    elif kind == "warming":
        daily["trend_systems"]["ema_maturity"] = "warming"
    elif kind == "legacy":
        daily["snapshot"]["analysis"]["formula_version"] = "crypto-price-v1"
    elif kind == "gaps":
        daily["snapshot"]["analysis"]["gaps"] = [{"start": 1, "end": 2}]
    elif kind == "future":
        daily["snapshot"]["analysis"]["available_at"] = "2026-10-21T00:00:00Z"
    regime = {
        "missing": "missing",
        "stale": "last_known",
        "warming": "observed_aligned",
    }.get(kind, "data_quality")
    run(
        s,
        f"assert.equal(r.regime,{json.dumps(regime)});assert.equal(r.tone,'neutral');"
        "assert.ok(!r.scenarios.some(s=>s.status==='ready'));",
    )


def test_last_known_headline_replaces_the_directional_conclusion():
    """2026-11-11（用户可用性优化 批次4）：旧证据时标题必须降级。

    缺陷背景：用户使用审查观察到页首大标题仍是完整方向结论
    （如「周线空头主线，日线反弹；主空辅多…」），而「以下只解释上次版本」
    的免责说明在中段小字里——用户扫一眼标题就会带走旧结论。

    该行为在当前实现中已正确（regime=last_known 时 title 被替换为
    「当前保留上次研究证据」），但此前没有测试锁住，属于容易回归的契约。
    """
    s = state()
    s["data"]["prices"][0]["status"] = "stale_revalidating"
    run(
        s,
        "assert.equal(r.regime,'last_known');"
        "assert.equal(r.availability,'last_known');"
        "assert.equal(r.title,'当前保留上次研究证据');"
        # 标题里不得残留方向结论词，避免旧判断被当作当前结论带走
        "assert.ok(!/偏多|偏空|主空|主多/.test(r.title), r.title);"
        "assert.ok("
        "r.implication.includes('上次版本') || r.implication.includes('旧'),"
        " r.implication);",
    )


def test_identity_future_anchor_and_exact_decimal_boundaries():
    s = state()
    s["data"]["prices"][0]["snapshot"]["analysis"]["series"]["product"] = "SWAP"
    run(s, "assert.equal(r.regime,'missing');")
    s = state()
    s["data"]["prices"][1]["snapshot"]["analysis"]["key_levels"][1]["confirmed_at_ms"] = STAMP + 1
    run(
        s,
        "assert.equal(r.scenarios[0].trigger,undefined);"
        "assert.equal(compareDecimal('9007199254740993.00001','9007199254740993'),1);"
        "assert.equal(compareDecimal('1e-24','0.000000000000000000000001'),0);"
        "assert.equal(compareDecimal('-0','0'),0);"
        "for (const x of [null,true,1,'NaN','Infinity','1e999','1e999999',''])"
        " assert.equal(compareDecimal(x,'0'),null);",
    )


def add_cg(s, metric="funding", value="0.01", status="ready"):
    name, unit, scope = {
        "funding": ("okx_funding_rate_4h", "percentage_points", "OKX_USDT_SWAP"),
        "oi": ("aggregate_oi_usd_4h", "USD", "provider_aggregate"),
        "etf": ("etf_net_flow_daily", "USD", "provider_etf_roster"),
        "liquidation": ("selected_venues_liquidation_usd_4h", "USD", "Binance,OKX,Bybit"),
    }[metric]
    fact = {
        "source": "coinglass",
        "asset": "BTC",
        "metric": name,
        "unit": unit,
        "metadata": {"scope": scope},
        "event_time": NOW,
        "available_at": NOW,
        "values": {"net_flow_usd" if metric == "etf" else "close": value},
    }
    s.setdefault("coinglass", {"asset": "BTC", "sources": []})["sources"].append(
        {"metric": metric, "status": status, "record": {"fact_id": metric, "fact": fact}}
    )
    return fact


def test_derivatives_interpretation_has_scope_and_no_score_or_crowding_invention():
    s = state()
    add_cg(s)
    add_cg(s, "oi", "1000000000")
    add_cg(s, "etf", "-123.45")
    run(
        s,
        "assert.equal(r.regime,'aligned');assert.equal(r.tone,'bullish');"
        "assert.match(r.fundingTakeaway,/净流出/);"
        "assert.match(r.auxiliary.find(s=>s.id==='oi').text,/缺少同口径前值/);"
        "assert.match(r.auxiliary.find(s=>s.id==='funding').text,/单点不能判定拥挤/);"
        "assert.ok(r.inputIds.includes('etf'));"
        "assert.ok(!('score' in r) && !('permission' in r) && !('probability' in r));",
    )


@pytest.mark.parametrize("mutation", ["asset", "source", "scope", "unit", "future", "null"])
def test_wrong_scope_unknown_units_and_future_auxiliary_do_not_enter_reading(mutation):
    s = state()
    f = add_cg(s)
    if mutation == "asset":
        f["asset"] = "ETH"
    elif mutation == "source":
        f["source"] = "other"
    elif mutation == "scope":
        f["metadata"]["scope"] = "other"
    elif mutation == "unit":
        f["unit"] = "USD"
    elif mutation == "future":
        f["available_at"] = "2026-10-21T00:00:00Z"
    else:
        f["values"]["close"] = None
    run(s, "assert.equal(r.auxiliary.length,0);assert.equal(r.regime,'aligned');")


def test_auxiliary_failure_preserves_historical_label_without_direction_change():
    s = state()
    add_cg(s, status="stale")
    run(
        s,
        "assert.equal(r.auxiliary[0].current,false);"
        "assert.match(r.auxiliary[0].text,/上次证据/);"
        "assert.match(r.fundingTakeaway,/待核验/);assert.equal(r.tone,'bullish');",
    )


def test_zero_observation_is_not_an_old_source_or_market_direction():
    s = state()
    add_cg(s, "etf", "0")
    run(
        s,
        "assert.equal(r.auxiliary[0].current,true);"
        "assert.match(r.fundingTakeaway,/单次零值/);"
        "assert.ok(!r.fundingTakeaway.includes('上次证据'));assert.equal(r.tone,'bullish');",
    )


def test_warming_alignment_can_explain_opposition_without_claiming_convergence():
    s = state(BULL, BEAR)
    s["data"]["prices"][0]["trend_systems"]["vegas_maturity"] = "warming"
    run(
        s,
        "assert.equal(r.regime,'observed_countertrend');"
        "assert.match(r.implication,/未充分收敛/);assert.equal(r.tone,'neutral');"
        "assert.equal(r.scenarios[0].status,'vegas_filtered');",
    )


def test_contact_and_fibonacci_require_exact_four_hour_snapshot_identity():
    s = state()
    four = s["data"]["prices"][1]
    s["chart"] = {
        "snapshot_id": four["snapshot"]["snapshot_id"],
        "input_hash": "a" * 64,
        "series": deepcopy(four["series"]),
        "technical": {
            "vegas_observation": {
                "timeframe": "4h",
                "event_time_ms": STAMP,
                "status": "available",
                "contacts": [{"channel": "fast"}],
            },
            "fibonacci": {"status": "invalidated"},
        },
    }
    run(
        s,
        "assert.match(r.reasons.find(r=>r.id==='contact').text,/不能解除/);"
        "assert.match(r.reasons.find(r=>r.id==='fibonacci').text,/失效/);"
        "assert.equal(r.scenarios[1].status,'vegas_filtered');",
    )
    s["chart"]["series"]["timeframe"] = "1d"
    run(s, "assert.ok(!r.reasons.some(r=>['contact','fibonacci'].includes(r.id)));")


def test_fixed_schedule_is_calendar_evidence_and_does_not_create_short_signal():
    s = state()
    s["asset"] = "HYPE"
    for v in s["data"]["prices"]:
        v["series"]["asset"] = v["snapshot"]["analysis"]["series"]["asset"] = "HYPE"
    s["evidence"] = {
        "asset": "HYPE",
        "status": "ready",
        "supply_schedule": {
            "observed_at": "2026-10-19T00:00:00Z",
            "nodes": [{"scheduled_date": "2026-11-06", "quantity": "9920000"}],
        },
    }
    run(
        s,
        "assert.match(r.fundingTakeaway,/2026-11-06/);"
        "assert.match(r.fundingTakeaway,/尚无领取或可售/);"
        "assert.equal(r.tone,'bullish');assert.equal(r.scenarios[1].status,'vegas_filtered');",
    )
