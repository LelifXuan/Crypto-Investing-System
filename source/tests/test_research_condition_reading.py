"""Canonical temporal inputs, explicit archive dependencies and pure v13 capture."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import delete
from test_research_observations import episode
from test_research_publication import publisher as publisher
from test_research_readings import reading_output
from test_research_temporal import counts, publish

from app.db.models.eventing import EventStore
from app.schemas.research_reading import ReadingCaptureRequest
from app.services.research_archive_inventory import inventory_archive
from app.services.research_observations import ResearchObservationService
from app.services.research_reading_inputs import ReadingError
from app.services.research_reading_rules import current_rules, validate_artifact
from app.services.research_readings import ReadingService
from app.services.research_technical import trend_systems


async def condition_request(publisher, *, late=False):
    analysis, bars = episode(((111, 114, 109),))
    close = datetime.fromtimestamp(analysis.event_time_ms // 1000, timezone.utc)
    old, _ = await publish(
        publisher,
        close - timedelta(hours=4),
        bars=bars[:-1],
        seen=close + timedelta(seconds=10) if late else close - timedelta(hours=4),
    )
    daily, _ = await publish(publisher, close.replace(hour=0), timeframe="1d")
    four, _ = await publish(publisher, close, bars=bars)
    cutoff = close + timedelta(minutes=1)
    observations = await ResearchObservationService(publisher, clock=lambda: cutoff).read(
        asset="BTC",
        product="SPOT",
        snapshot_id=four.snapshot_id,
        as_of=cutoff,
        include_context=True,
        day_snapshot_id=daily.snapshot_id,
    )
    state = {
        "asset": "BTC",
        "product": "SPOT",
        "timeframe": "4h",
        "data": {
            "product": "SPOT",
            "generated_at": cutoff.isoformat(),
            "prices": [
                {
                    "series": snap.analysis.series.model_dump(mode="json"),
                    "snapshot": snap.model_dump(mode="json"),
                    "status": "ready",
                    "trend_systems": trend_systems(snap.analysis).model_dump(mode="json"),
                }
                for snap in (daily, four)
            ],
        },
        "chart": None,
        "observations": observations.model_dump(mode="json"),
        "observationsError": False,
        "priceReadError": False,
    }
    for name in (
        "coinglass",
        "evidence",
        "liquidity",
        "calendar",
        "onchain",
        "macroContext",
        "ethStaking",
        "ethWithdrawals",
    ):
        state[name] = None
        state[name + "Error"] = False
    state.update(
        participation=None,
        participationError=False,
        compression=None,
        compressionError=False,
        compressionEpisodes={"fourHour": None, "daily": None},
        compressionEpisodeErrors={"fourHour": False, "daily": False},
    )
    return (
        ReadingCaptureRequest(
            request_id=uuid4(),
            rule_digest=current_rules().rule_digest,
            inputs=state,
            output=reading_output(state),
        ),
        old,
        cutoff,
    )


async def test_transition_is_canonically_captured_and_its_dependencies_are_protected(publisher):
    request, old, cutoff = await condition_request(publisher)
    delta = request.output["conditionChanges"]
    assert request.output["version"] == "research-reading-v28"
    assert delta["status"] == "comparable" and delta["currentHistory"]["change"] == "advanced"
    assert delta["knownInputs"]["change"] == "advanced"
    assert "分析截止" in request.output["evidenceClock"]
    reason = next(r for r in request.output["reasons"] if r["id"] == "condition_change")
    assert reason["time"] == int(cutoff.timestamp() * 1000)
    assert "未重建当时的资金与事件背景" in reason["text"]
    assert "不代表过去保存的判断" in reason["text"]
    service = ReadingService(publisher, clock=lambda: cutoff + timedelta(minutes=1))
    receipt = await service.capture(request, tenant_id="local", actor_id="a")
    assert old.snapshot_id in receipt.context_snapshot_ids
    assert len(receipt.context_attempt_ids) == 2
    detail = await service.get(receipt.reading_id, "local")
    assert reading_output(detail.artifact.request.inputs) == request.output
    assert len(detail.artifact.rules.files) == 33
    assert "condition_transitions.js" in detail.artifact.rules.files
    assert await service.capture(request, tenant_id="local", actor_id="a") == receipt
    database = publisher.documents.root.parent / "publication.db"
    report = inventory_archive(database, publisher.documents.root)
    assert report.status == "ready", report.issues
    document = next(o for o in report.objects if o.sha256 == old.history_document)
    assert document.status == "protected"
    with pytest.raises(ValueError, match="identity_invalid"):
        validate_artifact(
            detail.artifact.model_dump(mode="json"),
            receipt.model_copy(update={"context_snapshot_ids": ()}),
        )
    # Corruption simulation in the isolated fixture: explicit receipt roots must
    # remain visible even if a price-source attempt still has other references.
    async with publisher.database.writer_session() as session:
        await session.execute(delete(EventStore).where(EventStore.event_id == old.snapshot_id))
    report = inventory_archive(database, publisher.documents.root)
    assert any(
        "context_snapshot_ids" in issue.root_id and issue.code == "missing_referenced_event"
        for issue in report.issues
    )


@pytest.mark.parametrize("tamper", ["close", "natr", "daily", "relation"])
async def test_forged_browser_context_is_recomputed_even_with_consistent_browser_output(
    publisher, tamper
):
    request, _, cutoff = await condition_request(publisher)
    raw = deepcopy(request.inputs)
    ctx = raw["observations"]["condition_context"]
    if tamper == "close":
        ctx["previous_four_hour"]["close"] = "999"
    elif tamper == "natr":
        ctx["previous_four_hour"]["natr_14"] = "0.0000000000000000001"
    elif tamper == "daily":
        ctx["day_snapshot_id"] = "research-price:" + "f" * 64
        ctx["previous_daily"]["source_snapshot_id"] = ctx["day_snapshot_id"]
    else:
        ctx["previous_input_relation"] = "window_changed"
    altered = request.model_copy(update={"inputs": raw, "output": reading_output(raw)})
    before = await counts(publisher)
    with pytest.raises(ReadingError, match="observations_changed|daily_or_clock_invalid"):
        await ReadingService(publisher, clock=lambda: cutoff).capture(
            altered, tenant_id="local", actor_id="a"
        )
    assert await counts(publisher) == before


async def test_late_old_price_does_not_create_a_historical_judgment(publisher):
    request, _, cutoff = await condition_request(publisher, late=True)
    delta = request.output["conditionChanges"]
    assert delta["currentHistory"]["change"] == "advanced"
    assert delta["knownInputs"]["status"] == "unavailable"
    receipt = await ReadingService(publisher, clock=lambda: cutoff).capture(
        request, tenant_id="local", actor_id="a"
    )
    assert not receipt.context_snapshot_ids
    assert not receipt.context_attempt_ids or len(receipt.context_attempt_ids) <= 2


async def test_chart_timeframe_does_not_change_canonical_4h_condition_comparison(publisher):
    request, _, _ = await condition_request(publisher)
    other = deepcopy(request.inputs)
    other["timeframe"] = "1d"
    assert reading_output(other)["conditionChanges"] == request.output["conditionChanges"]
    other["observationsError"] = True
    assert reading_output(other)["conditionChanges"]["status"] == "unavailable"
