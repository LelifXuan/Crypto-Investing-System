"""v25 adds diagnostics while preserving the original direction and old graph."""

from copy import deepcopy
from datetime import timedelta
from uuid import uuid4

import pytest
from test_research_compression import START, case
from test_research_compression_episode import follow
from test_research_compression_episode_api import archived
from test_research_compression_reader import pair
from test_research_divergence_evolution_capture import js, staged_request, version_rules
from test_research_publication import publisher as publisher
from test_research_temporal import counts, publish

from app.schemas.research_reading import ReadingCaptureRequest
from app.services import research_readings
from app.services.research_archive_inventory import inventory_archive
from app.services.research_compression_capture import compression_reading, percent
from app.services.research_compression_episode_reader import CompressionEpisodeService
from app.services.research_compression_reader import ResearchCompressionService
from app.services.research_reading_inputs import ReadingError
from app.services.research_reading_rules import current_rules, validate_artifact
from app.services.research_readings import ReadingService
from app.services.research_technical import trend_systems


def with_fields(state):
    return {
        "classicModels": None,
        "classicModelsErrors": {"fourHour": False, "daily": False},
        "macroReleases": None,
        "macroReleasesError": False,
        "divergences": {"current": None},
        "divergenceErrors": {"current": False},
        "divergenceEvolution": None,
        "divergenceEvolutionError": False,
        **state,
        "compression": None,
        "compressionError": False,
        "compressionEpisodes": {"fourHour": None, "daily": None},
        "compressionEpisodeErrors": {"fourHour": False, "daily": False},
    }


async def request_for(pub, *, full=False):
    if not full:
        original, at = await staged_request(pub)
        state = with_fields(deepcopy(original.inputs))
    else:
        four, day, args = await pair(pub)
        at = args["as_of"]
        # Reset old root-bound optional projections; they remain covered by the
        # separate rich v24 equivalence case, not mixed across synthetic clocks.
        state = with_fields(
            dict(
                asset="BTC",
                product="SPOT",
                timeframe="4h",
                data={
                    "product": "SPOT",
                    "generated_at": at.isoformat(),
                    "prices": [
                        {
                            "series": s.analysis.series.model_dump(mode="json"),
                            "snapshot": s.model_dump(mode="json"),
                            "status": "ready",
                            "trend_systems": trend_systems(s.analysis).model_dump(mode="json"),
                        }
                        for s in (day, four)
                    ],
                },
                chart=None,
                coinglass=None,
                evidence=None,
                observations=None,
                priceReadError=False,
                coinglassError=False,
                evidenceError=False,
                observationsError=False,
                liquidity=None,
                liquidityError=False,
                calendar=None,
                calendarError=False,
                onchain=None,
                onchainError=False,
                macroContext=None,
                macroContextError=False,
                ethStaking=None,
                ethStakingError=False,
                ethWithdrawals=None,
                ethWithdrawalsError=False,
            )
        )
        state["compression"] = (await ResearchCompressionService(pub).read(**args)).model_dump(
            mode="json"
        )
    rules = version_rules("research-reading-v25")
    return ReadingCaptureRequest(
        request_id=uuid4(),
        rule_digest=rules.rule_digest,
        inputs=state,
        output=js(state, module="reading_v25.js"),
    ), at


@pytest.mark.parametrize("full", [False, True])
async def test_new_reading_independent_text_full_capture_and_old_graph_unchanged(
    publisher, monkeypatch, full
):
    request, at = await request_for(publisher, full=full)
    assert (
        compression_reading(request.inputs).model_dump(mode="json")
        == request.output["compressionContext"]
    )
    prior = js(request.inputs)
    actual = deepcopy(request.output)
    actual.pop("compressionContext")
    actual["version"] = prior["version"]
    actual["reasons"] = actual["reasons"][:-1]
    actual["inputIds"] = prior["inputIds"]
    assert actual == prior
    rules = version_rules("research-reading-v25")
    old = version_rules()
    assert len(rules.files) == 27 and all(rules.files[k] == v for k, v in old.files.items())
    assert current_rules().reader_version == "research-reading-v28"
    before = await counts(publisher)
    monkeypatch.setattr(research_readings, "current_rules", lambda: rules)
    service = ReadingService(publisher, clock=lambda: at + timedelta(minutes=1))
    receipt = await service.capture(request, tenant_id="local", actor_id="qa")
    assert await counts(publisher) == (before[0] + 1, before[1])
    assert len(receipt.compression_snapshot_ids) == (2 if full else 0)
    assert receipt.compression_episode_ids == ()
    detail = await service.get(receipt.reading_id, "local")
    assert detail.artifact.request == request


