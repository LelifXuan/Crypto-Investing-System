"""v24 exact interpretation, independent rebuild and protected roots."""

import json
import subprocess
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import pytest
from research_ema_rule_archive import archived_rules
from test_research_divergence_capture import divergent_request
from test_research_publication import publisher as publisher
from test_research_temporal import CLOSE, counts, publish
from test_research_weekly_contacts import example, selected

from app.schemas.research_divergence_evolution import ResearchDivergenceEvolutionAttachment
from app.schemas.research_divergence_evolution_reading import ResearchDivergenceEvolutionReading
from app.schemas.research_reading import ReadingCaptureRequest
from app.services import research_readings
from app.services.research_archive_inventory import inventory_archive
from app.services.research_divergence_changes import compare_divergences, comparison_frame
from app.services.research_divergence_evolution import ResearchDivergenceEvolutionService
from app.services.research_divergence_evolution_capture import (
    _changes,
    _weekly,
    evolution_reading,
)
from app.services.research_reading_inputs import ReadingError
from app.services.research_reading_rules import (
    RULE_ROOT,
    current_rules,
    validate_artifact,
)
from app.services.research_readings import ReadingService
from app.services.research_weekly_contacts import weekly_contacts


def version_rules(version="research-reading-v24"):
    return current_rules() if version == "research-reading-v28" else archived_rules(version)


def staged_rules():
    return version_rules()


def js(state, *, function="researchReading", module="reading_v24.js", argument=None):
    if module.startswith("reading_v") and module != "reading_v28.js":
        version = "research-" + module.removesuffix(".js").replace("_", "-")
        with TemporaryDirectory() as directory:
            for name, source in archived_rules(version).files.items():
                (Path(directory) / name).write_bytes(source.encode())
            return _run_js(state, function, Path(directory) / module, argument)
    return _run_js(state, function, RULE_ROOT / module, argument)


def _run_js(state, function, entry, argument):
    script = (
        f"import {{{function}}} from {json.dumps(entry.as_uri())};"
        'import{readFileSync}from"node:fs";const data=JSON.parse(readFileSync(0,"utf8"));'
        f"process.stdout.write(JSON.stringify({function}({argument or 'data'})));"
    )
    return json.loads(
        subprocess.check_output(
            ["node", "--input-type=module", "-e", script],
            input=json.dumps(state),
            text=True,
            encoding="utf-8",
        )
    )


async def staged_request(publisher, *, mirror=False, count=101, last=None):
    original, at = await divergent_request(publisher, mirror=mirror, count=count, last=last)
    state = deepcopy(original.inputs)
    for key in (
        "compression",
        "compressionError",
        "compressionEpisodes",
        "compressionEpisodeErrors",
        "participation",
        "participationError",
    ):
        state.pop(key, None)
    four = state["data"]["prices"][1]["snapshot"]
    snapshot = await publisher.snapshot(four["snapshot_id"], as_of=at)
    history = await publisher.history(snapshot)
    close = CLOSE - timedelta(hours=4)
    # A real prior publication, known before the current close, not a prefix
    # recomputation falsely labelled as an earlier known observation.
    await publish(publisher, close, bars=history.candles[:-1], seen=close + timedelta(seconds=1))
    value = await ResearchDivergenceEvolutionService(publisher, clock=lambda: at).read(
        asset="BTC",
        product="SPOT",
        as_of=at,
        four_hour_snapshot_id=four["snapshot_id"],
        day_snapshot_id=state["data"]["prices"][0]["snapshot"]["snapshot_id"],
    )
    state["divergenceEvolution"] = value.model_dump(mode="json")
    state["divergenceEvolutionError"] = False
    assert value.current.model_dump(mode="json") == state["divergences"]["current"]
    return ReadingCaptureRequest(
        request_id=uuid4(), rule_digest=staged_rules().rule_digest, inputs=state, output=js(state)
    ), at


