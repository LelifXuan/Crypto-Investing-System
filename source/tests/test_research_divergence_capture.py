"""Independent UI/server semantics, immutable capture and actual full-origin traces."""

import json
import subprocess
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
from itertools import product
from uuid import uuid4

import pytest
from test_research_divergence import history_case
from test_research_dynamic_horizons import dynamic_request
from test_research_publication import publisher as publisher
from test_research_readings import reading_output
from test_research_temporal import CLOSE, counts, publish

from app.schemas.research_divergence import ResearchDivergenceFrame
from app.schemas.research_divergence_reading import ResearchDivergenceReading
from app.schemas.research_reading import ReadingCaptureRequest
from app.services.research_divergence import divergence_frame, divergence_trace
from app.services.research_divergence_capture import _describe, divergence_reading
from app.services.research_divergence_reader import ResearchDivergenceService
from app.services.research_observations import ResearchObservationService
from app.services.research_reading_inputs import ReadingError
from app.services.research_reading_rules import (
    RULE_ROOT,
    content_hash,
    current_rules,
    rule_files,
    validate_rules,
)
from app.services.research_readings import ReadingService
from app.services.research_technical import trend_systems


async def divergent_request(publisher, *, mirror=False, count=104, last=None):
    original, at = await dynamic_request(publisher)
    state = deepcopy(original.inputs)
    _, history = history_case(n=count, mirror=mirror, touch=not mirror)
    duration = history.series.duration_ms
    shift = int(CLOSE.timestamp() * 1000) - history.candles[-1].ts_open - duration
    bars = tuple(b.model_copy(update={"ts_open": b.ts_open + shift}) for b in history.candles)
    if last is not None:
        value = Decimal(last)
        bars = (
            *bars[:-1],
            bars[-1].model_copy(update={k: value for k in ("open", "high", "low", "close")}),
        )
    snapshot, _ = await publish(publisher, CLOSE, seen=at, bars=bars)
    view = next(v for v in state["data"]["prices"] if v["series"]["timeframe"] == "4h")
    view.update(
        snapshot=snapshot.model_dump(mode="json"),
        trend_systems=trend_systems(snapshot.analysis).model_dump(mode="json"),
    )
    daily = state["data"]["prices"][0]["snapshot"]["snapshot_id"]
    state["observations"] = (
        await ResearchObservationService(publisher, clock=lambda: at).read(
            asset="BTC",
            product="SPOT",
            snapshot_id=snapshot.snapshot_id,
            as_of=at,
            day_snapshot_id=daily,
            include_horizons=True,
        )
    ).model_dump(mode="json")
    context = await ResearchDivergenceService(publisher, clock=lambda: at).read(
        asset="BTC",
        product="SPOT",
        as_of=at,
        four_hour_snapshot_id=snapshot.snapshot_id,
        day_snapshot_id=daily,
    )
    state["divergences"] = {"current": context.model_dump(mode="json")}
    state["divergenceErrors"] = {"current": False}
    return ReadingCaptureRequest(
        request_id=uuid4(),
        rule_digest=current_rules().rule_digest,
        inputs=state,
        output=reading_output(state),
    ), at


@pytest.mark.parametrize("mirror", [False, True])
async def test_independent_semantics_capture_and_full_origin_trace(publisher, mirror):
    request, at = await divergent_request(publisher, mirror=mirror)
    expected = divergence_reading(request.inputs, request.output["horizonContext"])
    assert ResearchDivergenceReading.model_validate(request.output["divergenceContext"]) == expected
    row = expected.fourHour
    assert row.eventId and row.side == ("short" if mirror else "long")
    assert row.validation and row.invalidation and len(row.features) >= 2
    source = request.inputs["divergences"]["current"]["four_hour"]
    snapshot = await publisher.snapshot(source["snapshot_id"], as_of=at)
    trace = divergence_trace(snapshot, await publisher.history(snapshot), limit=120)
    event = next(e for e in source["events"] if e["event_id"] == row.eventId)
    for name, key in (("macd_dif", "dif"), ("macd_histogram", "histogram"), ("rsi14", "rsi")):
        metric = next(m for m in event["metrics"] if m["name"] == name)
        for point, field in ((event["first"], "first"), (event["second"], "second")):
            value = next(p for p in trace.points if p.open_ms == point["open_ms"])
            assert str(getattr(value, key)) == metric[field]
    assert (
        trace.points
        == divergence_trace(snapshot, await publisher.history(snapshot), limit=480).points
    )
    service = ReadingService(publisher, clock=lambda: at + timedelta(minutes=1))
    receipt = await service.capture(request, tenant_id="local", actor_id="qa")
    detail = await service.get(receipt.reading_id, "local")
    assert (
        receipt.reader_version == "research-reading-v27" and len(detail.artifact.rules.files) == 33
    )
    assert detail.artifact.request == request and reading_output(request.inputs) == request.output


