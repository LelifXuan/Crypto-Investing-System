"""Published input identity, observed geometry and explicit unknown cases."""

import hashlib
from copy import deepcopy
from datetime import timedelta

import pytest
from pydantic import ValidationError
from test_classic_geometry_contract import shape
from test_research_momentum import projection
from test_research_publication import publisher as publisher
from test_research_temporal import CLOSE, counts, publish
from test_research_workbench_api import api as api

from app.schemas.research import ResearchCandle
from app.schemas.research_classic import ResearchClassicFrame, ResearchClassicInputs
from app.schemas.research_price import ResearchPriceAnalysis
from app.services.research_classic import build_classic_inputs, classic_frame
from app.services.research_observations import ResearchObservationService
from app.services.research_price import analyze_history


def shape_projection(kind="rectangle_range", scale="1", *, length=100, timeframe="4h"):
    snap, history = projection([100] * length, timeframe=timeframe)
    source, *_ = shape(kind, scale, length=length, hours=24 if timeframe == "1d" else 4)
    bars = tuple(
        ResearchCandle(
            ts_open=old.ts_open,
            open=b.open,
            high=b.high,
            low=b.low,
            close=b.close,
            volume="100",
            quote_volume=str(b.close * 100),
            closed=True,
        )
        for old, b in zip(history.candles, source, strict=True)
    )
    history = history.model_copy(update={"candles": bars})
    analysis = ResearchPriceAnalysis.model_validate(
        analyze_history(history, now=history.received_at, formula_version="crypto-price-v2")
    )
    snap = snap.model_copy(
        update={
            "analysis": analysis,
            "snapshot_id": "research-price:"
            + hashlib.sha256(analysis.input_hash.encode()).hexdigest(),
        }
    )
    return snap, history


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
def test_shape_is_bound_to_immutable_history_and_lines_match_polygon(kind, scale):
    snapshot, history = shape_projection(kind, scale)
    before = deepcopy(history)
    result = classic_frame(snapshot, history)
    assert history == before
    assert result == classic_frame(snapshot, history)
    assert result.status == "ready", (kind, scale, result.status)
    model = result.primary
    assert model.polygon == (*model.lines[0].points, *reversed(model.lines[1].points))
    assert model.boundary_close_ms <= result.event_time_ms
    assert model.current == (model.boundary_close_ms == result.event_time_ms)
    wire = result.model_dump(mode="json")
    assert isinstance(wire["primary"]["polygon"][0]["price"], str)
    assert (
        result.snapshot_id == snapshot.snapshot_id
        and result.input_hash == snapshot.analysis.input_hash
    )


def test_fixed_180_window_does_not_change_full_source_identity():
    snap, history = shape_projection("channel", length=240)
    result = classic_frame(snap, history)
    assert result.window_bars == 180
    assert result.window_first_open_ms == history.candles[-180].ts_open
    assert result.input_hash == snap.analysis.input_hash


@pytest.mark.parametrize("mutation", ["high", "clock", "market", "source"])
def test_rejects_changed_archive_identity(mutation):
    snap, history = shape_projection()
    if mutation == "high":
        first = history.candles[0].model_copy(update={"high": history.candles[0].high + 1})
        history = history.model_copy(update={"candles": (first, *history.candles[1:])})
    elif mutation == "clock":
        history = history.model_copy(update={"candles": history.candles[1:]})
    elif mutation == "market":
        history = history.model_copy(
            update={"series": history.series.model_copy(update={"asset": "ETH"})}
        )
    else:
        history = history.model_copy(update={"source_url": "https://example.com/other"})
    with pytest.raises(ValueError, match="history_identity_invalid"):
        classic_frame(snap, history)


