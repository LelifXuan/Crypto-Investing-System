"""Version lifetime controls new entries; OHLC scenarios never become actual fills."""

import hashlib
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from test_research_strategies import count, write
from test_research_strategies import registered_inputs as registered_inputs
from test_research_strategy_sources import publications as publications

from app.db.models.eventing import EventOutbox, EventStore
from app.schemas.research import ResearchHistory
from app.schemas.research_price import ResearchPriceSnapshot
from app.schemas.research_strategy import ResearchStrategyClose, ResearchStrategyReplayRequest
from app.services.research_price import analyze_history
from app.services.research_publication import PRICE_EVENT
from app.services.research_strategies import ResearchStrategyError

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


async def evaluation(service, revision, *, ambiguous=False, revised_prefix=False):
    original = revision.proposal.price_qualification.trigger_price
    history = await service.publications.history(original)
    levels = revision.proposal.levels
    duration = history.series.duration_ms
    lower, stop, first, final = (
        levels.entry_low,
        levels.stop_price,
        levels.first_target,
        levels.final_target,
    )
    start = original.analysis.event_time_ms
    rows = [
        (history.candles[-1].close, lower + 1, history.candles[-1].close - 1, lower - 1),
        (lower, lower + 2, lower - 1, lower + 1),
        (
            lower + 1,
            first + Decimal("0.1"),
            stop - 1 if ambiguous else lower - Decimal("0.5"),
            first - Decimal("0.1"),
        ),
        (first, final + Decimal("0.1"), first - 1, final),
    ]
    candles = list(history.candles)
    if revised_prefix:
        candles[-1] = candles[-1].model_copy(update={"close": candles[-1].close + Decimal("0.01")})
    for index, (opening, high, low, close) in enumerate(rows):
        candles.append(
            dict(
                ts_open=start + index * duration,
                open=str(opening),
                high=str(high),
                low=str(low),
                close=str(close),
                volume="10",
                quote_volume="1000",
                closed=True,
            )
        )
    at = EPOCH + timedelta(milliseconds=start + len(rows) * duration) + timedelta(seconds=1)
    source = ResearchHistory(
        series=history.series, candles=tuple(candles), received_at=at, source_url=history.source_url
    )
    body = source.model_dump_json().encode()
    snapshot = ResearchPriceSnapshot(
        snapshot_id="research-price:" + hashlib.sha256(body).hexdigest(),
        published_at=at,
        history_document=service.publications.documents.put(body),
        analysis=analyze_history(source, now=at),
    )
    async with service.database.writer_session() as session:
        session.add(
            EventStore(
                event_id=snapshot.snapshot_id,
                event_type=PRICE_EVENT,
                schema_version=1,
                source="okx",
                partition_key=f"research-price:{history.series.key}",
                ts_event=at,
                ts_ingest=at,
                payload=snapshot.model_dump(mode="json"),
            )
        )
    return snapshot


async def test_archived_future_path_is_read_only_and_matches_hand_calculated_targets(
    registered_inputs,
):
    service, terms, time = registered_inputs
    revision = await service.write(write(terms), tenant_id="alpha", actor_id="author")
    snapshot = await evaluation(service, revision)
    time["now"] = snapshot.published_at
    request = ResearchStrategyReplayRequest(
        evaluation_snapshot_id=snapshot.snapshot_id, as_of=time["now"]
    )
    result = await service.replay(revision.revision_id, request, tenant_id="alpha")
    sim = result.simulation
    assert sim.state == "completed" and sim.attempts == 1 and sim.net_pnl_scenario > 0
    assert sim.actual_pnl_evaluation == "not_evaluated" and sim.execution_authority == "none"
    entry = next(event for event in sim.events if event.kind == "entry")
    exits = [event for event in sim.events if event.kind in {"partial_target", "final_target"}]
    assert sum(event.quantity for event in exits) == revision.proposal.sizing.quantity
    expected = sum(
        (event.reference_price - entry.reference_price) * event.quantity for event in exits
    )
    assert sim.net_pnl_scenario == expected
    assert result.entry_end_at is None
    assert await service.replay(revision.revision_id, request, tenant_id="alpha") == result
    assert await count(service) == 1
    async with service.database.session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(EventOutbox)) == 0
        assert await session.scalar(select(func.count()).select_from(EventStore)) == 5