@pytest.mark.parametrize(
    "fault", ["metric", "clock", "scope", "output", "reason", "flag", "source", "limit", "holding"]
)
async def test_tampered_inputs_and_text_never_append(publisher, fault):
    request, at = await divergent_request(publisher)
    value = request.model_dump(mode="json")
    context = value["inputs"]["divergences"]["current"]
    if fault == "metric":
        context["four_hour"]["events"][-1]["metrics"][0]["first"] = "999"
    elif fault == "clock":
        context["as_of"] = (at + timedelta(microseconds=1)).isoformat()
    elif fault == "scope":
        context["asset"] = "ETH"
    elif fault == "limit":
        context["four_hour"]["limit"] = 11
    elif fault == "source":
        context["four_hour"]["input_hash"] = "f" * 64
    elif fault == "output":
        value["output"]["divergenceContext"]["focus"] = "已经反转"
    elif fault == "holding":
        value["output"]["divergenceContext"]["fourHour"]["holding"] = 1
    elif fault == "reason":
        next(r for r in value["output"]["reasons"] if r["id"] == "divergence")["text"] = "已经反转"
    else:
        value["inputs"]["divergenceErrors"]["current"] = 0
    before = await counts(publisher)
    with pytest.raises(ReadingError, match="divergence"):
        await ReadingService(publisher, clock=lambda: at + timedelta(minutes=1)).capture(
            ReadingCaptureRequest.model_validate(value), tenant_id="local", actor_id="qa"
        )
    assert await counts(publisher) == before


async def test_old_v22_exact_graph_still_replays_without_new_fields(publisher, monkeypatch):
    from app.schemas.research_reading import ReadingRules
    from app.services import research_readings

    request, at = await divergent_request(publisher)
    state = deepcopy(request.inputs)
    for key in (
        "compression",
        "compressionError",
        "compressionEpisodes",
        "compressionEpisodeErrors",
        "participation",
        "participationError",
    ):
        state.pop(key, None)
    for k in ("divergences", "divergenceErrors"):
        state.pop(k)
    script = (
        f"import {{researchReading}} from {json.dumps((RULE_ROOT / 'reading_v22.js').as_uri())};"
        'import{readFileSync}from"node:fs";'
        'process.stdout.write(JSON.stringify(researchReading(JSON.parse(readFileSync(0,"utf8")))));'
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        input=json.dumps(state),
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=True,
    )
    files = {
        name: (RULE_ROOT / name).read_bytes().decode("utf-8")
        for name in rule_files("research-reading-v22")
    }
    old = ReadingCaptureRequest(
        request_id=uuid4(),
        rule_digest=content_hash(files),
        inputs=state,
        output=json.loads(result.stdout),
    )
    rules = ReadingRules(
        reader_version="research-reading-v22", rule_digest=content_hash(files), files=files
    )
    validate_rules(rules)
    service = ReadingService(publisher, clock=lambda: at + timedelta(minutes=1))
    with monkeypatch.context() as historical:
        historical.setattr(research_readings, "current_rules", lambda: rules)
        receipt = await service.capture(old, tenant_id="local", actor_id="qa")
    detail = await service.get(receipt.reading_id, "local")
    assert detail.artifact.rules == rules and detail.artifact.request == old
    assert receipt.reader_version == "research-reading-v22"


@pytest.mark.parametrize(
    "count,stage", [(91, "candidate"), (93, "watching"), (104, "price_confirmed")]
)
async def test_price_confirmation_and_anchor_confirmation_are_separate(publisher, count, stage):
    request, _ = await divergent_request(publisher, count=count)
    assert request.output["divergenceContext"]["fourHour"]["stage"] == stage


