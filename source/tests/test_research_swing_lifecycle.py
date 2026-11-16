"""Fixed references must remain causal across degree, direction and scale."""

from datetime import timedelta
from decimal import Context, Decimal, localcontext

import pytest
from test_research_swing import frame as source_frame
from test_research_swing import prefix, swing_history

from app.schemas.research import ResearchCandle
from app.services.research_swing_lifecycle import (
    CausalSwingLifecycleEngine,
    analyze_swing_lifecycles,
)

LINEAGE = "a" * 64  # Explicit offline-fixture namespace, not a published source lineage.
DOWN_KNOTS = (130, 100, 124, 88, 118, 76, 112, 70)


def history_for(direction="down", *, scale="1", **kwargs):
    history = swing_history(knots=DOWN_KNOTS, **kwargs)
    factor = Decimal(scale)
    candles = []
    for bar in history.candles:
        if direction == "up":
            values = dict(
                open=300 - bar.open,
                high=300 - bar.low,
                low=300 - bar.high,
                close=300 - bar.close,
            )
        else:
            values = {name: getattr(bar, name) for name in ("open", "high", "low", "close")}
        values = {key: value * factor for key, value in values.items()}
        candles.append(bar.model_copy(update={**values, "quote_volume": values["close"] * 10}))
    return history.model_copy(update={"candles": tuple(candles)})


def lifecycle(history, *, lineage_id=LINEAGE):
    return analyze_swing_lifecycles(
        history,
        lineage_id=lineage_id,
        as_of=history.received_at,
        reconstructed_at=history.received_at,
    )


def engine_for(history):
    engine = CausalSwingLifecycleEngine(history.series, lineage_id=LINEAGE)
    for bar in history.candles:
        engine.append(bar)
    return engine


def capture(engine, history):
    return engine.frame(
        source_url=history.source_url,
        source_available_at=history.received_at,
        as_of=history.received_at,
        reconstructed_at=history.received_at,
    )


def reference(frame, direction, degree="local"):
    return next(
        m for m in reversed(frame.references) if m.degree == degree and m.direction == direction
    )


def append_bar(engine, close, *, low=None, high=None):
    close = Decimal(close)
    previous = engine._ledger.candles[-1]
    bar = ResearchCandle(
        ts_open=previous.ts_open + engine.source.series.duration_ms,
        open=close,
        close=close,
        low=close if low is None else Decimal(low),
        high=close if high is None else Decimal(high),
        volume="10",
        quote_volume=close * 10,
        closed=True,
    )
    engine.append(bar)
    return bar.ts_open + engine.source.series.duration_ms


def model_events(frame, identity):
    return [event for event in frame.events if event.model_id == identity]


@pytest.mark.parametrize("asset", ["BTC", "ETH", "HYPE", "OKB"])
@pytest.mark.parametrize("timeframe", ["4h", "1d"])
@pytest.mark.parametrize("scale", ["0.000001", "1", "1000"])
def test_prefixes_do_not_retract_references_revisions_events_or_rejections(asset, timeframe, scale):
    history = history_for(asset=asset, timeframe=timeframe, scale=scale)
    full = lifecycle(history)
    models = {m.model_id: m for m in full.references}
    for length in range(18, len(history.candles), 5):
        current = lifecycle(prefix(history, length))
        at = current.source_checkpoint.context.last_open_ms + history.series.duration_ms
        assert current.events == tuple(e for e in full.events if e.close_ms <= at)
        assert current.rejected_proofs == tuple(
            p for p in full.rejected_proofs if p.observed_close_ms <= at
        )
        assert {m.model_id for m in current.references} == {
            m.model_id for m in full.references if m.formed_close_ms <= at
        }
        for model in current.references:
            later = models[model.model_id]
            assert model.protected_anchor_id == later.protected_anchor_id
            assert model.protected_price == later.protected_price
            assert model.formed_close_ms == later.formed_close_ms
            assert model.first_open_ms == later.first_open_ms
            assert model.revisions == tuple(r for r in later.revisions if r.observed_close_ms <= at)
    assert len(full.references) >= 6
    upstream = source_frame(history)
    assert all(
        getattr(full.source_checkpoint.context, name) == getattr(upstream, name)
        for name in type(full.source_checkpoint.context).model_fields
    )


