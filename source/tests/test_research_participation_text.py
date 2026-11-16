"""Exact JS/Python interpretation across native scopes, gaps, clocks and price lifecycle."""

from copy import deepcopy
from datetime import timedelta
from decimal import Decimal

import pytest
from test_research_divergence import history_case, reanalyze
from test_research_divergence_evolution_capture import js
from test_research_momentum import projection
from test_research_participation import inputs
from test_research_participation_comparison import short_case

from app.schemas.research_participation_comparison import (
    ParticipationComparisonContext,
    ParticipationInputReference,
)
from app.services.research_participation import digest
from app.services.research_participation_capture import participation_reading
from app.services.research_participation_comparison import comparison_frame


def text_state(case, *, day_case=None):
    snap, history, data, at = case
    frame = comparison_frame(snap, history, data["spot"], data["swap"], data["oi"], as_of=at)
    daily = None
    roots = [snap]
    if day_case:
        day, dh = day_case
        daily = comparison_frame(day, dh, data["spot"], data["swap"], data["oi"], as_of=at)
        roots.append(day)
    context = ParticipationComparisonContext(
        as_of=at,
        asset=snap.analysis.series.asset,
        product=snap.analysis.series.product,
        four_hour=frame,
        daily=daily,
        daily_status="projected" if daily else "not_requested",
        **{
            kind: ParticipationInputReference(
                source=value.source, input_hash=digest(value.model_dump(mode="json"))
            )
            for kind, value in data.items()
        },
    )
    return dict(
        asset=context.asset,
        product=context.product,
        timeframe="4h",
        participation=context.model_dump(mode="json"),
        participationError=False,
        data=dict(
            generated_at=at.isoformat(),
            prices=[
                dict(
                    series=s.analysis.series.model_dump(mode="json"),
                    snapshot=s.model_dump(mode="json"),
                )
                for s in roots
            ],
        ),
    )


def check(state):
    actual = js(state, module="participation_context.js", function="classifyParticipation")
    assert actual == participation_reading(state).model_dump(mode="json")
    assert actual["fourHour"]["status"] == "observed"
    return actual


@pytest.mark.parametrize("product", ["SPOT", "SWAP"])
@pytest.mark.parametrize("mirror", [False, True])
@pytest.mark.parametrize("equal", [False, True])
def test_scope_and_non_divergence_are_not_cherry_picked(product, mirror, equal):
    output = check(text_state(short_case(product=product, mirror=mirror, equal_price=equal)))
    text = output["summary"]
    assert "USD（供应方金额口径）" in text and "跨市场旁证" in text
    assert "张" in text if product == "SWAP" else "BTC" in text
    if equal:
        assert "未形成严格背离" in output["fourHour"]["pairs"][-1]["obvText"]


@pytest.mark.parametrize("missing", [5, 10, 14])
def test_partial_cvd_coverage_does_not_erase_other_measures(missing):
    snap, history, data, at = short_case()
    data["spot"] = data["spot"].model_copy(
        update={"buckets": tuple(b for i, b in enumerate(data["spot"].buckets) if i != missing)}
    )
    output = check(text_state((snap, history, data, at)))
    assert "不跨缺口比较" in output["summary"]
    assert "仅比较端点存量" in output["summary"]


def test_zero_oi_base_and_middle_gap_remain_explicit():
    snap, history, data, at = short_case()
    rows = list(data["oi"].buckets)
    rows[5] = rows[5].model_copy(update={k: Decimal(0) for k in ("open", "high", "low", "close")})
    data["oi"] = data["oi"].model_copy(
        update={"buckets": tuple(b for i, b in enumerate(rows) if i != 10)}
    )
    output = check(text_state((snap, history, data, at)))
    assert "基数0，百分比—" in output["summary"] and "中间覆盖9/10根" in output["summary"]


@pytest.mark.parametrize("n", [91, 92, 93, 101])
def test_candidate_and_formed_lifecycle_interpretation_match(n):
    snap, history = history_case(n=n)
    _, _, data, at, _ = inputs(count=n)
    state = text_state((snap, history, data, max(at, snap.published_at)))
    output = check(state)
    target = next(
        p
        for p in state["participation"]["four_hour"]["pairs"]
        if p["first"]["index"] == 60 and p["second"]["index"] == 90
    )
    selected = next(p for p in output["fourHour"]["pairs"] if p["pairId"] == target["pair_id"])
    assert ("右侧完整K线" in selected["lifecycleText"]) == (n < 93)


def test_native_daily_only_uses_obv_and_not_four_hour_replacements():
    snap, history = projection([100 + i % 5 for i in range(200)])
    _, _, data, at, _ = inputs(count=200)
    day, dh, _, _ = short_case(timeframe="1d")
    output = check(text_state((snap, history, data, max(at, day.published_at)), day_case=(day, dh)))
    assert output["daily"]["pairs"]
    assert "未作日线替代" in output["daily"]["pairs"][-1]["spotText"]
    assert "未作日线替代" in output["daily"]["pairs"][-1]["oiText"]


def test_small_raw_delta_is_not_lost_in_rounded_cumulative_levels():
    snap, history, _, _ = short_case()
    rows = list(history.candles)
    rows[1] = rows[1].model_copy(update={"volume": Decimal("1e64")})
    history = history.model_copy(update={"candles": tuple(rows)})
    snap = reanalyze(snap, history)
    deltas = [0] * 20
    deltas[0], deltas[6] = "1e64", 1
    _, _, data, at, _ = inputs(count=20, deltas=deltas)
    output = check(text_state((snap, history, data, at)))
    assert "变化+1 USD" in output["summary"] and "常规底背离" in output["summary"]


def test_price_can_confirm_on_the_bar_that_confirms_the_second_anchor():
    snap, history, data, at = short_case()
    rows = list(history.candles)
    rows[16] = rows[16].model_copy(update={"high": Decimal(115), "close": Decimal(110)})
    history = history.model_copy(update={"candles": tuple(rows)})
    state = text_state((reanalyze(snap, history), history, data, at))
    pair = next(
        p
        for p in state["participation"]["four_hour"]["pairs"]
        if p["first"]["index"] == 5 and p["second"]["index"] == 14
    )
    assert pair["confirmation_close_ms"] == pair["formed_close_ms"]
    output = check(state)
    assert "收盘越过" in output["summary"]


@pytest.mark.parametrize("fault", ["clock", "candidate", "confirmation"])
def test_invalid_geometry_never_produces_a_current_interpretation(fault):
    state = deepcopy(text_state(short_case()))
    target = state["participation"]["four_hour"]["pairs"][0]
    if fault == "clock":
        state["participation"]["as_of"] = (short_case()[3] + timedelta(days=1)).isoformat()
    elif fault == "candidate":
        target["lifecycle"] = "candidate"
    else:
        target["lifecycle"] = "price_confirmed"
        target["confirmation_close_ms"] = None
    output = js(state, module="participation_context.js", function="classifyParticipation")
    assert output["fourHour"]["status"] == "unknown" and not output["references"]
