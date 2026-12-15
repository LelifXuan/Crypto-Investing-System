"""Candidate v26 preserves decisions and independently verifies archived participation."""

from copy import deepcopy
from datetime import timedelta
from uuid import uuid4

import pytest
from test_research_compression_reading import request_for
from test_research_divergence_evolution_capture import js, version_rules
from test_research_participation_comparison import short_case
from test_research_participation_comparison_reader import published_case, read_args
from test_research_participation_reader import independent_capture
from test_research_publication import publisher as publisher
from test_research_temporal import counts, publish

from app.schemas.research_reading import ReadingCaptureRequest
from app.services import research_readings
from app.services.research_archive_inventory import inventory_archive
from app.services.research_participation_capture import participation_reading
from app.services.research_participation_comparison_reader import (
    ResearchParticipationComparisonService,
)
from app.services.research_reading_inputs import ReadingError
from app.services.research_reading_rules import (
    content_hash,
    current_rules,
    validate_artifact,
)
from app.services.research_readings import ReadingService
from app.services.research_technical import trend_systems

# v25 规则包的**规范化**（全 LF）摘要。
#
# 历史背景：V2.6 发布包里该包按混合换行签名（10 个文件 CRLF、17 个 LF），
# 得到 `8a86bec7…`。混合换行是当时检出的偶然字节状态，不是内容身份——
# 任何 checkout（本仓库 LF）都无法复现，把它当守卫会让检查结果取决于行尾。
#
# 因此守卫钉全 LF 规范化摘要：只消除换行差异，正文改动（含空白增删）仍产生新哈希。
FROZEN_V25_DIGEST = "e65a9bb6eee7971b396afdde3b090d7d993545ff868bbc7c2960a7908fd36fb6"


def _lf_digest(files):
    """按全 LF 口径计算摘要（跨平台稳定的内容身份）。"""
    return content_hash({name: source.replace("\r\n", "\n") for name, source in files.items()})


async def candidate_request(pub, *, observed=True):
    original, at = await request_for(pub, full=True)
    state = deepcopy(original.inputs)
    state.update(participation=None, participationError=False)
    attempt = None
    if observed:
        four, attempt, at = await published_case(pub)
        _, history, _, _ = short_case(timeframe="1d")
        day, _ = await publish(
            pub,
            four.published_at - timedelta(seconds=1),
            bars=history.candles[:3],
            timeframe="1d",
            seen=four.published_at,
        )
        state["data"]["generated_at"] = at.isoformat()
        state["data"]["prices"] = [
            {
                "series": root.analysis.series.model_dump(mode="json"),
                "snapshot": root.model_dump(mode="json"),
                "status": "ready",
                "trend_systems": trend_systems(root.analysis).model_dump(mode="json"),
            }
            for root in (day, four)
        ]
        state["compression"] = None
        context = await ResearchParticipationComparisonService(pub, clock=lambda: at).read(
            **read_args(four, at), day_snapshot_id=day.snapshot_id
        )
        state["participation"] = context.model_dump(mode="json")
    rules = version_rules("research-reading-v26")
    return (
        ReadingCaptureRequest(
            request_id=uuid4(),
            rule_digest=rules.rule_digest,
            inputs=state,
            output=js(state, module="reading_v26.js"),
        ),
        at,
        attempt,
    )


@pytest.mark.parametrize("observed", [False, True])
async def test_candidate_exact_independent_text_and_capture(publisher, monkeypatch, observed):
    request, at, attempt = await candidate_request(publisher, observed=observed)
    assert (
        participation_reading(request.inputs).model_dump(mode="json")
        == request.output["participationContext"]
    )
    prior = js(request.inputs, module="reading_v25.js")
    actual = deepcopy(request.output)
    actual.pop("participationContext")
    actual["version"] = prior["version"]
    actual["reasons"] = actual["reasons"][:-1]
    actual["inputIds"] = prior["inputIds"]
    assert actual == prior
    rules = version_rules("research-reading-v26")
    frozen = version_rules("research-reading-v25")
    assert len(rules.files) == 30 and all(rules.files[k] == v for k, v in frozen.files.items())
    # v25 的冻结摘要按全 LF 规范化核对（原因见 FROZEN_V25_DIGEST 注释）。
    assert _lf_digest(frozen.files) == FROZEN_V25_DIGEST
    assert current_rules().reader_version == "research-reading-v28"
    monkeypatch.setattr(research_readings, "current_rules", lambda: rules)
    before = await counts(publisher)
    service = ReadingService(publisher, clock=lambda: at + timedelta(minutes=1))
    receipt = await service.capture(request, tenant_id="local", actor_id="qa")
    assert await counts(publisher) == (before[0] + 1, before[1])
    assert receipt.participation_attempt_ids == ((attempt,) if observed else ())
    assert len(receipt.participation_witness_fact_ids) == (1 if observed else 0)
    detail = await service.get(receipt.reading_id, "local")
    assert detail.artifact.request == request
    assert await service.capture(request, tenant_id="local", actor_id="qa") == receipt
    assert await counts(publisher) == (before[0] + 1, before[1])
    if observed:
        with pytest.raises(ValueError, match="identity"):
            validate_artifact(
                detail.artifact.model_dump(mode="json"),
                receipt.model_copy(update={"participation_attempt_ids": ()}),
            )
    audit = inventory_archive(
        publisher.documents.root.parent / "publication.db",
        publisher.documents.root,
        now=at + timedelta(minutes=2),
    )
    assert not audit.issues