@pytest.mark.parametrize("fault", ["value", "clock", "hash", "output", "reason", "flag", "root"])
async def test_tampering_cannot_append(publisher, monkeypatch, fault):
    request, at = await request_for(publisher, full=True)
    body = request.model_dump(mode="json")
    state = body["inputs"]
    if fault == "value":
        state["compression"]["four_hour"]["features"][0]["value"] = "0.001"
    elif fault == "clock":
        state["compression"]["as_of"] = (at + timedelta(seconds=1)).isoformat()
    elif fault == "hash":
        state["compression"]["four_hour"]["input_hash"] = "0" * 64
    elif fault == "output":
        body["output"]["compressionContext"]["summary"] = "即将上涨"
    elif fault == "reason":
        body["output"]["reasons"][-1]["text"] = "即将上涨"
    elif fault == "flag":
        state["compressionError"] = 1
    else:
        state["compression"]["four_hour"]["snapshot_id"] = "research-price:" + "f" * 64
    before = await counts(publisher)
    monkeypatch.setattr(
        research_readings, "current_rules", lambda: version_rules("research-reading-v25")
    )
    with pytest.raises(ReadingError) as error:
        await ReadingService(publisher, clock=lambda: at + timedelta(minutes=1)).capture(
            ReadingCaptureRequest.model_validate(body), tenant_id="local", actor_id="qa"
        )
    assert "compression" in str(error.value)
    assert await counts(publisher) == before


@pytest.mark.parametrize(
    "value",
    [
        "0",
        "0.00005",
        "0.12345678901234567890123456789012345",
        "1.2345e-4",
        "999999999999999999999999.99999",
    ],
)
def test_exact_percent_rounding_matches_decimal_reconstruction(value):
    assert js(value, function="compressionPercent", module="compression_context.js") == percent(
        value
    )


async def episode_request(pub, prices):
    request, _ = await request_for(pub, full=True)
    write, formation, history = await archived(pub, timeframe="4h")
    clock = [history.received_at + timedelta(minutes=1)]
    service = CompressionEpisodeService(pub, clock=lambda: clock[0])
    episode = (await service.write(write, tenant_id="local", actor_id="observer")).episode
    current = formation
    if prices is not None:
        _, h = follow(episode, history, prices)
        current, _ = await publish(
            pub, h.received_at - timedelta(seconds=1), bars=h.candles, seen=h.received_at
        )
        clock[0] = h.received_at + timedelta(minutes=1)
    _, dh = case([100 + i % 5 for i in range((clock[0] - START).days)], timeframe="1d")
    day, _ = await publish(
        pub,
        dh.received_at - timedelta(seconds=1),
        timeframe="1d",
        bars=dh.candles,
        seen=dh.received_at,
    )
    state = deepcopy(request.inputs)
    state["data"]["generated_at"] = clock[0].isoformat()
    state["data"]["prices"] = [
        {
            "series": s.analysis.series.model_dump(mode="json"),
            "status": "ready",
            "snapshot": s.model_dump(mode="json"),
            "trend_systems": trend_systems(s.analysis).model_dump(mode="json"),
        }
        for s in (day, current)
    ]
    state["compression"] = (
        await ResearchCompressionService(pub, clock=lambda: clock[0]).read(
            asset="BTC",
            product="SPOT",
            as_of=clock[0],
            four_hour_snapshot_id=current.snapshot_id,
            day_snapshot_id=day.snapshot_id,
        )
    ).model_dump(mode="json")
    state["compressionEpisodes"]["fourHour"] = (
        await service.evolve(
            episode.episode_id,
            tenant_id="local",
            as_of=clock[0],
            current_snapshot_id=current.snapshot_id,
        )
    ).model_dump(mode="json")
    return request.model_copy(
        update={"inputs": state, "output": js(state, module="reading_v25.js")}
    ), clock[0]


