"""Cross-family reading uses the same window without bypassing filters or clocks."""

import json
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

import pytest
from test_research_reasoning import BEAR, NOW, STAMP, run, state


def observed_state(*, price_before="108", price_after="111", oi_before="100", oi_after="120"):
    s = state()
    four = s["data"]["prices"][1]
    a = four["snapshot"]["analysis"]
    a["close"] = price_after
    anchor = a["key_levels"][1]
    anchor.update(
        state="closed_breach",
        anchor_open_ms=STAMP - 5 * 14400000,
        confirmed_at_ms=STAMP - 3 * 14400000,
        formula="unique_fractal_2_2",
    )

    def iso(ms):
        return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat()

    def record(value, stamp):
        return {
            "fact_id": f"fact:{stamp}",
            "recorded_at": NOW,
            "fact": {
                "asset": "BTC",
                "source": "coinglass",
                "metric": "aggregate_oi_usd_4h",
                "unit": "USD",
                "formula_version": "coinglass-v4-reported-v1",
                "event_time": iso(stamp),
                "available_at": NOW,
                "values": {"close": value},
                "metadata": {"scope": "provider_aggregate", "interval": "4h"},
            },
        }

    s["observations"] = {
        "schema_version": "research-snapshot-observations-v1",
        "snapshot_id": four["snapshot"]["snapshot_id"],
        "input_hash": a["input_hash"],
        "series": deepcopy(four["series"]),
        "as_of": NOW,
        "price": {
            "status": "paired",
            "from_close_ms": STAMP - 14400000,
            "to_close_ms": STAMP,
            "before_close": price_before,
            "after_close": price_after,
            "delta": "3",
            "percent_change": "2.777778",
        },
        "retests": [
            {
                "side": "long",
                "status": "retest_latest",
                "anchor": deepcopy(anchor),
                "formula_version": "confirmed-anchor-close-retest-v1",
                "breakout_close_ms": STAMP - 14400000,
                "retest_close_ms": STAMP,
                "bars_since_retest": 0,
            }
        ],
        "metrics": [
            {
                "slot": "oi",
                "status": "paired",
                "availability": "ready",
                "before": record(oi_before, STAMP - 14400000),
                "after": record(oi_after, STAMP),
                "delta": "20",
                "percent_change": "20",
                "change_unit": "USD",
                "publication_attempt_id": "research-attempt:window",
                "observed_at": NOW,
            }
        ],
        "fact_ids": [],
    }
    return s


def test_latest_retest_and_joint_price_oi_are_observations_not_permissions():
    context = (Path(__file__).parents[1] / "app/static/pages/research/context.js").as_uri()
    run(
        observed_state(),
        "assert.equal(r.version,'research-reading-v17');"
        "assert.equal(r.scenarios[0].status,'structure_observed');"
        "assert.match(r.fundingTakeaway,/同一 4H/);assert.match(r.fundingTakeaway,/名义金额扩张/);"
        "assert.match(r.fundingTakeaway,/不能单凭/);"
        "assert.ok(r.inputIds.includes('fact:1792483200000'));"
        "assert.ok(!('permission' in r) && !('probability' in r));"
        f"const {{coverageRows}}=await import({json.dumps(context)});"
        "const oi=coverageRows(s).find(x=>x.id==='oi');"
        "assert.equal(oi.state,'published');assert.equal(oi.displayable,true);"
        "assert.match(oi.note,/独立同窗核验/);",
    )


def test_retest_cannot_override_opposite_vegas():
    s = observed_state()
    s["data"]["prices"][1]["trend_systems"]["vegas_direction"] = BEAR
    s["data"]["prices"][1]["trend_systems"]["combined_direction"] = "conflict"
    run(s, "assert.equal(r.scenarios[0].status,'vegas_filtered');")


@pytest.mark.parametrize(
    "mutation", ["product", "timeframe", "hash", "future_cutoff", "future_fact", "missing_capture"]
)
def test_scope_and_first_known_are_required_for_joint_comparison(mutation):
    s = observed_state()
    b = s["observations"]
    if mutation == "product":
        b["series"]["product"] = "SWAP"
    elif mutation == "timeframe":
        b["series"]["timeframe"] = "1d"
    elif mutation == "hash":
        b["input_hash"] = "different"
    elif mutation == "future_cutoff":
        b["as_of"] = "2026-10-21T00:00:00Z"
    elif mutation == "future_fact":
        b["metrics"][0]["after"]["fact"]["available_at"] = "2026-10-21T00:00:00Z"
    else:
        b["metrics"][0]["publication_attempt_id"] = None
    run(
        s,
        "assert.ok(!r.fundingTakeaway.includes('同一 4H'));"
        "assert.ok(!r.inputIds.includes('fact:1792483200000'));",
    )


def test_prior_retest_does_not_become_a_new_signal_and_failed_read_retains_old_label():
    s = observed_state()
    r = s["observations"]["retests"][0]
    r.update(
        status="retest_held",
        retest_close_ms=STAMP - 14400000,
        breakout_close_ms=STAMP - 2 * 14400000,
        bars_since_retest=1,
    )
    run(
        s,
        "assert.equal(r.scenarios[0].status,'prior_retest');assert.match(r.scenarios[0].next,/非|当前未再次/);",
    )
    s["observationsError"] = True
    run(
        s,
        "assert.equal(r.scenarios[0].status,'last_known_structure');"
        "assert.ok(!r.fundingTakeaway.includes('同一 4H'));",
    )


def test_price_down_oi_up_and_zero_baseline_do_not_claim_new_shorts_or_probability():
    s = observed_state(price_before="120", price_after="111", oi_before="0", oi_after="20")
    s["observations"]["metrics"][0]["percent_change"] = None
    run(
        s,
        "assert.match(r.fundingTakeaway,/下行中持仓名义金额仍在扩张/);"
        "assert.match(r.fundingTakeaway,/前值为零/);"
        "assert.ok(!r.fundingTakeaway.includes('新增空头成立'));",
    )


def test_nonzero_decimal_change_is_not_displayed_as_exact_zero_percent():
    s = observed_state(oi_before="9007199254740993.000001", oi_after="9007199254740993.000002")
    pair = s["observations"]["metrics"][0]
    pair.update(delta="0.000001", percent_change="0.000000")
    run(
        s,
        "assert.match(r.fundingTakeaway,/增幅不足 0.000001%/);"
        "assert.match(r.reasons.find(r=>r.id==='window_oi').text,/0.000001 USD/);",
    )
