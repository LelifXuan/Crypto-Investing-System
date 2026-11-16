"""Exercise discrete inputs through the current canonical reader and validators."""

import json
import subprocess
from pathlib import Path

import pytest
from test_research_flow import joint_state
from test_research_reasoning import state

ROOT = Path(__file__).parents[1] / "app/static/pages/research"


def run(value, assertions: str) -> None:
    script = (
        "import assert from 'node:assert/strict';"
        f"import {{researchReading,compareDecimal}} from '{(ROOT / 'reasoning.js').as_uri()}';"
        f"import {{buildSituationInput}} from '{(ROOT / 'situation_inputs.js').as_uri()}';"
        f"import {{classifySituation}} from '{(ROOT / 'situations.js').as_uri()}';"
        "let text='';for await(const c of process.stdin)text+=c;const s=JSON.parse(text);"
        "const before=JSON.stringify(s),reading=researchReading(s);"
        "const input=buildSituationInput(s,reading,compareDecimal),r=classifySituation(input);"
        "assert.equal(JSON.stringify(s),before);" + assertions
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        input=json.dumps(value),
        text=True,
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr


def test_current_facts_produce_joint_structure_and_participation() -> None:
    run(
        joint_state(),
        "assert.equal(r.id,'structure_retest');"
        "assert.equal(r.groups.flow.participation,'short_covering_candidate');"
        "assert.ok(r.alternatives.some(t=>t.includes('回补')));"
        "assert.equal(input.identity.timeframe,'4h');"
        "assert.ok(input.flow.references.includes('research:fixture-flow'));",
    )


@pytest.mark.parametrize("kind", ["asset", "scope", "clock", "unit", "window", "stale"])
def test_invalid_or_stale_flow_cannot_enter_current_situation(kind) -> None:
    value = joint_state()
    flow = value["observations"]["flow"]
    fact = flow["record"]["fact"]
    if kind == "asset":
        fact["asset"] = "ETH"
    elif kind == "scope":
        fact["metadata"]["scope"] = "provider_aggregate"
    elif kind == "clock":
        fact["available_at"] = "2026-10-21T00:00:00Z"
    elif kind == "unit":
        fact["metadata"]["oi_unit"] = "USD"
    elif kind == "window":
        flow["from_close_ms"] -= 14_400_000
    else:
        flow["status"] = "stale"
    run(
        value,
        "assert.equal(r.groups.flow.state,'unknown');assert.equal(r.id,'structure_retest');",
    )


def test_price_unavailability_suppresses_market_inference_but_preserves_identity() -> None:
    value = joint_state()
    value["data"]["prices"][1]["status"] = "stale_revalidating"
    run(
        value,
        "assert.equal(r.id,'availability_stale');assert.equal(r.groups.flow.state,'unknown');"
        "assert.equal(input.identity.asset,'BTC');assert.equal(input.identity.product,'SPOT');",
    )


@pytest.mark.parametrize("bad", [None, "NaN", "-1", 1.3])
def test_bad_volume_is_unknown_without_breaking_other_groups(bad) -> None:
    value = joint_state()
    value["data"]["prices"][1]["snapshot"]["analysis"]["quote_volume_ratio_20"] = bad
    run(
        value,
        "assert.equal(r.groups.activity.state,'unknown');assert.equal(r.id,'structure_retest');",
    )


def test_exact_volume_baseline_and_single_volatility_level() -> None:
    value = joint_state()
    analysis = value["data"]["prices"][1]["snapshot"]["analysis"]
    analysis.update(quote_volume_ratio_20="0.999999999999999999999999", natr_14="0.01")
    run(
        value,
        "assert.equal(r.groups.activity.state,'below_prior_mean');"
        "assert.ok(r.conflicts.some(t=>t.includes('此前20根')));"
        "assert.equal(r.groups.volatility.state,'level_only');",
    )


def test_missing_observations_are_not_a_claim_of_no_breakout() -> None:
    run(
        state(),
        "assert.equal(input.structure.long,'unknown');"
        "assert.equal(r.groups.flow.state,'unknown');"
        "assert.equal(r.id,'trend_aligned_waiting_structure');",
    )


@pytest.mark.parametrize("ema", ["bullish_alignment", "bearish_alignment"])
@pytest.mark.parametrize("complete", [True, False])
def test_complete_opposing_arrays_are_known_disagreement_not_missing_data(ema, complete):
    value = joint_state()
    systems = value["data"]["prices"][1]["trend_systems"]
    systems.update(
        ema_direction=ema,
        vegas_direction="bearish_alignment" if ema == "bullish_alignment" else "bullish_alignment",
        combined_direction="conflict",
        confirmed=False,
        vegas_maturity="ready" if complete else "immature",
    )
    expected = "mixed" if complete else "unknown"
    run(value, f"assert.equal(input.trend.fourHour,'{expected}');")


def test_daily_chart_does_not_relabel_closed_4h_participation() -> None:
    value = joint_state()
    value["timeframe"] = "1d"
    run(
        value,
        "assert.equal(input.identity.timeframe,'4h');"
        "assert.equal(r.groups.flow.participation,'short_covering_candidate');",
    )