async def test_confirmed_event_returning_inside_is_not_described_as_still_holding(publisher):
    request, _ = await divergent_request(publisher, last="88")
    row = request.output["divergenceContext"]["fourHour"]
    assert row["stage"] == "price_confirmed" and row["holding"] is False
    assert "当前回到内侧" in row["summary"]


async def test_finite_role_filter_freshness_and_period_cases_match_independent_server(publisher):
    request, _ = await divergent_request(publisher)
    states = []
    for side, main, filter_, stale, tf in product(
        ("long", "short", "unknown"),
        ("1w", "1d", "4h"),
        ("none", "no_long", "no_short"),
        (False, True),
        ("4h", "1d"),
    ):
        state = deepcopy(request.inputs)
        state["timeframe"] = tf
        state["divergenceErrors"]["current"] = stale
        horizon = dict(
            primarySide=side,
            primaryTimeframe=main,
            rows=[dict(timeframe="4h", filter=filter_), dict(timeframe="1d", filter="none")],
        )
        states.append(dict(state=state, horizon=horizon))
    uri = json.dumps((RULE_ROOT / "divergence_context.js").as_uri())
    script = (
        f"import{{classifyDivergenceContext}}from{uri};"
        'import{readFileSync}from"node:fs";const cases=JSON.parse(readFileSync(0,"utf8"));'
        "process.stdout.write(JSON.stringify(cases.map(c=>classifyDivergenceContext(c.state,c.horizon))));"
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        input=json.dumps(states),
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=True,
    )
    actual = json.loads(result.stdout)
    assert len(actual) == 108
    for case, observed in zip(states, actual, strict=True):
        assert ResearchDivergenceReading.model_validate(observed) == divergence_reading(
            case["state"], case["horizon"]
        )


async def test_weekly_long_and_daily_short_does_not_promote_4h_rebound_to_daily_reversal(publisher):
    request, _ = await divergent_request(publisher)
    horizon = dict(
        primarySide="long",
        primaryTimeframe="1w",
        rows=[
            dict(timeframe="1w", direction="up", filter="none"),
            dict(timeframe="1d", direction="down", filter="none"),
            dict(timeframe="4h", direction="up", filter="none"),
        ],
    )
    result = divergence_reading(request.inputs, horizon)
    assert "日线空头中的4H反弹观察" in result.fourHour.summary
    assert "日线反转" not in result.fourHour.summary


def test_shorter_wave_area_is_not_reported_as_weaker_average_momentum():
    """Isolated valid observation geometry, not a canonical price-source fixture."""
    snapshot, history = history_case()
    frame = divergence_frame(snapshot, history, expiry_bars=120)
    event = next(e for e in frame.events if e.first.index == 60 and e.second.index == 90)
    raw = event.model_dump(mode="json")
    for metric, a, b in zip(raw["metrics"], ("-1", "-4", "50"), ("-2", "-5", "40"), strict=True):
        metric.update(first=a, second=b, kind="none")
    start = frame.first_open_ms
    duration = frame.series.duration_ms

    def wave(first, end, peak, area, mean):
        return dict(
            side="negative",
            first_open_ms=start + first * duration,
            last_close_ms=start + end * duration,
            bars=end - first,
            peak_abs=peak,
            peak_open_ms=start + first * duration,
            area_abs=area,
            mean_abs=mean,
            complete_at_ms=start + (end + 1) * duration,
            left_censored=False,
        )

    raw["histogram"].update(
        first_wave=wave(55, 69, "4", "56", "4"),
        second_wave=wave(90, 91, "5", "5", "5"),
        previous="0",
        latest="1",
        motion="expanding",
        peak_relation="expanding",
        area_relation="smaller",
        peak_kind="none",
        area_kind="regular_bullish",
    )
    payload = frame.model_dump(mode="json")
    payload.update(events=[raw], matched_events=1, omitted_older_events=0)
    observed = ResearchDivergenceFrame.model_validate(payload)
    reading = _describe(
        observed, dict(snapshot=snapshot.model_dump(mode="json")), dict(rows=[]), "observed"
    )
    assert reading.features == ("负柱完整面积收缩",)
    assert "柱面积差异观察" in reading.summary and "底背离" not in reading.summary
    assert "前波14根、面积56、每根均值4" in reading.details
    assert "后波1根、面积5、每根均值5" in reading.details