@pytest.mark.parametrize(
    "mirror,count,last",
    [(False, 101, None), (True, 101, None), (False, 105, "60"), (False, 105, None)],
)
async def test_full_v24_capture_equivalence_and_protected_receipts(
    publisher, monkeypatch, mirror, count, last
):
    request, at = await staged_request(publisher, mirror=mirror, count=count, last=last)
    output = request.output
    actual = evolution_reading(request.inputs, output["divergenceContext"])
    assert actual == ResearchDivergenceEvolutionReading.model_validate(
        output["divergenceEvolutionContext"]
    )
    assert actual.fourHour.changeKind == "compared" and actual.notice
    assert "验证位" in actual.notice
    before = await counts(publisher)
    monkeypatch.setattr(research_readings, "current_rules", staged_rules)
    service = ReadingService(publisher, clock=lambda: at + timedelta(minutes=1))
    receipt = await service.capture(request, tenant_id="local", actor_id="qa")
    assert await counts(publisher) == (before[0] + 1, before[1])
    assert len(receipt.price_snapshot_ids) == 2
    assert len(receipt.divergence_snapshot_ids) >= 3 and receipt.divergence_attempt_ids
    detail = await service.get(receipt.reading_id, "local")
    assert detail.artifact.request == request and len(detail.artifact.rules.files) == 24
    assert (await service.capture(request, tenant_id="local", actor_id="qa")) == receipt
    path = publisher.documents.root.parent / "publication.db"
    inventory = inventory_archive(path, publisher.documents.root, now=at + timedelta(minutes=2))
    assert not any(
        i.code in {"reading_artifact_invalid", "missing_referenced_event"} for i in inventory.issues
    )
    with pytest.raises(ValueError, match="identity"):
        validate_artifact(
            detail.artifact.model_dump(mode="json"),
            receipt.model_copy(update={"divergence_snapshot_ids": ()}),
        )


@pytest.mark.parametrize(
    "fault",
    [
        "price",
        "weekly",
        "dependency",
        "selection",
        "future",
        "scope",
        "method",
        "text",
        "reason",
        "flag",
        "old_field",
    ],
)
async def test_tampered_projection_and_text_cannot_append(publisher, monkeypatch, fault):
    request, at = await staged_request(publisher)
    raw = request.model_dump(mode="json")
    value = raw["inputs"]["divergenceEvolution"]
    if fault == "price":
        value["four_hour"]["changes"][0]["validation"] = "999"
    elif fault == "weekly":
        value["weekly_four_hour"]["observations"][0]["missing_ema_periods"] = []
    elif fault == "dependency":
        value["dependency_attempt_ids"] = []
    elif fault == "selection":
        value["previous"][0]["as_of"] = at.isoformat()
    elif fault == "future":
        value["as_of"] = (at + timedelta(microseconds=1)).isoformat()
    elif fault == "scope":
        value["asset"] = "ETH"
    elif fault == "method":
        value["current"]["four_hour"]["expiry_bars"] = 13
    elif fault == "text":
        raw["output"]["divergenceEvolutionContext"]["notice"] = "已确认反转"
    elif fault == "reason":
        next(r for r in raw["output"]["reasons"] if r["id"] == "divergence-evolution")["text"] = (
            "已确认反转"
        )
    elif fault == "flag":
        raw["inputs"]["divergenceEvolutionError"] = 1
    else:
        raw["inputs"]["unexpected"] = True
    before = await counts(publisher)
    monkeypatch.setattr(research_readings, "current_rules", staged_rules)
    with pytest.raises(ReadingError):
        await ReadingService(publisher, clock=lambda: at + timedelta(minutes=1)).capture(
            ReadingCaptureRequest.model_validate(raw), tenant_id="local", actor_id="qa"
        )
    assert await counts(publisher) == before


async def test_same_root_lkg_microsecond_clock_and_missing_input(publisher, monkeypatch):
    request, at = await staged_request(publisher)
    state = deepcopy(request.inputs)
    state["data"]["generated_at"] = (at + timedelta(microseconds=1)).isoformat()
    state["divergenceEvolutionError"] = True
    output = js(state)
    expected = evolution_reading(state, output["divergenceContext"])
    assert expected == ResearchDivergenceEvolutionReading.model_validate(
        output["divergenceEvolutionContext"]
    )
    assert expected.fourHour.status == "last_known" and expected.notice.startswith("上次证据")
    monkeypatch.setattr(research_readings, "current_rules", staged_rules)
    service = ReadingService(publisher, clock=lambda: at + timedelta(minutes=1))
    await service.capture(
        ReadingCaptureRequest(
            request_id=uuid4(), rule_digest=request.rule_digest, inputs=state, output=output
        ),
        tenant_id="local",
        actor_id="qa",
    )

    state["divergenceEvolution"] = None
    output = js(state)
    assert output["divergenceEvolutionContext"]["summary"] == ""
    assert output["divergenceContext"]["fourHour"]["eventId"]
    await service.capture(
        ReadingCaptureRequest(
            request_id=uuid4(), rule_digest=request.rule_digest, inputs=state, output=output
        ),
        tenant_id="local",
        actor_id="qa",
    )