async def test_close_before_next_entry_prevents_backdated_fill(registered_inputs):
    service, terms, time = registered_inputs
    revision = await service.write(write(terms), tenant_id="alpha", actor_id="author")
    time["now"] = (
        EPOCH
        + timedelta(milliseconds=revision.proposal.levels.activation_open_ms)
        + timedelta(hours=2)
    )
    closed = await service.write(
        ResearchStrategyClose(
            request_id=uuid4(),
            expected_revision_id=revision.revision_id,
            reason="Cancel before entry",
        ),
        tenant_id="alpha",
        actor_id="author",
        strategy_id=revision.strategy_id,
    )
    snapshot = await evaluation(service, revision)
    time["now"] = snapshot.published_at
    result = await service.replay(
        revision.revision_id,
        ResearchStrategyReplayRequest(
            evaluation_snapshot_id=snapshot.snapshot_id,
            as_of=time["now"],
        ),
        tenant_id="alpha",
    )
    assert result.simulation.state == "version_ended" and result.simulation.attempts == 0
    assert result.simulation.net_pnl_scenario == 0 and result.entry_end_at == closed.recorded_at


async def test_close_after_entry_keeps_original_exit_rules_and_is_not_itself_fill(
    registered_inputs,
):
    service, terms, time = registered_inputs
    revision = await service.write(write(terms), tenant_id="alpha", actor_id="author")
    time["now"] = (
        EPOCH
        + timedelta(milliseconds=revision.proposal.levels.activation_open_ms)
        + timedelta(hours=5)
    )
    closed = await service.write(
        ResearchStrategyClose(
            request_id=uuid4(),
            expected_revision_id=revision.revision_id,
            reason="End further entries",
        ),
        tenant_id="alpha",
        actor_id="author",
        strategy_id=revision.strategy_id,
    )
    snapshot = await evaluation(service, revision)
    time["now"] = snapshot.published_at
    request = ResearchStrategyReplayRequest(
        evaluation_snapshot_id=snapshot.snapshot_id, as_of=time["now"]
    )
    result = await service.replay(revision.revision_id, request, tenant_id="alpha")
    assert result.simulation.state == "completed" and result.simulation.attempts == 1
    entry = next(event for event in result.simulation.events if event.kind == "entry")
    assert entry.observed_at_ms < int((closed.recorded_at - EPOCH).total_seconds()) * 1000
    assert result.simulation.events[-1].kind == "final_target"
    assert result.entry_end_at == closed.recorded_at
    with pytest.raises(ResearchStrategyError, match="closed_revision_use_previous"):
        await service.replay(closed.revision_id, request, tenant_id="alpha")


@pytest.mark.parametrize("ambiguous,revised", [(True, False), (False, True)])
async def test_ambiguous_ohlc_and_revised_prefix_do_not_create_favorable_returns(
    registered_inputs, ambiguous, revised
):
    service, terms, time = registered_inputs
    revision = await service.write(write(terms), tenant_id="alpha", actor_id="author")
    snapshot = await evaluation(service, revision, ambiguous=ambiguous, revised_prefix=revised)
    time["now"] = snapshot.published_at
    request = ResearchStrategyReplayRequest(
        evaluation_snapshot_id=snapshot.snapshot_id, as_of=time["now"]
    )
    if revised:
        with pytest.raises(ResearchStrategyError, match="formation_prefix_revised_or_unavailable"):
            await service.replay(revision.revision_id, request, tenant_id="alpha")
    else:
        result = await service.replay(revision.revision_id, request, tenant_id="alpha")
        assert result.simulation.state == "ambiguous" and result.simulation.net_pnl_scenario is None


@pytest.mark.parametrize("missing", ["catalog", "primary_document", "original_receipt"])
async def test_replay_requires_original_receipts_and_raw_dependencies(
    registered_inputs, monkeypatch, missing
):
    service, terms, time = registered_inputs
    revision = await service.write(write(terms), tenant_id="alpha", actor_id="author")
    snapshot = await evaluation(service, revision)
    time["now"] = snapshot.published_at
    if missing == "original_receipt":
        original_snapshot = service.publications.snapshot

        async def snapshot_without_parent(identity, **kwargs):
            if identity == revision.proposal.price_qualification.trigger_price.snapshot_id:
                return None
            return await original_snapshot(identity, **kwargs)

        monkeypatch.setattr(service.publications, "snapshot", snapshot_without_parent)
    else:
        digest = (
            terms.instrument.catalog_document_sha256
            if missing == "catalog"
            else revision.proposal.price_qualification.primary_price.history_document
        )
        original_get = service.publications.documents.get

        def unavailable_document(identity):
            if identity == digest:
                raise OSError("injected archived dependency unavailable")
            return original_get(identity)

        monkeypatch.setattr(service.publications.documents, "get", unavailable_document)
    with pytest.raises(ResearchStrategyError) as error:
        await service.replay(
            revision.revision_id,
            ResearchStrategyReplayRequest(
                evaluation_snapshot_id=snapshot.snapshot_id,
                as_of=time["now"],
            ),
            tenant_id="alpha",
        )
    assert error.value.status == 503
    assert await count(service) == 1
