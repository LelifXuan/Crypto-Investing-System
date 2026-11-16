"""Independent exact closed-bar brackets, not announcement-tick causality."""

from copy import deepcopy
from datetime import timedelta
from decimal import ROUND_DOWN, Decimal, localcontext

import pytest
from pydantic import ValidationError
from test_research_momentum import START, projection

from app.schemas.research_macro_release_context import MacroPriceReaction
from app.schemas.research_price import ResearchPriceAnalysis
from app.services.research_macro_reactions import closed_bar_reaction
from app.services.research_price import analyze_history


def prices(*, timeframe="4h", scale="1", after="110"):
    with localcontext() as ctx:
        ctx.prec = 100
        values = [str(Decimal("100") * Decimal(scale))] * 80
        values[40] = str(Decimal(after) * Decimal(scale))
    return projection(values, timeframe=timeframe)


def event(snapshot, offset_ms=1800000):
    return START + timedelta(milliseconds=40 * snapshot.analysis.series.duration_ms + offset_ms)


@pytest.mark.parametrize("after,change", [("110", "10"), ("90", "-10"), ("100", "0")])
@pytest.mark.parametrize("scale", ["1", "0.000001", "1000000000000"])
def test_exact_returns_invariant_under_price_units_and_global_decimal_context(after, change, scale):
    snapshot, history = prices(scale=scale, after=after)
    original = deepcopy((snapshot, history))
    with localcontext() as ctx:
        ctx.prec = 6
        ctx.rounding = ROUND_DOWN
        result = closed_bar_reaction(
            snapshot, history, event(snapshot), as_of=snapshot.published_at
        )
    assert (snapshot, history) == original
    assert result.status == "observed" and result.percent_change == Decimal(change)
    assert result.before_event_gap_ms == 1800000 and result.after_event_gap_ms == 12600000
    assert (
        result.attribution == "not_isolated"
        and result.basis == "closed_bar_bracket_not_intraday_event_return"
    )
    assert isinstance(result.model_dump(mode="json")["percent_change"], str)


@pytest.mark.parametrize(
    "timeframe,offset,before_gap,after_gap",
    [("4h", 0, 0, 14400000), ("1d", 45000000, 45000000, 41400000)],
)
def test_boundary_and_daily_windows_preserve_actual_distance_to_release(
    timeframe, offset, before_gap, after_gap
):
    snapshot, history = prices(timeframe=timeframe)
    result = closed_bar_reaction(
        snapshot, history, event(snapshot, offset), as_of=snapshot.published_at
    )
    assert result.status == "observed"
    assert (result.before_event_gap_ms, result.after_event_gap_ms) == (before_gap, after_gap)


@pytest.mark.parametrize(
    "fault,expected",
    [
        ("future_source", "not_known_at_cutoff"),
        ("future_event", "not_known_at_cutoff"),
        ("too_early", "outside_history"),
        ("no_after", "not_yet_closed"),
        ("forming", "invalid_prices"),
        ("wrong_product", "invalid_prices"),
        ("wrong_hash", "invalid_prices"),
        ("wrong_received", "invalid_prices"),
    ],
)
def test_unknown_and_mismatched_sources_never_produce_zero_or_direction(fault, expected):
    snapshot, history = prices()
    release = event(snapshot)
    cutoff = snapshot.published_at
    if fault == "future_source":
        cutoff -= timedelta(microseconds=1)
    elif fault == "future_event":
        release = cutoff + timedelta(seconds=1)
    elif fault == "too_early":
        release = START
    elif fault == "no_after":
        release = START + timedelta(milliseconds=80 * history.series.duration_ms)
    elif fault == "forming":
        history = history.model_copy(
            update={
                "candles": (
                    *history.candles[:-1],
                    history.candles[-1].model_copy(update={"closed": False}),
                )
            }
        )
    elif fault == "wrong_product":
        history = history.model_copy(
            update={"series": history.series.model_copy(update={"product": "SWAP"})}
        )
    elif fault == "wrong_hash":
        snapshot = snapshot.model_copy(
            update={"analysis": snapshot.analysis.model_copy(update={"input_hash": "f" * 64})}
        )
    else:
        history = history.model_copy(
            update={"received_at": history.received_at + timedelta(microseconds=1)}
        )
    result = closed_bar_reaction(snapshot, history, release, as_of=cutoff)
    assert result.status == expected
    assert all(
        getattr(result, k) is None
        for k in [
            "before_close",
            "after_close",
            "price_change",
            "percent_change",
            "sample_input_hash",
        ]
    )