@pytest.mark.parametrize("compact", [False, True])
async def test_fresh_v1_cutoff_keeps_only_identical_old_frames(publisher, compact, monkeypatch):
    monkeypatch.setattr(research_readings, "current_rules", staged_rules)
    request, at = await staged_request(publisher)
    state = deepcopy(request.inputs)
    later = (at + timedelta(microseconds=1)).isoformat()
    state["data"]["generated_at"] = later
    state["divergences"]["current"]["as_of"] = later
    state["divergenceEvolutionError"] = True
    if compact:
        state["divergenceEvolution"].pop("current")
        state["divergenceEvolution"]["schema_version"] = (
            "research-divergence-evolution-attachment-v1"
        )
    output = js(state)
    assert output["divergenceEvolutionContext"]["fourHour"]["status"] == "last_known"
    assert output["divergenceContext"]["fourHour"]["status"] == "observed"
    service = ReadingService(publisher, clock=lambda: at + timedelta(minutes=1))
    receipt = await service.capture(
        ReadingCaptureRequest(
            request_id=uuid4(), rule_digest=request.rule_digest, inputs=state, output=output
        ),
        tenant_id="local",
        actor_id="qa",
    )
    assert receipt.divergence_snapshot_ids
    # Same immutable ID alone cannot excuse changed native events/methods.
    state["divergences"]["current"]["four_hour"]["expiry_bars"] += 1
    with pytest.raises(ReadingError):
        await service.capture(
            ReadingCaptureRequest(
                request_id=uuid4(), rule_digest=request.rule_digest, inputs=state, output=js(state)
            ),
            tenant_id="local",
            actor_id="qa",
        )


async def test_compact_attachment_has_identical_full_output_and_independent_capture(
    publisher, monkeypatch
):
    request, at = await staged_request(publisher)
    state = deepcopy(request.inputs)
    raw = state["divergenceEvolution"]
    attachment = ResearchDivergenceEvolutionAttachment.model_validate(
        {
            **{k: v for k, v in raw.items() if k != "current"},
            "schema_version": "research-divergence-evolution-attachment-v1",
        }
    )
    state["divergenceEvolution"] = attachment.model_dump(mode="json")
    assert "current" not in state["divergenceEvolution"]
    output = js(state)
    assert output == request.output
    assert len(json.dumps(state)) < len(json.dumps(request.inputs))
    monkeypatch.setattr(research_readings, "current_rules", staged_rules)
    capture = ReadingCaptureRequest(
        request_id=uuid4(), rule_digest=request.rule_digest, inputs=state, output=output
    )
    service = ReadingService(publisher, clock=lambda: at + timedelta(minutes=1))
    receipt = await service.capture(capture, tenant_id="local", actor_id="qa")
    assert receipt.divergence_snapshot_ids == tuple(sorted(raw["dependency_snapshot_ids"]))
    assert (await service.get(receipt.reading_id, "local")).artifact.request == capture


@pytest.mark.parametrize("fault", ["current", "weekly", "price", "shape"])
async def test_compact_attachment_cannot_skip_rebuild_or_inject_a_current(
    publisher, monkeypatch, fault
):
    request, at = await staged_request(publisher)
    state = deepcopy(request.inputs)
    raw = state["divergenceEvolution"]
    raw.pop("current")
    raw["schema_version"] = "research-divergence-evolution-attachment-v1"
    if fault == "current":
        raw["current"] = state["divergences"]["current"]
    elif fault == "weekly":
        raw["weekly_four_hour"]["observations"][0]["missing_ema_periods"] = []
    elif fault == "price":
        raw["four_hour"]["changes"][0]["validation"] = "999"
    else:
        state["divergenceEvolution"] = []
    monkeypatch.setattr(research_readings, "current_rules", staged_rules)
    before = await counts(publisher)
    with pytest.raises(ReadingError, match="divergence_evolution"):
        await ReadingService(publisher, clock=lambda: at + timedelta(minutes=1)).capture(
            ReadingCaptureRequest(
                request_id=uuid4(),
                rule_digest=request.rule_digest,
                inputs=state,
                output=request.output,
            ),
            tenant_id="local",
            actor_id="qa",
        )
    assert await counts(publisher) == before