@pytest.mark.parametrize(
    "values,status",
    [
        ([100] * 10, "insufficient_history"),
        ([100] * 100, "no_qualified_pattern"),
        (["1e-100"] * 100, "unsupported_precision"),
        (["100000000000000.01"] * 100, "unsupported_precision"),
    ],
)
def test_missing_geometry_is_not_a_neutral_model(values, status):
    result = classic_frame(*projection(values))
    assert result.status == status and result.primary is None


def test_schema_rejects_crossed_or_different_fill_boundary_and_future_projection():
    result = classic_frame(*shape_projection())
    for mutation in ("polygon", "future", "position"):
        wire = result.model_dump(mode="json")
        if mutation == "polygon":
            wire["primary"]["polygon"][0]["price"] = "1"
        elif mutation == "future":
            wire["primary"]["boundary_close_ms"] += result.series.duration_ms
        else:
            wire["primary"]["position"] = "above"
        with pytest.raises(ValidationError):
            ResearchClassicFrame.model_validate(wire)


async def test_explicit_read_is_read_only_and_default_does_not_build_classic(publisher):
    four, _ = await publish(publisher, CLOSE)
    day, _ = await publish(publisher, CLOSE.replace(hour=0), timeframe="1d")
    service = ResearchObservationService(publisher, clock=lambda: CLOSE + timedelta(minutes=1))
    kwargs = dict(
        asset="BTC",
        product="SPOT",
        snapshot_id=four.snapshot_id,
        as_of=CLOSE + timedelta(seconds=1),
    )
    before = await counts(publisher)
    assert (await service.read(**kwargs)).classic is None
    result = await service.read(**kwargs, include_classic=True, day_snapshot_id=day.snapshot_id)
    assert result.classic.daily_status == "projected"
    assert result.classic.four_hour.snapshot_id == four.snapshot_id
    # The publisher fixture has nonzero wick ranges even with flat closes.
    assert result.classic.four_hour.status == "ready"
    assert result.classic.four_hour.primary.position == "inside"
    assert await counts(publisher) == before


async def test_unknown_and_future_daily_clocks_are_explicit(publisher):
    four, _ = await publish(publisher, CLOSE)
    history = await publisher.history(four)
    future, _ = await publish(publisher, CLOSE.replace(hour=0) + timedelta(days=1), timeframe="1d")
    cutoff = future.published_at + timedelta(seconds=1)
    result = await build_classic_inputs(
        publisher, four, history, as_of=cutoff, day_snapshot_id=future.snapshot_id
    )
    assert result.daily is None and result.daily_status == "after_four_hour_close"
    with pytest.raises(ValidationError, match="input_not_known"):
        ResearchClassicInputs(
            as_of=four.published_at - timedelta(seconds=1),
            four_hour=result.four_hour,
            daily_status="not_requested",
        )


async def test_rest_option_is_typed_and_not_enabled_by_default(api):
    client, workbench, app = api
    _, history = shape_projection()
    snap, _ = await publish(
        workbench.publications,
        history.received_at - timedelta(seconds=1),
        seen=history.received_at,
        bars=history.candles,
    )
    params = dict(
        product="SPOT",
        snapshot_id=snap.snapshot_id,
        as_of=(history.received_at + timedelta(seconds=1)).isoformat(),
    )
    before = await counts(workbench.publications)
    default = await client.get("/api/v1/research/observations/BTC", params=params)
    assert default.status_code == 200 and default.json()["classic"] is None
    response = await client.get(
        "/api/v1/research/observations/BTC", params={**params, "include_classic": True}
    )
    assert response.status_code == 200, response.text
    result = response.json()["classic"]
    assert result["four_hour"]["status"] == "ready"
    assert isinstance(result["four_hour"]["primary"]["polygon"][0]["price"], str)
    assert await counts(workbench.publications) == before
    parameter = next(
        p
        for p in app.openapi()["paths"]["/api/v1/research/observations/{asset}"]["get"][
            "parameters"
        ]
        if p["name"] == "include_classic"
    )
    assert parameter["schema"]["default"] is False
