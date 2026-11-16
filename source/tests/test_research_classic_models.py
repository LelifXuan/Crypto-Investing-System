"""Actual fit anchors, known-time REST and finite model-change counterexamples."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError
from test_research_classic import shape_projection
from test_research_momentum import projection
from test_research_publication import publisher as publisher
from test_research_temporal import counts, publish
from test_research_workbench_api import api as api

from app.schemas.research import ResearchSeries
from app.schemas.research_classic import ResearchClassicFrame
from app.schemas.research_classic_models import (
    ClassicFitAnchor,
    ClassicFitBasis,
    ClassicModelChange,
    ResearchClassicModelFrame,
    basis_ids,
    boundary_equations,
    model_digest,
)
from app.services.research_classic import classic_frame
from app.services.research_classic_model_changes import compare_classic_models
from app.services.research_classic_models import (
    ClassicModelError,
    ResearchClassicModelService,
    classic_model_frame,
)


@pytest.mark.parametrize("scale", ["0.000001", "1", "1000"])
@pytest.mark.parametrize(
    "kind",
    [
        "rectangle_range",
        "channel",
        "ascending_triangle",
        "descending_triangle",
        "symmetrical_triangle",
        "rising_wedge",
        "falling_wedge",
    ],
)
def test_actual_detector_points_bound_to_original_decimal_bars(kind, scale):
    snapshot, history = shape_projection(kind, scale)
    before = deepcopy(history)
    frame = classic_model_frame(snapshot, history)
    assert history == before
    assert frame.classic == classic_frame(snapshot, history)
    assert frame.status == "ready", frame.status
    assert frame == classic_model_frame(snapshot, history)
    originals = {b.ts_open: b for b in history.candles}
    assert all(p.price == getattr(originals[p.open_ms], p.kind) for p in frame.basis.anchors)
    assert {p.kind for p in frame.basis.anchors} == {"high", "low"}
    assert len(frame.samples) == frame.classic.window_bars
    assert isinstance(frame.model_dump(mode="json")["basis"]["anchors"][0]["price"], str)
    # Provenance is additional; it cannot rewrite the accepted classic wire.
    assert frame.classic.model_dump(mode="json") == classic_frame(snapshot, history).model_dump(
        mode="json"
    )


def synthetic_frame(
    *, count=40, first=0, close="105", upper="110", low_anchor=9, revision=False, ended=False
):
    """Explicit unit fixture; no synthetic frame is ever a production seed."""
    series = ResearchSeries(asset="BTC", timeframe="4h")
    duration = series.duration_ms
    start = 1704067200000  # UTC-aligned 2024-01-01.
    event = start + (first + count) * duration

    def open_at(index):
        return start + index * duration

    end = first + count - (2 if ended else 1)
    close_at = Decimal("105") if ended else Decimal(close)
    position = (
        "above"
        if close_at > Decimal(upper)
        else "inside"
        if close_at > 100
        else "below"
        if close_at < 100
        else "at_lower"
    )
    if close_at == Decimal(upper):
        position = "at_upper"
    top = [{"open_ms": open_at(first), "price": upper}, {"open_ms": open_at(end), "price": upper}]
    bottom = [
        {"open_ms": open_at(first), "price": "100"},
        {"open_ms": open_at(end), "price": "100"},
    ]
    frame = ResearchClassicFrame(
        snapshot_id="research-price:"
        + model_digest([first, count, close, upper, low_anchor, revision]),
        input_hash="b" * 64,
        series=series,
        source_available_at=datetime.fromtimestamp(event / 1000, timezone.utc)
        + timedelta(seconds=1),
        source_published_at=datetime.fromtimestamp(event / 1000, timezone.utc)
        + timedelta(seconds=2),
        event_time_ms=event,
        window_first_open_ms=open_at(first),
        window_bars=count,
        window_input_hash="c" * 64,
        status="ready",
        primary=dict(
            pattern="rectangle_range",
            label="矩形整理",
            phase="forming",
            direction="horizontal",
            lines=[dict(role="upper", points=top), dict(role="lower", points=bottom)],
            polygon=[top[0], top[1], bottom[1], bottom[0]],
            boundary_close_ms=open_at(end + 1),
            boundary_close=close_at,
            current=not ended,
            position=position,
        ),
    )
    anchors = tuple(
        sorted(
            [
                ClassicFitAnchor(open_ms=open_at(5), kind="high", price="110"),
                ClassicFitAnchor(open_ms=open_at(low_anchor), kind="low", price="100"),
                ClassicFitAnchor(open_ms=open_at(15), kind="high", price="110"),
                ClassicFitAnchor(open_ms=open_at(19), kind="low", price="100"),
            ],
            key=lambda p: (p.open_ms, p.kind),
        )
    )
    equations = boundary_equations(frame, anchors)
    identity, fit = basis_ids(frame, "rectangle", anchors, equations)
    return ResearchClassicModelFrame(
        classic=frame,
        history_document="d" * 64,
        last_close=close,
        samples=[
            dict(
                open_ms=open_at(i),
                ohlc_hash=model_digest([i, "revised" if revision and i == 10 else "price"]),
            )
            for i in range(first, first + count)
        ],
        status="ready",
        basis=ClassicFitBasis(
            family="rectangle", anchors=anchors, equations=equations, model_id=identity, fit_id=fit
        ),
    )


@pytest.mark.parametrize(
    "close,event",
    [
        ("111", "crossed_above"),
        ("99", "crossed_below"),
        ("105", "inside_held"),
        ("110", "touched_upper"),
        ("100", "touched_lower"),
    ],
)
def test_same_anchors_advance_and_price_events_use_previous_frozen_lines(close, event):
    previous, current = synthetic_frame(), synthetic_frame(count=41, close=close)
    assert previous.basis.model_id == current.basis.model_id
    assert previous.basis.fit_id == current.basis.fit_id
    result = compare_classic_models(previous, current)
    assert result.kind == "same_model_advanced" and result.price_event == event
    assert previous.classic.primary.lines != current.classic.primary.lines


@pytest.mark.parametrize(
    "prior,close,event",
    [
        ("111", "112", "held_above"),
        ("99", "98", "held_below"),
        ("111", "105", "returned_inside"),
        ("110", "111", "crossed_above"),
        ("100", "99", "crossed_below"),
    ],
)
def test_boundary_touch_then_cross_and_return_are_not_lost(prior, close, event):
    result = compare_classic_models(
        synthetic_frame(close=prior), synthetic_frame(count=41, close=close)
    )
    assert result.price_event == event


@pytest.mark.parametrize(
    "options,kind",
    [
        ({"count": 41, "low_anchor": 10}, "model_reselected"),
        ({"first": 1, "low_anchor": 10}, "rolling_reselection"),
        ({"count": 41, "revision": True}, "input_revised"),
        ({"count": 42}, "nonadjacent"),
        ({}, "same_close"),
        ({"count": 41, "ended": True}, "model_ended"),
    ],
)
def test_revisions_reselection_and_missing_bars_never_become_price_events(options, kind):
    result = compare_classic_models(synthetic_frame(), synthetic_frame(**options))
    assert result.kind == kind and result.price_event == "none"


@pytest.mark.parametrize(
    "close,event", [("109.5", "inside_held"), ("111", "crossed_above"), ("99", "crossed_below")]
)
def test_refit_does_not_hide_real_price_movement_or_manufacture_a_cross(close, event):
    result = compare_classic_models(
        synthetic_frame(), synthetic_frame(count=41, upper="109", close=close)
    )
    assert result.kind == "same_model_refit"
    assert result.price_basis == "previous_frozen_model"
    assert result.price_event == event


def test_same_anchor_rolling_and_input_scope_checks():
    old, current = synthetic_frame(), synthetic_frame(first=1)
    assert compare_classic_models(old, current).kind == "same_model_advanced"
    other = current.model_copy(
        update={
            "classic": current.classic.model_copy(
                update={"series": ResearchSeries(asset="ETH", timeframe="4h")}
            )
        }
    )
    assert compare_classic_models(old, other).kind == "scope_changed"
    changed = current.model_copy(
        update={"classic": current.classic.model_copy(update={"detector_version": "new-method"})}
    )
    assert compare_classic_models(old, changed).kind == "method_changed"
    assert compare_classic_models(None, current).kind == "not_compared"
    with pytest.raises(ValidationError, match="uncomparable_event"):
        ClassicModelChange(kind="same_model_refit", price_event="crossed_above", summary="bad")


def test_explicit_unknown_and_bad_hashes_do_not_create_neutral_models():
    frame = classic_model_frame(*projection([100] * 10))
    assert frame.status == "frame_unavailable" and frame.basis is None
    assert compare_classic_models(frame, frame).kind == "same_close"
    ready = synthetic_frame()
    for field in ("model_id", "fit_id"):
        payload = ready.model_dump(mode="json")
        payload["basis"][field] = "f" * 64
        with pytest.raises(ValidationError, match="fit_identity_invalid"):
            ResearchClassicModelFrame.model_validate(payload)


def test_duplicate_geometric_candidates_cannot_choose_arbitrary_fit_anchors(monkeypatch):
    import app.services.research_classic_models as module

    original = module.detect_classic_patterns

    def duplicated(*args, **kwargs):
        values = original(*args, **kwargs)
        return [*values, *values]

    monkeypatch.setattr(module, "detect_classic_patterns", duplicated)
    result = module.classic_model_frame(*shape_projection())
    assert result.status == "no_unique_fit" and result.basis is None


async def test_known_time_service_is_read_only_and_rejects_scope_and_future(publisher):
    _, history = shape_projection()
    snapshot, _ = await publish(
        publisher,
        history.received_at - timedelta(seconds=1),
        seen=history.received_at,
        bars=history.candles,
    )
    service = ResearchClassicModelService(
        publisher, clock=lambda: history.received_at + timedelta(days=1)
    )
    args = dict(
        asset="BTC",
        product="SPOT",
        timeframe="4h",
        snapshot_id=snapshot.snapshot_id,
        as_of=history.received_at + timedelta(seconds=1),
    )
    before = await counts(publisher)
    result = await service.read(**args)
    assert result.current.status == "ready" and result.change.kind == "not_compared"
    assert await counts(publisher) == before
    for changes, code in [
        ({"asset": "ETH"}, "scope_mismatch"),
        ({"timeframe": "1d"}, "scope_mismatch"),
        ({"as_of": history.received_at - timedelta(seconds=1)}, "snapshot_not_known"),
        ({"as_of": history.received_at + timedelta(days=2)}, "future_cutoff"),
        ({"as_of": history.received_at.replace(tzinfo=None)}, "aware_cutoff_required"),
        ({"previous_as_of": history.received_at}, "previous_id_required"),
        (
            {
                "previous_snapshot_id": snapshot.snapshot_id,
                "previous_as_of": history.received_at + timedelta(days=1),
            },
            "previous_cutoff_invalid",
        ),
    ]:
        with pytest.raises(ClassicModelError, match=code):
            await service.read(**{**args, **changes})
    assert await counts(publisher) == before


def test_late_old_publication_and_missing_fit_do_not_create_historical_price_events():
    previous, current = synthetic_frame(), synthetic_frame(count=41, close="111")
    late = previous.model_copy(
        update={
            "classic": previous.classic.model_copy(
                update={
                    "source_published_at": current.classic.source_available_at,
                }
            )
        }
    )
    assert compare_classic_models(late, current).kind == "late_knowledge"
    unavailable = current.model_copy(update={"status": "unsupported_anchor", "basis": None})
    result = compare_classic_models(previous, unavailable)
    assert result.kind == "coverage_changed" and result.price_event == "none"


def test_same_close_refitting_and_reselection_are_metadata_changes_only():
    previous = synthetic_frame()
    refit = compare_classic_models(previous, synthetic_frame(upper="109", close="109.5"))
    selected = compare_classic_models(previous, synthetic_frame(low_anchor=10))
    assert refit.kind == "same_model_refit" and refit.price_event == "none"
    assert selected.kind == "model_reselected" and selected.price_event == "none"


async def test_two_independent_archives_compare_at_their_known_cutoffs(publisher):
    _, history = shape_projection()
    duration = history.series.duration_ms
    old_close = datetime.fromtimestamp(
        history.candles[-1].ts_open // 1000, timezone.utc
    ) + timedelta(milliseconds=duration)
    previous, _ = await publish(
        publisher, old_close, seen=old_close + timedelta(seconds=1), bars=history.candles
    )
    new_close = old_close + timedelta(milliseconds=duration)
    new_bar = history.candles[-1].model_copy(
        update={"ts_open": history.candles[-1].ts_open + duration}
    )
    current, _ = await publish(
        publisher,
        new_close,
        seen=new_close + timedelta(seconds=1),
        bars=(*history.candles, new_bar),
        parent=previous.snapshot_id,
    )
    service = ResearchClassicModelService(publisher, clock=lambda: new_close + timedelta(days=1))
    before = await counts(publisher)
    result = await service.read(
        asset="BTC",
        product="SPOT",
        timeframe="4h",
        snapshot_id=current.snapshot_id,
        previous_snapshot_id=previous.snapshot_id,
        as_of=new_close + timedelta(seconds=2),
    )
    assert result.previous_as_of == new_close - timedelta(milliseconds=1)
    assert result.current.classic.snapshot_id == current.snapshot_id
    assert result.previous.classic.snapshot_id == previous.snapshot_id
    assert result.previous == classic_model_frame(previous, await publisher.history(previous))
    assert result.current == classic_model_frame(current, await publisher.history(current))
    assert result.change.kind in {
        "same_model_advanced",
        "same_model_refit",
        "model_reselected",
        "coverage_changed",
        "model_ended",
    }
    assert await counts(publisher) == before


async def test_rest_and_openapi_expose_immutable_fit_inputs_without_default_page_changes(api):
    client, workbench, app = api
    _, history = shape_projection()
    snapshot, _ = await publish(
        workbench.publications,
        history.received_at - timedelta(seconds=1),
        seen=history.received_at,
        bars=history.candles,
    )
    before = await counts(workbench.publications)
    response = await client.get(
        "/api/v1/research/classic-models/BTC",
        params={
            "product": "SPOT",
            "timeframe": "4h",
            "snapshot_id": snapshot.snapshot_id,
            "as_of": (history.received_at + timedelta(seconds=1)).isoformat(),
        },
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["current"]["status"] == "ready"
    assert data["change"]["kind"] == "not_compared"
    assert data["current"]["classic"]["snapshot_id"] == snapshot.snapshot_id
    assert isinstance(data["current"]["basis"]["anchors"][0]["price"], str)
    assert await counts(workbench.publications) == before
    assert "/api/v1/research/classic-models/{asset}" in app.openapi()["paths"]