@pytest.mark.parametrize(
    "fault", ["value", "clock", "hash", "root", "output", "reason", "flag", "missing_flag"]
)
async def test_tampering_cannot_append_candidate(publisher, monkeypatch, fault):
    request, at, _ = await candidate_request(publisher)
    body = request.model_dump(mode="json")
    state = body["inputs"]
    if fault == "value":
        state["participation"]["four_hour"]["pairs"][0]["metrics"][1]["raw_change"] = "999"
    elif fault == "clock":
        state["participation"]["as_of"] = (at + timedelta(seconds=1)).isoformat()
    elif fault == "hash":
        state["participation"]["four_hour"]["input_hash"] = "0" * 64
    elif fault == "root":
        state["participation"]["four_hour"]["snapshot_id"] = "research-price:" + "f" * 64
    elif fault == "output":
        body["output"]["participationContext"]["summary"] = "必然上涨"
    elif fault == "reason":
        body["output"]["reasons"][-1]["text"] = "必然上涨"
    elif fault == "flag":
        state["participationError"] = 1
    else:
        del state["participationError"]
    monkeypatch.setattr(
        research_readings, "current_rules", lambda: version_rules("research-reading-v26")
    )
    before = await counts(publisher)
    with pytest.raises(ReadingError):
        await ReadingService(publisher, clock=lambda: at + timedelta(minutes=1)).capture(
            ReadingCaptureRequest.model_validate(body), tenant_id="local", actor_id="qa"
        )
    assert await counts(publisher) == before


@pytest.mark.parametrize("change", ["older_cutoff", "read_error", "missing"])
async def test_same_root_lkg_and_missing_are_not_current(publisher, change):
    request, at, _ = await candidate_request(publisher)
    state = deepcopy(request.inputs)
    if change == "older_cutoff":
        state["data"]["generated_at"] = (at + timedelta(minutes=1)).isoformat()
    elif change == "read_error":
        state["participationError"] = True
    else:
        state["participation"] = None
    actual = js(state, module="reading_v26.js")["participationContext"]
    assert participation_reading(state).model_dump(mode="json") == actual
    assert actual["fourHour"]["status"] == ("unknown" if change == "missing" else "last_known")
    if change != "missing":
        assert actual["fourHour"]["pairs"]
        assert actual["daily"]["pairs"] == []
        assert "不据此判断多空" in actual["summary"]
        assert "未作日线替代" not in actual["daily"]["focus"]


async def test_independent_source_heads_and_latest_failure_are_protected(publisher, monkeypatch):
    request, at, _ = await candidate_request(publisher)
    selected = []
    for kind in ("spot", "swap", "oi"):
        identity, _ = await independent_capture(publisher, kind=kind)
        selected.append(identity)
    failed, _ = await independent_capture(publisher, kind="spot", failed=True, delay=1)
    state = deepcopy(request.inputs)
    roots = {p["series"]["timeframe"]: p["snapshot"] for p in state["data"]["prices"]}
    context = await ResearchParticipationComparisonService(publisher, clock=lambda: at).read(
        asset="BTC",
        product="SPOT",
        as_of=at,
        four_hour_snapshot_id=roots["4h"]["snapshot_id"],
        day_snapshot_id=roots["1d"]["snapshot_id"],
    )
    assert context.spot.source.attempt_id == selected[0]
    assert context.spot.source.latest_attempt_id == failed
    assert context.spot.source.latest_error_code == "coinglass_api_key_missing"
    state["participation"] = context.model_dump(mode="json")
    output = js(state, module="reading_v26.js")
    assert participation_reading(state).model_dump(mode="json") == output["participationContext"]
    monkeypatch.setattr(
        research_readings, "current_rules", lambda: version_rules("research-reading-v26")
    )
    service = ReadingService(publisher, clock=lambda: at + timedelta(minutes=1))
    before = await counts(publisher)
    receipt = await service.capture(
        request.model_copy(update={"inputs": state, "output": output}),
        tenant_id="local",
        actor_id="qa",
    )
    assert receipt.participation_attempt_ids == tuple(sorted([*selected, failed]))
    assert receipt.participation_witness_fact_ids == ()
    assert await counts(publisher) == (before[0] + 1, before[1])
    assert (await service.get(receipt.reading_id, "local")).artifact.request.inputs == state