@pytest.mark.parametrize("missing,expected", [(40, "history_gap"), (70, "observed")])
def test_gap_inside_event_bracket_is_distinct_from_unrelated_later_gap(missing, expected):
    snapshot, history = prices()
    history = history.model_copy(
        update={"candles": tuple(b for i, b in enumerate(history.candles) if i != missing)}
    )
    analysis = ResearchPriceAnalysis.model_validate(
        analyze_history(history, now=snapshot.analysis.calculated_at)
    )
    snapshot = snapshot.model_copy(update={"analysis": analysis})
    result = closed_bar_reaction(snapshot, history, event(snapshot), as_of=snapshot.published_at)
    assert result.status == expected
    if expected == "history_gap":
        assert result.percent_change is None


def test_tiny_positive_exact_price_change_not_lost_to_float_or_subtraction_cancellation():
    values = ["100"] * 80
    values[40] = "100.000000000000000000000000000000000000000000000000000000000000001"
    snapshot, history = projection(values)
    result = closed_bar_reaction(snapshot, history, event(snapshot), as_of=snapshot.published_at)
    assert result.status == "observed" and result.percent_change > 0
    assert result.price_change == Decimal("1e-63")


def test_sample_identity_ignores_unused_fields_but_detects_close_or_market_revision():
    snapshot, history = prices()
    release = event(snapshot)
    original = closed_bar_reaction(snapshot, history, release, as_of=snapshot.published_at)
    for changes, changed in [
        (
            {"volume": Decimal("200"), "quote_volume": Decimal("10000"), "high": Decimal("200")},
            False,
        ),
        ({"close": Decimal("111"), "high": Decimal("111")}, True),
        ({"close": Decimal("110.0000")}, False),
    ]:
        rows = list(history.candles)
        rows[40] = rows[40].model_copy(update=changes)
        updated = history.model_copy(update={"candles": tuple(rows)})
        revised = snapshot.model_copy(
            update={
                "analysis": ResearchPriceAnalysis.model_validate(
                    analyze_history(updated, now=snapshot.analysis.calculated_at)
                )
            }
        )
        reaction = closed_bar_reaction(revised, updated, release, as_of=snapshot.published_at)
        assert (reaction.sample_input_hash != original.sample_input_hash) is changed
        assert reaction.status == "observed"
    other, other_history = projection(["100"] * 40 + ["110"] + ["100"] * 39, product="SWAP")
    assert (
        closed_bar_reaction(
            other, other_history, release, as_of=other.published_at
        ).sample_input_hash
        != original.sample_input_hash
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("price_change", "999"),
        ("percent_change", "-10"),
        ("before_event_gap_ms", 0),
        ("after_event_gap_ms", 0),
        ("sample_input_hash", "f" * 64),
        ("source_available_at", None),
        ("input_hash", None),
        ("after_close_ms", 1),
    ],
)
def test_typed_reaction_rejects_inconsistent_derived_values(field, value):
    snapshot, history = prices()
    result = closed_bar_reaction(snapshot, history, event(snapshot), as_of=snapshot.published_at)
    with pytest.raises(ValidationError):
        MacroPriceReaction.model_validate({**result.model_dump(mode="json"), field: value})