def test_full_weekly_contact_text_and_missing_coverage_match_js():
    frame, price, history, day, day_history, at = example()
    weekly = weekly_contacts(frame, price, history, day, day_history, as_of=at)
    event_id = selected(weekly, frame).event_id
    # The classifier requires a matching current envelope; test each unavailable
    # state through typed weekly objects, retaining the independent Python text.
    for value in (weekly, weekly.model_copy(update={"status": "unreadable", "observations": ()})):
        context = dict(
            as_of=at.isoformat(),
            asset="BTC",
            product="SPOT",
            four_hour=frame.model_dump(mode="json"),
        )
        state = dict(
            asset="BTC",
            product="SPOT",
            timeframe="4h",
            data=dict(generated_at=at.isoformat()),
            divergences=dict(current=context),
            divergenceEvolution=dict(
                schema_version="research-divergence-evolution-v1",
                asset="BTC",
                product="SPOT",
                as_of=at.isoformat(),
                current=context,
                weekly_four_hour=value.model_dump(mode="json"),
                dependency_snapshot_ids=[frame.snapshot_id],
            ),
        )
        base = dict(
            fourHour=dict(status="observed", eventId=event_id), daily=dict(status="unknown")
        )
        output = js(
            dict(state=state, base=base),
            function="classifyDivergenceEvolution",
            module="evolution_context.js",
            argument="data.state,data.base",
        )
        row = _weekly(value, event_id, "4h")
        assert all(
            output["fourHour"][k] == (list(v) if isinstance(v, tuple) else v)
            for k, v in row.items()
        )
    assert "EMA12 67" in _weekly(weekly, event_id, "4h")["weeklySummary"]


def test_original_graph_bytes_and_current_default_are_preserved():
    original = version_rules("research-reading-v23")
    assert len(original.files) == 22
    future = staged_rules()
    assert current_rules().reader_version == "research-reading-v28"
    assert current_rules().rule_digest != archived_rules("research-reading-v27").rule_digest
    assert len(future.files) == len(original.files) + 2
    for name, source in original.files.items():
        assert future.files[name].encode() == source.encode()


@pytest.mark.parametrize(
    "case", ["confirm", "bear", "returned", "reclaim", "invalid", "expired", "candidate", "omitted"]
)
def test_evolution_changes_text_matches_js_for_lifecycles_and_omitted_pair(case):
    from test_research_divergence_changes import observed

    counts = {
        "returned": (115, 116),
        "reclaim": (116, 117),
        "invalid": (104, 105),
        "expired": (104, 105),
        "candidate": (92, 93),
    }
    first, second = counts.get(case, (100, 101))
    params = dict(mirror=case == "bear", expiry_bars=12 if case == "expired" else 40)
    old, _, _ = observed(first, **params)
    new, snapshot, history = observed(
        second, last="60" if case == "invalid" else "95" if case == "reclaim" else None, **params
    )
    after = new
    if case == "omitted":
        omitted = new.frame.model_copy(
            update={"events": (), "omitted_older_events": new.frame.matched_events}
        )
        after = comparison_frame(omitted, snapshot, history, as_of=new.as_of)
    delta = compare_divergences(old, after)
    expected = _changes(delta, "4h")
    if case == "omitted":
        assert "有限检测窗口已不含" in expected["notice"] and "沿用前序验证位" in expected["notice"]
    context = dict(
        as_of=new.as_of.isoformat(),
        asset="BTC",
        product="SPOT",
        four_hour=after.frame.model_dump(mode="json"),
    )
    state = dict(
        asset="BTC",
        product="SPOT",
        timeframe="4h",
        data=dict(generated_at=new.as_of.isoformat()),
        divergences=dict(current=context),
        divergenceEvolution=dict(
            schema_version="research-divergence-evolution-v1",
            asset="BTC",
            product="SPOT",
            as_of=new.as_of.isoformat(),
            current=context,
            four_hour=delta.model_dump(mode="json"),
            dependency_snapshot_ids=[after.frame.snapshot_id],
        ),
    )
    base = dict(fourHour=dict(status="observed", eventId=None), daily=dict(status="unknown"))
    output = js(
        dict(state=state, base=base),
        function="classifyDivergenceEvolution",
        module="evolution_context.js",
        argument="data.state,data.base",
    )
    assert all(output["fourHour"][k] == v for k, v in expected.items())
