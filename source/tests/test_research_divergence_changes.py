"""Real price progression, corrections, observation lifecycle and known-time guards."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError
from test_research_divergence import event, history_case, reanalyze

from app.services.research_divergence import divergence_frame
from app.services.research_divergence_changes import compare_divergences, comparison_frame


def observed(n, *, last=None, expiry_bars=40, **kwargs):
    snapshot, history = history_case(n, **kwargs)
    if last is not None:
        tail = history.candles[-1].model_copy(
            update={key: Decimal(last) for key in ("open", "high", "low", "close")}
        )
        history = history.model_copy(update={"candles": (*history.candles[:-1], tail)})
        snapshot = reanalyze(snapshot, history)
    frame = divergence_frame(snapshot, history, expiry_bars=expiry_bars)
    known = snapshot.published_at + timedelta(seconds=1)
    return comparison_frame(frame, snapshot, history, as_of=known), snapshot, history


def selected(change, comparison):
    identity = event(comparison.frame).event_id
    return next(c for c in change.changes if c.event_id == identity)


@pytest.mark.parametrize("mirror", [False, True])
def test_confirmation_advances_on_current_close_with_original_pair_and_boundary(mirror):
    old, _, _ = observed(100, mirror=mirror)
    new, _, _ = observed(101, mirror=mirror)
    change = compare_divergences(old, new)
    assert change.kind == "compared" and change.revised_bars == 0
    item = selected(change, new)
    assert item.kind == "price_confirmed" and item.market_event
    assert item.event_close_ms == new.frame.event_time_ms
    assert item.previous_stage == "watching" and item.current_stage == "price_confirmed"


def test_candidate_confirmation_is_observation_not_reversal_probability():
    old, _, _ = observed(92)
    new, _, _ = observed(93)
    item = selected(compare_divergences(old, new), new)
    assert item.kind == "anchor_confirmed" and not item.market_event
    assert item.event_close_ms == event(new.frame).formed_close_ms


def test_return_and_reclaim_do_not_repeat_first_confirmation():
    before, _, _ = observed(115)
    inside, _, _ = observed(116)
    returned = selected(compare_divergences(before, inside), inside)
    assert returned.kind == "returned_inside" and returned.market_event
    assert returned.previous_position == "outside" and returned.current_position == "inside"
    after, _, _ = observed(117, last="95")
    reclaimed = selected(compare_divergences(inside, after), after)
    assert reclaimed.kind == "reclaimed_neckline"
    assert event(after.frame).confirmation_close_ms < after.frame.event_time_ms


def test_invalidation_and_expiry_are_retained_and_distinct_outcomes():
    old, _, _ = observed(104)
    failed, _, _ = observed(105, last="60")
    invalidated = selected(compare_divergences(old, failed), failed)
    assert invalidated.kind == "invalidated" and invalidated.market_event
    old, _, _ = observed(104, expiry_bars=12)
    expired, _, _ = observed(105, expiry_bars=12)
    expiration = selected(compare_divergences(old, expired), expired)
    assert expiration.kind == "expired" and not expiration.market_event
    assert expiration.event_close_ms == event(expired.frame).expiry_close_ms


def test_raw_revision_is_not_a_new_market_event_even_if_pair_id_is_unchanged():
    old, _, _ = observed(100)
    _, snapshot, history = observed(101)
    rows = list(history.candles)
    rows[40] = rows[40].model_copy(
        update={key: Decimal(99) for key in ("open", "high", "low", "close")}
    )
    history = history.model_copy(update={"candles": tuple(rows)})
    snapshot = reanalyze(snapshot, history)
    frame = divergence_frame(snapshot, history, expiry_bars=40)
    new = comparison_frame(frame, snapshot, history, as_of=snapshot.published_at)
    result = compare_divergences(old, new)
    assert result.kind == "input_revised" and result.revised_bars == 1 and not result.changes


def test_rollover_pauses_momentum_comparison_but_preserves_frozen_price_proof():
    old, _, _ = observed(100)
    _, snapshot, history = observed(101)
    history = history.model_copy(update={"candles": history.candles[1:]})
    snapshot = reanalyze(snapshot, history)
    frame = divergence_frame(snapshot, history, expiry_bars=40)
    new = comparison_frame(frame, snapshot, history, as_of=snapshot.published_at)
    result = compare_divergences(old, new)
    assert result.kind == "compared" and result.basis_changed
    assert result.momentum_comparison == "basis_changed" and not result.revised_bars
    item = selected(result, old)
    assert item.kind == "price_confirmed" and item.market_event
    assert item.price_basis == "previous_frozen_pair"


def test_detector_omission_cannot_erase_an_old_confirmed_pair_price_crossing():
    old, _, _ = observed(100)
    new, _, _ = observed(101)
    identity = event(old.frame).event_id
    frame = new.frame.model_copy(
        update={
            "events": tuple(e for e in new.frame.events if e.event_id != identity),
            "omitted_older_events": new.frame.omitted_older_events + 1,
        }
    )
    frame = type(frame).model_validate(frame.model_dump(mode="json"))
    revised = new.model_copy(update={"frame": frame})
    result = selected(compare_divergences(old, revised), old)
    assert result.kind == "price_confirmed" and result.market_event
    assert not result.current_projection_contains_pair
    assert result.detector_current_stage is None
    assert result.price_basis == "previous_frozen_pair"


def test_decimal_format_revision_is_not_a_changed_measurement():
    old, _, _ = observed(100)
    _, snapshot, history = observed(101)
    rows = tuple(b.model_copy(update={"volume": Decimal("1.0000")}) for b in history.candles)
    history = history.model_copy(update={"candles": rows})
    snapshot = reanalyze(snapshot, history)
    frame = divergence_frame(snapshot, history, expiry_bars=40)
    new = comparison_frame(frame, snapshot, history, as_of=snapshot.published_at)
    result = compare_divergences(old, new)
    assert result.kind == "compared" and result.revised_bars == 0
    assert selected(result, old).kind == "price_confirmed"


@pytest.mark.parametrize(
    "mode,expected",
    [
        ("scope", "scope_changed"),
        ("method", "method_changed"),
        ("ema_profile", "method_changed"),
        ("same", "same_close"),
        ("gap", "nonadjacent"),
        ("late", "late_knowledge"),
        ("none", "not_compared"),
    ],
)
def test_incomparable_inputs_never_emit_price_events(mode, expected):
    old, _, _ = observed(100)
    new, snapshot, history = observed(101)
    if mode == "scope":
        new, _, _ = observed(101, asset="ETH")
    elif mode == "method":
        new, _, _ = observed(101, expiry_bars=12)
    elif mode == "ema_profile":
        old = old.model_copy(update={"price_formula_version": "crypto-price-v2"})
        new = new.model_copy(update={"price_formula_version": "crypto-price-v3"})
    elif mode == "same":
        new = old
    elif mode == "gap":
        new, _, _ = observed(102)
    elif mode == "late":
        cutoff = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(
            milliseconds=new.frame.event_time_ms,
            seconds=1,
        )
        old = old.model_copy(update={"as_of": cutoff})
    elif mode == "none":
        old = None
    result = compare_divergences(old, new)
    assert result.kind == expected and not result.changes
    assert result.comparison_basis == "not_comparable"


def test_unknown_or_forged_input_scope_and_market_event_clock_are_rejected():
    old, _, _ = observed(100)
    new, snapshot, history = observed(101)
    with pytest.raises(ValidationError, match="identity"):
        comparison_frame(
            new.frame, snapshot, history, as_of=snapshot.published_at - timedelta(seconds=1)
        )
    with pytest.raises(ValueError, match="scope_mismatch"):
        comparison_frame(old.frame, snapshot, history, as_of=snapshot.published_at)
    original = event(new.frame)
    changed = original.model_copy(
        update={
            "neckline": original.neckline.model_copy(
                update={"price": original.neckline.price + 1},
            )
        }
    )
    forged = new.frame.model_copy(
        update={
            "events": tuple(
                changed if e.event_id == original.event_id else e for e in new.frame.events
            ),
        }
    )
    with pytest.raises(ValueError, match="price_anchor_changed"):
        comparison_frame(forged, snapshot, history, as_of=snapshot.published_at)
    raw = compare_divergences(old, new).model_dump(mode="json")
    target = next(c for c in raw["changes"] if c["market_event"])
    target["event_close_ms"] -= new.frame.series.duration_ms
    with pytest.raises(ValidationError, match="market_clock"):
        type(compare_divergences(old, new)).model_validate(raw)