@pytest.mark.parametrize("prices", [None, ["111", "112", "110"], ["109", "108", "111"]])
async def test_recorded_box_capture_protects_formation_and_current_roots(
    publisher, monkeypatch, prices
):
    request, at = await episode_request(publisher, prices)
    assert (
        compression_reading(request.inputs).model_dump(mode="json")
        == request.output["compressionContext"]
    )
    monkeypatch.setattr(
        research_readings, "current_rules", lambda: version_rules("research-reading-v25")
    )
    service = ReadingService(publisher, clock=lambda: at + timedelta(minutes=1))
    receipt = await service.capture(request, tenant_id="local", actor_id="qa")
    assert len(receipt.compression_snapshot_ids) == (2 if prices is None else 3)
    assert len(receipt.compression_episode_ids) == 1
    detail = await service.get(receipt.reading_id, "local")
    assert detail.artifact.request == request
    with pytest.raises(ValueError, match="identity"):
        validate_artifact(
            detail.artifact.model_dump(mode="json"),
            receipt.model_copy(update={"compression_episode_ids": ()}),
        )
    audit = inventory_archive(
        publisher.documents.root.parent / "publication.db",
        publisher.documents.root,
        now=at + timedelta(minutes=2),
    )
    assert not audit.issues
    baseline = await counts(publisher)
    with pytest.raises(ReadingError, match="compression"):
        await service.capture(
            request.model_copy(update={"request_id": uuid4()}), tenant_id="other", actor_id="qa"
        )
    assert await counts(publisher) == baseline


@pytest.mark.parametrize("fault", ["boundary", "observation", "late_clock"])
async def test_box_mutation_or_late_knowledge_cannot_be_frozen(publisher, monkeypatch, fault):
    request, at = await episode_request(publisher, ["111", "112", "110"])
    state = deepcopy(request.inputs)
    value = state["compressionEpisodes"]["fourHour"]
    if fault == "boundary":
        value["episode"]["lower"] = "1"
    elif fault == "observation":
        value["observations"][0]["close"] = "999"
    else:
        state["data"]["generated_at"] = value["episode"]["request"]["as_of"]
    monkeypatch.setattr(
        research_readings, "current_rules", lambda: version_rules("research-reading-v25")
    )
    baseline = await counts(publisher)
    with pytest.raises(ReadingError):
        await ReadingService(publisher, clock=lambda: at + timedelta(minutes=1)).capture(
            request.model_copy(update={"inputs": state}), tenant_id="local", actor_id="qa"
        )
    assert await counts(publisher) == baseline


async def test_same_root_old_diagnostic_and_independent_episode_failure_labels(publisher):
    request, at = await episode_request(publisher, None)
    for change in ("older_cutoff", "error", "missing_diagnostic"):
        state = deepcopy(request.inputs)
        if change == "older_cutoff":
            state["data"]["generated_at"] = (at + timedelta(minutes=1)).isoformat()
        elif change == "error":
            state["compressionError"] = True
            state["compressionEpisodeErrors"]["fourHour"] = True
        else:
            state["compression"] = None
        output = js(state, module="reading_v25.js")["compressionContext"]
        assert compression_reading(state).model_dump(mode="json") == output
        assert output["fourHour"]["episodeStatus"] == (
            "observed" if change == "missing_diagnostic" else "last_known"
        )
        assert output["fourHour"]["status"] == (
            "unknown" if change == "missing_diagnostic" else "last_known"
        )
