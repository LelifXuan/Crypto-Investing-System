"""Real derived projections through the JS reader, not hand-mirrored formulas."""

import json
from copy import deepcopy

import pytest
from test_research_arrangement_v3 import source
from test_research_price import NOW, candle
from test_research_reasoning import run

from app.schemas.research import ResearchSeries
from app.schemas.research_price import ResearchPriceAnalysis
from app.services.research_price import analyze_history
from app.services.research_technical import trend_systems


def reading_state(count=1000, reverse=False, pullback=False, version=None):
    views = []
    for tf in ("1d", "4h"):
        series = ResearchSeries(asset="BTC", timeframe=tf)
        h = source(count, reverse)
        if pullback and tf == "4h":
            # Cross the fast line while keeping EMA6/24/52 strictly ordered.
            price = h.candles[-1].close + (1 if reverse else -1)
            h = h.model_copy(update={"candles": (*h.candles[:-1], candle(count - 1, price=price))})
        end = int(NOW.timestamp() * 1000) // series.duration_ms * series.duration_ms
        h = h.model_copy(
            update={
                "series": series,
                "candles": tuple(
                    b.model_copy(update={"ts_open": end - (count - i) * series.duration_ms})
                    for i, b in enumerate(h.candles)
                ),
            }
        )
        formula = "crypto-price-v2" if version == "ema-vegas-confirmation-v2" else "crypto-price-v3"
        analysis = ResearchPriceAnalysis.model_validate(
            analyze_history(h, now=NOW, formula_version=formula)
        )
        views.append(
            {
                "series": series.model_dump(mode="json"),
                "status": "ready",
                "snapshot": {
                    "snapshot_id": "snapshot:" + tf,
                    "analysis": analysis.model_dump(mode="json"),
                },
                "trend_systems": trend_systems(analysis, version=version).model_dump(mode="json"),
            }
        )
    return {
        "asset": "BTC",
        "product": "SPOT",
        "timeframe": "4h",
        "data": {"generated_at": NOW.isoformat(), "prices": views},
    }


@pytest.mark.parametrize("count", [676, 1000, 3000])
def test_seed_sensitive_full_periods_reach_arrangement_without_entry_permission(count):
    run(
        reading_state(count),
        "assert.equal(r.version,'research-reading-v17');"
        "assert.equal(r.regime,'aligned');assert.doesNotMatch(r.title,/预热|未成熟/);"
        "assert.match(r.reasons.find(x=>x.id==='seed_sensitivity').text,/不作为额外排列门槛/);"
        "assert.equal(r.scenarios.find(s=>s.side==='short').status,'vegas_filtered');"
        "assert.ok(!('permission' in r));assert.ok(!('leverage' in r));",
    )


@pytest.mark.parametrize("reverse", [False, True])
def test_price_countermove_is_explicit_and_does_not_discard_ordered_families(reverse):
    blocked_side = "long" if reverse else "short"
    run(
        reading_state(1000, reverse, pullback=True),
        "assert.equal(r.regime,'aligned_pullback');"
        "assert.match(r.title,/EMA6/);assert.doesNotMatch(r.title,/纠缠|未成熟|预热/);"
        "assert.match(r.reasons.find(x=>x.id==='price_position').text,/不改写均线排列/);"
        + f"assert.equal(r.scenarios.find(s=>s.side==='{blocked_side}').status,'vegas_filtered');",
    )


def test_real_short_history_remains_a_period_gap_not_a_seed_wait():
    run(
        reading_state(675),
        "assert.equal(r.regime,'immature');"
        "assert.match(r.title,/周期不足/);assert.doesNotMatch(r.title,/预热/);"
        "assert.match(r.reasons.find(x=>x.id==='period_coverage').text,/675.*676/);",
    )


@pytest.mark.parametrize("failure", ["stale", "position_mismatch", "gap"])
def test_availability_or_inconsistent_projection_cannot_become_current_alignment(failure):
    state = reading_state(1000, pullback=True)
    four = state["data"]["prices"][1]
    if failure == "stale":
        four["status"] = "stale_revalidating"
        expected = "last_known"
    elif failure == "position_mismatch":
        four["trend_systems"]["price_vs_ema6"] = "above"
        expected = "data_quality"
    else:
        four["snapshot"]["analysis"]["gaps"] = [{"from": 1, "to": 2}]
        four["trend_systems"]["history_contiguous"] = False
        four["trend_systems"]["confirmed"] = False
        expected = "data_quality"
    run(
        state,
        f"assert.equal(r.regime,{json.dumps(expected)});"
        "assert.ok(r.scenarios.every(s=>s.status==='evidence_blocked'));",
    )


def test_explicit_old_projection_keeps_seed_gate_in_new_reader():
    state = reading_state(1000, version="ema-vegas-confirmation-v2")
    before = deepcopy(state)
    run(state, "assert.equal(r.regime,'observed_aligned');assert.match(r.title,/预热/);")
    assert state == before
