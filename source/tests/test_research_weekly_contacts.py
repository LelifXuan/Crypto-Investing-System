"""Independent causal weekly oracles on synthetic exact-price publications."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import ROUND_DOWN, ROUND_UP, Decimal, localcontext

import pytest
from pydantic import ValidationError
from test_research_divergence import event, history_case, prices, reanalyze
from test_research_momentum import START, projection

from app.schemas.research_weekly_contacts import ResearchWeeklyContacts
from app.services.research_divergence import divergence_frame
from app.services.research_horizons import DAY, MONDAY, WEEK
from app.services.research_weekly_contacts import complete_weeks, weekly_contacts


def test_prefix_memo_keeps_each_touch_exact_and_never_crosses_calls(monkeypatch):
    import app.services.research_weekly_contacts as module

    price, history = projection(prices() * 4)
    history = history.model_copy(
        update={
            "received_at": history.received_at + timedelta(days=1200),
            "candles": tuple(
                bar.model_copy(update={"ts_open": bar.ts_open + 1200 * DAY})
                for bar in history.candles
            ),
        }
    )
    price = reanalyze(price, history)
    frame = divergence_frame(price, history)
    count = (price.analysis.event_time_ms - int(START.timestamp() * 1000)) // DAY
    day, days = projection([67] * count, timeframe="1d")
    at = max(price.published_at, day.published_at) + timedelta(seconds=1)
    original, calls = module.canonical_momentum_decimal, []

    def counted(value):
        calls.append(value)
        return original(value)

    monkeypatch.setattr(module, "canonical_momentum_decimal", counted)
    result = weekly_contacts(frame, price, history, day, days, as_of=at)
    assert len(result.observations) > 1
    # A bounded work assertion, rather than a flaky wall-clock deadline. Same
    # immutable source days must not be normalized again for every touch.
    assert len(calls) <= 6 * len(days.candles)
    by_time = {bar.ts_open: bar for bar in history.candles}
    uncached = tuple(
        module._observation(
            event,
            by_time[event.second.open_ms],
            days.candles,
            days.series,
            profile=day.analysis.formula_version,
        )
        for event in frame.events
    )
    assert result.observations == uncached
    # Caches are call-local; a subsequent projection cannot inherit a memo
    # from another archive or market that happens to share candle timestamps.
    calls.clear()
    assert weekly_contacts(frame, price, history, day, days, as_of=at) == result
    assert 0 < len(calls) <= 6 * len(days.candles)


def example(*, shift=200, asset="BTC", product="SPOT", formula="crypto-price-v2"):
    price, history = history_case(
        shift_days=shift, asset=asset, product=product, touch=True, formula=formula
    )
    # The archive starts at Jan 1; only complete days before the 4H close appear.
    count = (price.analysis.event_time_ms - int(START.timestamp() * 1000)) // DAY
    day, daily_history = projection(
        [67] * count, timeframe="1d", asset=asset, product=product, formula=formula
    )
    frame = divergence_frame(price, history)
    as_of = max(price.published_at, day.published_at) + timedelta(seconds=1)
    return frame, price, history, day, daily_history, as_of


def selected(result, frame):
    identity = event(frame).event_id
    return next(o for o in result.observations if o.event_id == identity)


@pytest.mark.parametrize("asset", ["BTC", "ETH", "HYPE", "OKB"])
@pytest.mark.parametrize("product", ["SPOT", "SWAP"])
@pytest.mark.parametrize("shift", [200, 1200])
def test_exact_constant_weekly_ema_and_period_maturity(asset, product, shift):
    frame, price, history, day, daily_history, at = example(
        asset=asset,
        product=product,
        shift=shift,
    )
    result = weekly_contacts(frame, price, history, day, daily_history, as_of=at)
    observation = selected(result, frame)
    assert observation.status == "projected"
    assert observation.basis_close_ms <= observation.touch_open_ms
    assert (observation.basis_close_ms - MONDAY) % WEEK == 0
    ema = next(c for c in observation.contacts if c.label == "EMA12")
    assert ema.lower == ema.upper == 67 and ema.close_position == "inside"
    assert result.source_series.timeframe == "1d"
    assert observation.reference_timeframe == "1w"
    assert (
        result.source_published_at
        == day.published_at
        > observation.touch_open_ms * timedelta(milliseconds=1)
        + datetime(1970, 1, 1, tzinfo=timezone.utc)
    )
    assert observation.knowledge_basis == "archive_prefix_projection"
    assert (169 in observation.missing_ema_periods) == (shift == 200)
    assert 676 in observation.missing_ema_periods
    assert result == ResearchWeeklyContacts.model_validate(result.model_dump(mode="json"))
    assert result == weekly_contacts(frame, price, history, day, daily_history, as_of=at)


def test_current_weekly_contact_prices_use_the_daily_publication_profile():
    frame, price, history, day, days, at = example(shift=1200, formula="crypto-price-v3")
    result = weekly_contacts(frame, price, history, day, days, as_of=at)
    observation = selected(result, frame)
    assert result.formula_version == "research-weekly-contacts-v2"
    assert {c.label for c in observation.contacts if c.kind == "ema"} == {
        "EMA6",
        "EMA12",
        "EMA24",
        "EMA52",
    }
    assert all(c.lower == c.upper == 67 for c in observation.contacts if c.kind == "ema")


def test_monday_cutoff_excludes_current_and_partial_archive_weeks():
    _, history = projection([100] * 200, timeframe="1d")
    touch = int(datetime(2026, 4, 20, tzinfo=timezone.utc).timestamp() * 1000)
    weeks, used, status = complete_weeks(history.candles, touch)
    assert status == "projected"
    assert weeks[0].ts_open == int(datetime(2026, 1, 5, tzinfo=timezone.utc).timestamp() * 1000)
    assert weeks[-1].ts_open + WEEK == touch
    assert max(b.ts_open + DAY for b in used) == touch
    after = complete_weeks(history.candles, touch + 3 * DAY)
    assert after == (weeks, used, status)


def test_later_input_changes_and_future_gap_do_not_rewrite_earlier_contact():
    frame, price, history, day, daily_history, at = example()
    before = selected(weekly_contacts(frame, price, history, day, daily_history, as_of=at), frame)
    rows = [b for b in daily_history.candles if b.ts_open != before.basis_close_ms + DAY]
    rows[-1] = rows[-1].model_copy(
        update=dict(open=Decimal(500), high=Decimal(500), close=Decimal(500))
    )
    revised_history = daily_history.model_copy(update={"candles": tuple(rows)})
    revised = reanalyze(day, revised_history)
    assert revised.analysis.gaps and revised.analysis.input_hash != day.analysis.input_hash
    after = selected(
        weekly_contacts(
            frame,
            price,
            history,
            revised,
            revised_history,
            as_of=at,
        ),
        frame,
    )
    assert before == after
    # Actual producers may have discarded pre-gap rows. The new projection
    # must report that absence rather than recreating the discarded old weeks.
    cropped = revised_history.model_copy(
        update={
            "candles": tuple(
                b for b in revised_history.candles if b.ts_open >= revised.analysis.first_open_ms
            ),
        }
    )
    missing = selected(
        weekly_contacts(
            frame,
            price,
            history,
            revised,
            cropped,
            as_of=at,
        ),
        frame,
    )
    assert missing.status == "insufficient_history" and not missing.contacts


def test_past_gap_and_missing_last_complete_week_never_use_older_levels():
    frame, price, history, day, daily_history, at = example()
    for rows, expected in (
        (daily_history.candles[:70] + daily_history.candles[71:], "history_gapped"),
        (daily_history.candles[:-14], "source_lag"),
    ):
        revised_history = daily_history.model_copy(update={"candles": rows})
        revised = reanalyze(day, revised_history)
        observation = selected(
            weekly_contacts(
                frame,
                price,
                history,
                revised,
                revised_history,
                as_of=at,
            ),
            frame,
        )
        assert observation.status == expected and not observation.contacts


def test_short_source_unknown_clock_and_market_are_distinct():
    args = example(shift=0)
    frame, price, history, day, daily_history, at = args
    result = weekly_contacts(*args[:-1], as_of=at)
    assert selected(result, frame).status == "insufficient_history"
    assert weekly_contacts(frame, price, history, None, None, as_of=at).status == "not_requested"
    future = day.model_copy(update={"published_at": at + timedelta(seconds=1)})
    assert (
        weekly_contacts(frame, price, history, future, daily_history, as_of=at).status
        == "not_known"
    )
    wrong, wrong_history = projection([67] * 16, timeframe="1d", asset="ETH")
    with pytest.raises(ValueError, match="daily_scope"):
        weekly_contacts(frame, price, history, wrong, wrong_history, as_of=at)
    with pytest.raises(ValueError, match="aware_cutoff"):
        weekly_contacts(*args[:-1], as_of=at.replace(tzinfo=None))


def test_archive_mismatch_anchor_change_and_contact_tampering_are_rejected():
    frame, price, history, day, daily_history, at = example()
    bad_history = history.model_copy(update={"candles": history.candles[:-1]})
    with pytest.raises(ValueError, match="archive_mismatch"):
        weekly_contacts(frame, price, bad_history, day, daily_history, as_of=at)
    result = weekly_contacts(frame, price, history, day, daily_history, as_of=at)
    raw = result.model_dump(mode="json")
    index = next(
        i for i, o in enumerate(result.observations) if o.event_id == event(frame).event_id
    )
    for changes in (
        dict(basis_close_ms=event(frame).second.open_ms + WEEK),
        dict(reference_timeframe="1d"),
        dict(prefix_hash=None),
    ):
        bad = deepcopy(raw)
        bad["observations"][index].update(changes)
        with pytest.raises(ValidationError):
            ResearchWeeklyContacts.model_validate(bad)
    bad = deepcopy(raw)
    bad["observations"][index]["contacts"][0]["lower"] = "10000000"
    with pytest.raises(ValidationError):
        ResearchWeeklyContacts.model_validate(bad)


def test_weekly_fib_uses_only_confirmed_weekly_anchors_before_contact():
    frame, price, history, day, daily_history, at = example(shift=400)
    first_week = (daily_history.candles[0].ts_open - MONDAY) // WEEK
    knots = ((0, 100), (40, 110), (51, 70), (55, 100), (62, 88))
    rows = []
    with localcontext() as context:
        context.prec = 64
        for bar in daily_history.candles:
            week = (bar.ts_open - MONDAY) // WEEK - first_week
            for (left, a), (right, b) in zip(knots, knots[1:], strict=False):
                if left <= week <= right:
                    value = Decimal(a) + Decimal(b - a) * (week - left) / (right - left)
                    break
            rows.append(
                bar.model_copy(
                    update={key: value for key in ("open", "high", "low", "close", "quote_volume")}
                )
            )
    revised_history = daily_history.model_copy(update={"candles": tuple(rows)})
    revised = reanalyze(day, revised_history)
    result = weekly_contacts(frame, price, history, revised, revised_history, as_of=at)
    observation = selected(result, frame)
    fib = [c for c in observation.contacts if c.kind.startswith("fib_")]
    assert fib, observation
    assert observation.fibonacci_status == "ready"
    for contact in fib:
        assert all(
            a.confirmed_at_ms <= observation.basis_close_ms <= observation.touch_open_ms
            for a in contact.fib_anchors
        )
        assert all((a.open_ms - MONDAY) % WEEK == 0 for a in contact.fib_anchors)
    bad = deepcopy(result.model_dump(mode="json"))
    index = next(i for i, o in enumerate(result.observations) if o.event_id == observation.event_id)
    selected_fib = next(c for c in bad["observations"][index]["contacts"] if c["fib_anchors"])
    selected_fib["fib_anchors"][0]["confirmed_at_ms"] = observation.touch_open_ms + WEEK
    with pytest.raises(ValidationError, match="future_or_unbound_fib"):
        ResearchWeeklyContacts.model_validate(bad)


@pytest.mark.parametrize("rounding", [ROUND_DOWN, ROUND_UP])
def test_ambient_decimal_context_cannot_change_price_contacts_or_prefix(rounding):
    frame, price, history, day, daily_history, at = example()
    rows = tuple(
        b.model_copy(
            update={key: Decimal(60 + i * i % 13) for key in ("open", "high", "low", "close")}
        )
        for i, b in enumerate(daily_history.candles)
    )
    daily_history = daily_history.model_copy(update={"candles": rows})
    day = reanalyze(day, daily_history)
    expected = weekly_contacts(frame, price, history, day, daily_history, as_of=at)
    with localcontext() as context:
        context.prec, context.rounding = 6, rounding
        actual = weekly_contacts(frame, price, history, day, daily_history, as_of=at)
    assert actual == expected