@pytest.mark.parametrize("direction", ["up", "down"])
def test_four_confirmed_pivots_prove_direction_but_new_key_never_moves_old_key(direction):
    history = history_for(direction)
    full = lifecycle(history)
    anchors = {a.anchor_id: a for layer in full.source_checkpoint.layers for a in layer.anchors}
    for model in full.references:
        key = anchors[model.protected_anchor_id]
        assert (key.point.kind, key.relation) == (
            ("low", "HL") if direction == "up" else ("high", "LH")
        )
        assert model.protected_price == key.point.price
        assert model.interpretation == "unbreached_key_is_not_a_current_trend_or_trade_permission"
        for revision in model.revisions:
            proof = [anchors[a] for a in revision.anchor_ids]
            assert all(a.confirmed_close_ms <= revision.observed_close_ms for a in proof)
    for degree in ("local", "intermediate", "major"):
        models = [m for m in full.references if m.degree == degree]
        assert len(models) >= 2
        assert len({m.protected_anchor_id for m in models}) == len(models)
        assert all(m.phase == "unbreached" for m in models)
        revised = next(m for m in models if len(m.revisions) == 2)
        before, after = revised.revisions
        assert before.observed_close_ms < after.observed_close_ms
        assert (after.continuation_price > before.continuation_price) == (direction == "up")


@pytest.mark.parametrize("direction", ["up", "down"])
@pytest.mark.parametrize("scale", ["0.000001", "1", "1000"])
def test_wick_and_equal_close_do_not_break_and_break_bar_cannot_retest_itself(direction, scale):
    history = history_for(direction, scale=scale)
    engine = engine_for(history)
    model = reference(capture(engine, history), direction)
    key, step = model.protected_price, Decimal(scale)
    sign = 1 if direction == "down" else -1
    original, beyond = key - sign * step, key + sign * step
    low, high = key - step, key + step
    touch = append_bar(engine, original, low=low, high=high)
    append_bar(engine, original, low=low, high=high)
    append_bar(engine, key, low=low, high=high)
    current = capture(engine, history)
    updated = next(m for m in current.references if m.model_id == model.model_id)
    assert updated.phase == "unbreached"
    assert updated.first_touch_close_ms == updated.first_wick_close_ms == touch
    kinds = [e.kind for e in model_events(current, model.model_id)]
    assert kinds.count("boundary_touch") == kinds.count("wick_cross") == 1
    at = append_bar(engine, beyond, low=low, high=high)
    current = capture(engine, history)
    updated = next(m for m in current.references if m.model_id == model.model_id)
    assert updated.phase == "closed_break" and updated.break_close_ms == at
    assert updated.retest_touch_close_ms is None and updated.retest_held_close_ms is None
    assert [e.kind for e in model_events(current, model.model_id) if e.close_ms == at] == [
        "closed_break"
    ]


@pytest.mark.parametrize("direction", ["up", "down"])
@pytest.mark.parametrize("equal_first", [False, True])
def test_later_retest_strict_hold_then_loss_is_terminal_even_if_price_breaks_again(
    direction, equal_first
):
    history = history_for(direction)
    engine = engine_for(history)
    model = reference(capture(engine, history), direction)
    key = model.protected_price
    sign = 1 if direction == "down" else -1
    original, beyond = key - sign, key + sign
    broken = append_bar(engine, beyond)  # Gap entirely across the key is still a closed break.
    touched = append_bar(engine, key if equal_first else beyond, low=key - 1, high=key + 1)
    if equal_first:
        pending = next(
            m for m in capture(engine, history).references if m.model_id == model.model_id
        )
        assert pending.phase == "retest_pending" and pending.retest_held_close_ms is None
        append_bar(engine, key)
        held = append_bar(engine, beyond)  # A gap away from equal close must visit this key.
    else:
        held = touched
    updated = next(m for m in capture(engine, history).references if m.model_id == model.model_id)
    assert updated.break_close_ms == broken < touched <= held
    assert updated.phase == "retest_held"
    assert updated.retest_touch_close_ms == touched and updated.retest_held_close_ms == held
    lost = append_bar(engine, original)
    append_bar(engine, beyond)
    current = capture(engine, history)
    updated = next(m for m in current.references if m.model_id == model.model_id)
    assert updated.phase == "reclaimed" and updated.reclaimed_close_ms == lost
    events = model_events(current, model.model_id)
    assert events[-1].kind == "retest_lost" and events[-1].close_ms == lost
    assert sum(e.kind == "closed_break" for e in events) == 1


@pytest.mark.parametrize("direction", ["up", "down"])
def test_reclaim_before_retest_never_becomes_a_successful_retest(direction):
    history = history_for(direction)
    engine = engine_for(history)
    model = reference(capture(engine, history), direction)
    key, sign = model.protected_price, 1 if direction == "down" else -1
    append_bar(engine, key + sign)
    lost = append_bar(engine, key - sign, low=key - 2, high=key + 2)
    current = capture(engine, history)
    events = model_events(current, model.model_id)
    assert events[-1].kind == "break_reclaimed" and events[-1].close_ms == lost
    assert not any(e.kind.startswith("retest_") for e in events)


