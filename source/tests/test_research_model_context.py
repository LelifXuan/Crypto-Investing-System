"""Finite model states, source clocks and old-rule isolation at the JS boundary."""

import json
import subprocess
from copy import deepcopy
from pathlib import Path

import pytest
from test_research_classic_models import synthetic_frame

from app.schemas.research_classic_models import ResearchClassicModelComparison
from app.services.research_classic_model_changes import compare_classic_models

MODULE = (Path(__file__).parents[1] / "app/static/pages/research/model_context.js").as_uri()


def projection(*, close="111", upper="110", previous_close="105"):
    before = synthetic_frame(close=previous_close)
    after = synthetic_frame(count=41, close=close, upper=upper)
    cutoff = after.classic.source_published_at.isoformat()
    prior_cutoff = before.classic.source_published_at.isoformat()
    model = ResearchClassicModelComparison(
        as_of=cutoff,
        previous_as_of=prior_cutoff,
        current=after,
        previous=before,
        change=compare_classic_models(before, after),
    ).model_dump(mode="json")

    def view(frame):
        raw = frame.classic.model_dump(mode="json")
        return dict(
            status="ready",
            series=raw["series"],
            snapshot=dict(
                snapshot_id=raw["snapshot_id"],
                published_at=raw["source_published_at"],
                analysis=dict(
                    series=raw["series"],
                    input_hash=raw["input_hash"],
                    event_time_ms=raw["event_time_ms"],
                    available_at=raw["source_available_at"],
                ),
            ),
        )

    return dict(
        asset="BTC",
        product="SPOT",
        data=dict(generated_at=cutoff, prices=[view(after)]),
        observations=dict(
            as_of=cutoff,
            historical_research=dict(status="ready", as_of=prior_cutoff, prices=[view(before)]),
        ),
        classicModels=dict(fourHour=model, daily=None),
        classicModelsErrors=dict(fourHour=False, daily=False),
    )


def classify(state):
    command = (
        f"import {{classifyClassicModelContext as f}} from {json.dumps(MODULE)};"
        'import{readFileSync}from"node:fs";'
        'process.stdout.write(JSON.stringify(f(JSON.parse(readFileSync(0,"utf8")))));'
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", command],
        input=json.dumps(state),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(result.stdout)


@pytest.mark.parametrize(
    "close,event",
    [
        ("111", "crossed_above"),
        ("99", "crossed_below"),
        ("110", "touched_upper"),
        ("100", "touched_lower"),
        ("105", "inside_held"),
    ],
)
def test_adjacent_comparison_keeps_actual_fixed_line_price_event(close, event):
    state = projection(close=close)
    original = deepcopy(state)
    result = classify(state)
    assert state == original
    assert result["fourHour"]["status"] == "observed"
    assert result["fourHour"]["priceEvent"] == event
    assert result["daily"]["summary"] == "—"
    assert bool(result["notice"]) == event.startswith("crossed_")


def test_refit_keeps_true_cross_but_not_moving_boundary_cross():
    result = classify(projection(close="111", upper="112"))
    assert result["fourHour"]["kind"] == "same_model_refit"
    assert result["fourHour"]["priceEvent"] == "crossed_above"
    assert "上一模型固定边界" in result["notice"]
    # Current fitted boundary crosses an unchanged price, previous line does not.
    result = classify(projection(close="105", upper="104"))
    assert result["fourHour"]["priceEvent"] == "inside_held"
    assert "向上越过" not in result["summary"]
    assert "边界估计变化" in result["notice"]


@pytest.mark.parametrize(
    "fault",
    [
        "read_error",
        "price_error",
        "stale",
        "input_hash",
        "publication",
        "asset",
        "product",
        "period",
        "cutoff",
        "prior_cutoff",
        "prior_id",
        "old_not_known",
        "nonadjacent",
        "not_frozen",
        "changed_id",
        "observations_error",
    ],
)
def test_unbound_or_unavailable_comparison_never_adds_market_signal(fault):
    state = projection()
    read = state["classicModels"]["fourHour"]
    frame = read["current"]["classic"]
    if fault == "read_error":
        state["classicModelsErrors"]["fourHour"] = True
    elif fault == "price_error":
        state["priceReadError"] = True
    elif fault == "stale":
        state["data"]["prices"][0]["status"] = "stale_revalidating"
    elif fault == "input_hash":
        frame["input_hash"] = "e" * 64
    elif fault == "publication":
        frame["source_published_at"] = "2020-01-01T00:00:00Z"
    elif fault in {"asset", "product", "period"}:
        frame["series"]["timeframe" if fault == "period" else fault] = "WRONG"
    elif fault == "cutoff":
        read["as_of"] = "2020-01-01T00:00:00Z"
    elif fault == "prior_cutoff":
        read["previous_as_of"] = read["as_of"]
    elif fault == "prior_id":
        read["previous"]["classic"]["snapshot_id"] = frame["snapshot_id"]
    elif fault == "old_not_known":
        old = read["previous"]["classic"]
        old["source_published_at"] = read["as_of"]
    elif fault == "nonadjacent":
        # Match the binding but break the adjacent candle rule.
        frame["event_time_ms"] -= 14_400_000
        state["data"]["prices"][0]["snapshot"]["analysis"]["event_time_ms"] = frame["event_time_ms"]
    elif fault == "not_frozen":
        read["change"]["price_basis"] = None
    elif fault == "changed_id":
        read["current"]["basis"]["model_id"] = "e" * 64
    else:
        state["observationsError"] = True
    result = classify(state)
    assert result["fourHour"]["status"] == "unknown"
    assert result["notice"] == result["summary"] == ""


def test_same_close_never_manufactures_progression():
    state = projection()
    read = state["classicModels"]["fourHour"]
    read["previous"] = deepcopy(read["current"])
    read["previous_as_of"] = read["as_of"]
    read["change"] = dict(kind="same_close", price_event="none", summary="同一收盘时刻。")
    state["observations"]["historical_research"].update(
        as_of=read["as_of"], prices=deepcopy(state["data"]["prices"])
    )
    result = classify(state)
    assert result["fourHour"]["kind"] == "same_close"
    assert result["notice"] == result["summary"] == ""
