"""Published observation clocks and boundaries of the derived replay."""

import pytest

from app.api.v1.endpoints import trading_workspace as endpoint
from app.services.trading_workspace.judgment_history import event_timing, judgment_observation


def day(n):
    return f"2026-08-{n:02d}T00:00:00Z"


@pytest.mark.parametrize(
    ("published", "expected"),
    [
        (day(3), "before_publication"),
        (day(2), "before_publication"),
        ("2026-08-01T08:00:01+08:00", "overlaps_publication"),
        (day(1), "after_publication"),
        ("2026-08-01", "unknown"),
        (None, "unknown"),
    ],
)
def test_event_boundaries(published, expected):
    assert event_timing(published, day(1), day(2)) == expected


def event(kind, n, jid="this"):
    return dict(judgment_id=jid, kind=kind, bar_open_at=day(n), bar_close_at=day(n + 1))


def observe(events, terminal, published=day(1)):
    row = dict(status="terminal" if terminal else "idle", terminal_kind=terminal, phase="triggered")
    facts = dict(
        availability="ready",
        tracking={"this": row},
        events=[event("triggered", 1, "prior"), *events],
    )
    return judgment_observation(dict(judgment_id="this", published_at=published), facts)


def test_event_clocks_are_not_worker_write_times_or_fills():
    events = [event("triggered", 2), event("stop_hit", 4)]
    result = observe(events, "stop_hit")
    assert result.metrics_status == "no_execution_model"
    assert result.trigger_close_at == day(3)
    assert result.terminal_close_at == day(5)
    assert result.minutes_until_trigger_close == 2880
    assert result.minutes_between_closes == 2880
    assert not {"mfe_r", "mae_r", "net_r"} & result.model_dump().keys()
    for stamp in [day(3), "2026-08-02T00:00:01Z"]:
        result = observe(events, "stop_hit", stamp)
        assert result.metrics_status == "publication_uncertain"
        assert result.minutes_until_trigger_close is result.minutes_between_closes is None
    assert observe(events[:1], None).metrics_status == "open"
    assert observe(events[1:], "stop_hit").metrics_status == "incomplete_events"
    assert observe(events, "target_hit").metrics_status == "incomplete_events"
    assert (
        observe([event("triggered", 3), event("stop_hit", 2)], "stop_hit").metrics_status
        == "incomplete_events"
    )
    assert (
        observe([event("expired_no_trigger", 2)], "expired_no_trigger").metrics_status
        == "untriggered"
    )
    assert observe([event("path_ambiguous", 1)], "path_ambiguous").metrics_status == "ambiguous"
    assert (
        observe(
            [event("triggered", 1), event("observation_exhausted", 2)], "observation_exhausted"
        ).metrics_status
        == "window_ended"
    )


def bar(n, **changes):
    return {
        **dict(
            ts_open=day(n), created_at=day(n + 1), source="gate", high="105", low="100", close="101"
        ),
        **changes,
    }


async def replay(monkeypatch, rows):
    async def load(*args):
        return rows

    monkeypatch.setattr(endpoint, "_load_candles", load)
    row = dict(
        as_of=day(1),
        direction="long",
        trigger_json='{"entry_zone_low":"100","entry_zone_high":"103","target":"110"}',
        invalidation_json='{"protective_stop":"95"}',
    )
    return await endpoint._judgment_evolution(
        None, instrument_id="btc-usdt-perp", horizon="daily", judgments=[row]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rows", "reason", "count"),
    [
        ([bar(2)], "coverage_gap", 0),
        ([bar(1), bar(3)], "coverage_gap", 1),
        ([bar(1), bar(2, source="other")], "source_mismatch", 1),
        ([bar(1, created_at=day(1))], "unconfirmed_bar", 0),
        ([bar(1, created_at="2999-01-01T00:00:00Z")], "unconfirmed_bar", 0),
        ([bar(1, close=None)], "invalid_bar", 0),
        ([bar(1, close="94")], "invalid_bar", 0),
        ([bar(1, ts_open=None)], "unknown_clock", 0),
        ([], "unknown_no_bars", 0),
    ],
)
async def test_replay_stops_before_gap(monkeypatch, rows, reason, count):
    if rows:
        rows.append(bar(4, high="112"))
    result = await replay(monkeypatch, rows)
    assert result["status"] == reason
    assert result["bars_checked"] == count
    assert result["derived_only"]
    assert not result.get("ever_target_reached")


@pytest.mark.asyncio
async def test_confirmed_ambiguity_is_terminal_even_if_later_gap(monkeypatch):
    result = await replay(
        monkeypatch,
        [
            bar(1, created_at=day(1), closed_confirmed_at=day(2)),
            bar(2, high="112", low="93"),
            bar(5),
        ],
    )
    assert result["status"] == "evolving"
    assert result["kinds"] == ["triggered", "path_ambiguous"]
    assert not result["ever_target_reached"]
