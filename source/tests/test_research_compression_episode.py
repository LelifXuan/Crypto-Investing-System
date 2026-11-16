"""Frozen-boundary counterexamples, real clocks, failures, gaps and unknown order."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError
from test_research_compression import bind, case

from app.schemas.research import ResearchCandle
from app.schemas.research_compression_episode import (
    CompressionEpisodeEvolution,
    CompressionEpisodeTerms,
    CompressionEpisodeWrite,
    ResearchCompressionEpisode,
    activation_open,
)
from app.services.research_compression import compression_frame
from app.services.research_compression_episode import evolve_episode, freeze_episode

D = Decimal
UTC = timezone.utc


def formation_case(*, timeframe="1d", product="SPOT", asset="BTC", expiry=12, confirm=2):
    steps = 6 if timeframe == "4h" else 1
    values = [90 if i % 2 else 130 for i in range(366 * steps + 20)]
    values += [D("110") + D(i % 2) / 10 for i in range(14 * steps + 20)]
    snapshot, history = case(values, timeframe=timeframe, product=product, asset=asset)
    request = CompressionEpisodeWrite(
        asset=asset,
        product=product,
        timeframe=timeframe,
        snapshot_id=snapshot.snapshot_id,
        as_of=snapshot.published_at,
        terms=CompressionEpisodeTerms(expiry_bars=expiry, confirmation_closes=confirm),
    )
    frame = compression_frame(snapshot, history, as_of=request.as_of)
    episode = freeze_episode(
        frame,
        request,
        tenant_id="local",
        actor_id="observer",
        recorded_at=snapshot.published_at + timedelta(minutes=1),
    )
    assert episode.lower == 110 and episode.upper == D("110.1")
    return episode, snapshot, history


def follow(episode, history, prices, *, ignored_close="110.1"):
    rows = list(history.candles)
    duration = history.series.duration_ms
    open_ms = rows[-1].ts_open + duration

    def add(stamp, spec):
        spec = dict(spec) if isinstance(spec, dict) else dict(close=spec)
        close = D(str(spec["close"]))
        return ResearchCandle(
            ts_open=stamp,
            open=spec.get("open", close),
            high=spec.get("high", close),
            low=spec.get("low", close),
            close=close,
            volume="2",
            quote_volume=str(close * 2),
            closed=True,
        )

    while open_ms < episode.activation_open_ms:
        rows.append(add(open_ms, ignored_close))
        open_ms += duration
    for value in prices:
        rows.append(add(open_ms, value))
        open_ms += duration
    at = datetime.fromtimestamp(open_ms // 1000, UTC) + timedelta(seconds=1)
    current = history.model_copy(update=dict(candles=tuple(rows), received_at=at))
    return bind(current), current


def replay(episode, original, history, prices, *, ignored_close="110.1", as_of=None):
    current, source = follow(episode, history, prices, ignored_close=ignored_close)
    out = evolve_episode(
        episode,
        original,
        history,
        current,
        source,
        as_of=as_of or max(source.received_at, episode.recorded_at),
    )
    return out, current, source


def test_break_confirmation_retest_return_and_opposite_attempt_keep_original_box():
    e, s, h = formation_case()
    out, current, source = replay(
        e,
        s,
        h,
        [
            "111",
            "112",
            dict(close="111", low="110.1", high="112"),
            "110.1",
            "109",
            "108",
        ],
        ignored_close="900",
    )
    rows = out.observations
    assert len(rows) == 6 and out.status == "ready"
    assert [r.state for r in rows] == [
        "outside_candidate",
        "outside_confirmed",
        "outside_confirmed",
        "inside",
        "outside_candidate",
        "outside_confirmed",
    ]
    assert "closed_breakout" in rows[0].markers and "outside_confirmed" not in rows[0].markers
    assert "outside_confirmed" in rows[1].markers and "retest_held" not in rows[1].markers
    assert "retest_held" in rows[2].markers and "returned_to_box" in rows[3].markers
    assert rows[3].previous_side == "upper" and rows[3].side is None
    assert rows[4].attempt == 2 and rows[4].side == "lower"
    assert out.episode == e and out.episode.upper == D("110.1")
    # The rolled current observation box contains 900, but its re-estimation
    # cannot move this recorded hypothesis or turn the 111 close into "inside".
    fresh = compression_frame(current, source, as_of=source.received_at)
    assert fresh.high == 900 and fresh.high != e.upper
    assert out.knowledge_basis == "observed_box_with_archive_price_replay"
    assert out.intrabar_order == "unknown_no_trade_execution_inference"


def test_both_wicks_opposite_gap_confirmation_and_expiry_preserve_all_six_marks():
    e, s, h = formation_case(expiry=2, confirm=1)
    out, _, _ = replay(e, s, h, ["112", dict(close="109", high="115", low="105")])
    assert out.time_status == "expired" and len(out.observations) == 2
    last = out.observations[-1]
    assert set(last.markers) == {
        "upper_test",
        "lower_test",
        "opposite_close",
        "closed_breakout",
        "outside_confirmed",
        "window_expired",
    }
    assert "returned_to_box" not in last.markers and last.side == "lower" and last.attempt == 2


def test_confirmation_requires_consecutive_closes_not_total_outside_bars():
    e, s, h = formation_case()
    out, _, _ = replay(e, s, h, ["111", "110", "112", "113"])
    assert [r.outside_closes for r in out.observations] == [1, 0, 1, 2]
    assert out.observations[2].state == "outside_candidate"
    assert out.observations[3].state == "outside_confirmed"


@pytest.mark.parametrize("timeframe", ["4h", "1d"])
def test_microsecond_record_clock_excludes_pre_record_bar(timeframe):
    duration = (4 if timeframe == "4h" else 24) * 3600000
    boundary = datetime(2026, 10, 22, tzinfo=UTC)
    assert activation_open(boundary, duration) == int(boundary.timestamp()) * 1000
    assert (
        activation_open(boundary + timedelta(microseconds=1), duration)
        == int(boundary.timestamp()) * 1000 + duration
    )
    e, s, h = formation_case(timeframe=timeframe)
    out, _, _ = replay(e, s, h, ["110"], ignored_close="10000")
    assert len(out.observations) == 1 and out.observations[0].open_ms == e.activation_open_ms
    assert out.observations[0].markers == ("lower_test",) and out.observed_state == "inside"


def test_initial_wait_expiry_with_missing_prices_and_partial_coverage_are_separate():
    e, s, h = formation_case(expiry=6)
    waiting = evolve_episode(e, s, h, s, h, as_of=e.recorded_at)
    assert waiting.status == "awaiting_prices" and waiting.observed_state is None
    out, current, source = replay(e, s, h, ["111", "112"])
    later = evolve_episode(e, s, h, current, source, as_of=source.received_at + timedelta(days=20))
    assert later.status == "partial_coverage" and later.time_status == "expired"
    assert later.observed_state == "outside_confirmed" and len(later.observations) == 2
    assert all("window_expired" not in r.markers for r in later.observations)
    missing = evolve_episode(e, s, h, s, h, as_of=e.recorded_at + timedelta(days=20))
    assert missing.status == "coverage_missing" and missing.observed_state is None


def test_price_actions_after_expiry_do_not_repaint_earlier_path():
    e, s, h = formation_case(expiry=3)
    first, _, _ = replay(e, s, h, ["111", "112", "110"])
    later, _, _ = replay(e, s, h, ["111", "112", "110", "1", "5000"])
    assert later.observations == first.observations
    assert len(later.observations) == 3 and later.time_status == "expired"


@pytest.mark.parametrize("fault", ["volume", "high", "quote_volume"])
def test_overlapping_revisions_are_not_new_breakouts(fault):
    e, s, h = formation_case()
    out, current, source = replay(e, s, h, ["111", "112"])
    rows = list(source.candles)
    r = rows[10]
    rows[10] = r.model_copy(update={fault: getattr(r, fault) + 1})
    revised = source.model_copy(update={"candles": tuple(rows)})
    result = evolve_episode(e, s, h, bind(revised), revised, as_of=revised.received_at)
    assert result.status == "input_revised" and result.revised_bars == 1
    assert result.observations == () and result.observed_state is None and result.episode == e


def test_shifted_prefix_keeps_box_but_missing_formation_window_blocks_claims():
    e, s, h = formation_case()
    out, _, source = replay(e, s, h, ["111", "112"])
    shifted = source.model_copy(update={"candles": source.candles[2:]})
    result = evolve_episode(e, s, h, bind(shifted), shifted, as_of=shifted.received_at)
    assert result.basis_changed and result.observations == out.observations
    missing = source.model_copy(update={"candles": source.candles[-3:]})
    blocked = evolve_episode(e, s, h, bind(missing), missing, as_of=missing.received_at)
    assert blocked.status == "coverage_missing" and not blocked.observations


def test_wrong_market_future_knowledge_and_typed_but_altered_formation_rejected():
    e, s, h = formation_case()
    _, current, source = replay(e, s, h, ["111"])
    with pytest.raises(ValueError):
        evolve_episode(e, s, h, current, source, as_of=source.received_at - timedelta(seconds=2))
    other, raw = case([100] * 420, asset="ETH")
    with pytest.raises(ValueError, match="scope_mismatch"):
        evolve_episode(e, s, h, other, raw, as_of=source.received_at)
    features = list(e.formation.features)
    features[1] = features[1].model_copy(update={"value": features[1].value + 1})
    changed = e.model_copy(
        update={"formation": e.formation.model_copy(update={"features": tuple(features)})}
    )
    with pytest.raises(ValueError, match="formation_changed"):
        evolve_episode(changed, s, h, current, source, as_of=source.received_at)


@pytest.mark.parametrize(
    "fault", ["bounds", "activation", "expiry", "identity", "clock", "permission"]
)
def test_stored_fact_cannot_move_its_original_bounds_or_clock(fault):
    e, _, _ = formation_case()
    raw = e.model_dump(mode="json")
    if fault == "bounds":
        raw["upper"] = "111"
    elif fault == "activation":
        raw["activation_open_ms"] += 1
    elif fault == "expiry":
        raw["expiry_close_ms"] += 1
    elif fault == "identity":
        raw["episode_id"] = "research-compression-episode:" + "f" * 64
    elif fault == "clock":
        raw["recorded_at"] = e.request.as_of.replace(year=2023).isoformat()
    else:
        raw["entry_permission"] = "ALLOW"
    with pytest.raises(ValidationError):
        ResearchCompressionEpisode.model_validate(raw)


@pytest.mark.parametrize("fault", ["markers", "continuity", "state", "future", "coverage"])
def test_projection_contract_rejects_fake_coverage_or_execution_order(fault):
    e, s, h = formation_case()
    out, _, _ = replay(e, s, h, ["111", "112"])
    raw = out.model_dump(mode="json")
    if fault == "markers":
        raw["observations"][0]["markers"] = ["upper_test", "upper_test"]
    elif fault == "continuity":
        raw["observations"][0]["open_ms"] += 1
    elif fault == "state":
        raw["observations"][0]["state"] = "outside_confirmed"
    elif fault == "future":
        raw["observed_through_close_ms"] += h.series.duration_ms
    else:
        raw["required_through_close_ms"] += h.series.duration_ms
    with pytest.raises(ValidationError):
        CompressionEpisodeEvolution.model_validate(raw)


def test_unqualified_or_degenerate_formation_is_not_promoted():
    e, _, _ = formation_case()
    snapshot, history = case([100] * 420)
    frame = compression_frame(snapshot, history, as_of=snapshot.published_at)
    request = e.request.model_copy(
        update={"snapshot_id": snapshot.snapshot_id, "as_of": snapshot.published_at}
    )
    with pytest.raises(ValueError, match="not_eligible"):
        freeze_episode(
            frame,
            request,
            tenant_id="local",
            actor_id="observer",
            recorded_at=snapshot.published_at,
        )
    snapshot, history = case([100 + i % 2 * 20 for i in range(390)] + [110] * 30)
    frame = compression_frame(snapshot, history, as_of=snapshot.published_at)
    request = request.model_copy(
        update={"snapshot_id": snapshot.snapshot_id, "as_of": snapshot.published_at}
    )
    with pytest.raises(ValueError, match="degenerate_box"):
        freeze_episode(
            frame,
            request,
            tenant_id="local",
            actor_id="observer",
            recorded_at=snapshot.published_at,
        )
    for terms in (
        {"expiry_bars": True},
        {"expiry_bars": 121},
        {"confirmation_closes": 0},
        {"window_days": 14.0},
    ):
        with pytest.raises(ValidationError):
            CompressionEpisodeTerms(**terms)