def test_local_key_break_does_not_break_the_older_larger_reference():
    history = swing_history(
        knots=(190, 100, 166, 76, 142, 52, 136, 46, 112, 106, 118, 100, 112, 94)
    )
    engine = engine_for(history)
    before = capture(engine, history)
    local = reference(before, "down", "local")
    major = next(m for m in before.references if m.degree == "major" and m.direction == "down")
    assert major.protected_price > local.protected_price + 1
    append_bar(engine, local.protected_price + 1)
    after = {m.model_id: m for m in capture(engine, history).references}
    assert after[local.model_id].phase == "closed_break"
    assert after[major.model_id].phase == "unbreached"
    assert after[major.model_id].protected_price == major.protected_price
    # These independent references do not assert an unvalidated parent/child relation.


@pytest.mark.parametrize(
    "knots",
    [
        (130, 100, 124, 88, 142, 82),
        (130, 100, 154, 112, 178, 88, 124),
    ],
)
def test_key_closed_through_before_delayed_confirmation_is_rejected(knots):
    history = swing_history(knots=knots)
    current = lifecycle(history)
    assert current.rejected_proofs
    for proof in current.rejected_proofs:
        assert proof.first_breach_close_ms <= proof.observed_close_ms
        assert not any(
            proof.anchor_ids == rev.anchor_ids for m in current.references for rev in m.revisions
        )
    for length in range(26, len(history.candles), 3):
        partial = lifecycle(prefix(history, length))
        at = partial.candles[-1].ts_open + history.series.duration_ms
        assert partial.rejected_proofs == tuple(
            p for p in current.rejected_proofs if p.observed_close_ms <= at
        )


def test_every_bar_stream_matches_reconstruction_and_numeric_spelling_does_not_change_identity():
    history = history_for()
    engine = CausalSwingLifecycleEngine(history.series, lineage_id=LINEAGE)
    for length, bar in enumerate(history.candles, 1):
        engine.append(bar)
        assert capture(engine, history) == lifecycle(prefix(history, length))
    padded = tuple(
        ResearchCandle.model_validate(
            {
                **bar.model_dump(mode="json"),
                **{
                    name: format(getattr(bar, name), ".12f")
                    for name in ("open", "high", "low", "close", "volume", "quote_volume")
                },
            }
        )
        for bar in history.candles
    )
    with localcontext(Context(prec=7)):
        exact = lifecycle(history.model_copy(update={"candles": padded}))
    assert exact == capture(engine, history)


def test_lineage_is_required_and_affects_reference_identity_without_changing_source():
    history = history_for()
    first, second = lifecycle(history), lifecycle(history, lineage_id="b" * 64)
    assert first.source_checkpoint == second.source_checkpoint
    assert {m.model_id for m in first.references}.isdisjoint(m.model_id for m in second.references)
    for invalid in (None, "", "a" * 63, "A" * 64, 42):
        with pytest.raises(ValueError, match="lineage_invalid"):
            lifecycle(history, lineage_id=invalid)
    with pytest.raises(TypeError):
        analyze_swing_lifecycles(
            history, as_of=history.received_at, reconstructed_at=history.received_at
        )


def test_invalid_input_does_not_mutate_engine_and_forming_tail_is_excluded():
    history = history_for()
    engine = engine_for(prefix(history, 30))
    before = capture(engine, history)
    for invalid in (
        history.candles[32],
        history.candles[30].model_copy(update={"closed": False}),
        history.candles[30].model_copy(update={"close": 1.5}),
        history.candles[30].model_copy(update={"low": Decimal(999)}),
    ):
        with pytest.raises(ValueError):
            engine.append(invalid)
        assert capture(engine, history) == before
    forming = history.candles[30].model_copy(update={"closed": False})
    assert (
        lifecycle(history.model_copy(update={"candles": history.candles[:30] + (forming,)}))
        == before
    )
    with pytest.raises(ValueError, match="unclosed_or_future"):
        lifecycle(
            history.model_copy(
                update={"candles": history.candles[:29] + (forming,) + history.candles[31:]}
            )
        )
    with pytest.raises(ValueError, match="known_time_invalid"):
        analyze_swing_lifecycles(
            history,
            lineage_id=LINEAGE,
            as_of=history.received_at - timedelta(days=1),
            reconstructed_at=history.received_at,
        )
    with pytest.raises(ValueError, match="swing_no_closed_bars"):
        analyze_swing_lifecycles(
            history.model_copy(update={"candles": ()}),
            lineage_id=LINEAGE,
            as_of=history.received_at,
            reconstructed_at=history.received_at,
        )
