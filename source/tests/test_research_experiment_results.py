"""External journal prototype; synthetic raw archives, no market-performance claim."""

import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from test_research_experiment_opportunities import opportunity as opportunity
from test_research_experiment_opportunities import paired as paired
from test_research_experiment_opportunities import publications as publications
from test_research_experiment_opportunities import registered_inputs as registered_inputs
from test_research_experiment_opportunities import request as opportunity_request
from test_research_strategy_revision_replay import evaluation

from app.db.models.eventing import EventStore
from app.repositories.research_experiment_results import (
    EVALUATION_EVENT,
    ResearchExperimentResultRepository,
)
from app.schemas.research_experiment_results import (
    ExperimentEvaluationRecord,
    ExperimentEvaluationWrite,
)
from app.services.research_experiment_results import ResearchExperimentResultService
from app.services.research_experiments import ResearchExperimentError


@pytest.fixture
async def results(opportunity):
    opportunities, registration, selection, time, revisions = opportunity
    manifest = await opportunities.register(
        opportunity_request(registration, selection), tenant_id="a", actor_id="researcher"
    )
    snapshot = await opportunities.strategies.publications.snapshot(
        selection.evaluation_snapshot_id
    )
    time["now"] = snapshot.published_at
    return ResearchExperimentResultService(opportunities), manifest, selection, time, revisions


def request(manifest, selection, **changes):
    return ExperimentEvaluationWrite.model_validate(
        dict(
            request_id=uuid4(),
            opportunity_id=manifest.opportunity_id,
            evaluation_snapshot_id=selection.evaluation_snapshot_id,
            expected_evaluation_id=None,
            reason="Derive results from frozen contracts and raw archives",
        )
        | changes
    )


async def count(service):
    async with service.database.session_factory() as session:
        return await session.scalar(
            select(func.count())
            .select_from(EventStore)
            .where(EventStore.event_type == EVALUATION_EVENT)
        )


async def evaluate(service, request):
    return await service.evaluate(request, tenant_id="a", actor_id="researcher")


async def test_derived_results_are_exact_and_receipt_recovers_without_replaying_again(
    results, monkeypatch
):
    service, manifest, selection, time, _ = results
    body = request(manifest, selection)
    first = await evaluate(service, body)
    baseline = next(r for r in first.rows if r.arm == "price_breakout")
    assert baseline.status == "completed" and baseline.net_return_percent > 0
    assert baseline.decision_at == manifest.recorded_at
    assert first.evaluation_number == 1 and first.previous_evaluation_id is None
    assert first.actual_pnl_evaluation == "not_evaluated"

    async def forbidden(*args, **kwargs):
        raise AssertionError("Retry must use the original accepted result")

    monkeypatch.setattr(
        "app.services.research_experiment_results.registered_opportunity_episode_outcomes",
        forbidden,
    )
    time["now"] += timedelta(seconds=1)
    assert await evaluate(service, body) == first and await count(service) == 1
    assert await service.get(first.evaluation_id, tenant_id="a") == first
    with pytest.raises(ResearchExperimentError, match="idempotency_conflict"):
        await evaluate(
            service, request(manifest, selection, request_id=body.request_id, reason="Changed")
        )


async def test_same_clock_result_pagination_is_frozen_and_does_not_hide_old_versions(results):
    service, manifest, selection, _, _ = results
    first = await evaluate(service, request(manifest, selection))
    second = await evaluate(
        service, request(manifest, selection, expected_evaluation_id=first.evaluation_id)
    )
    page = await service.history_page(manifest.opportunity_id, tenant_id="a", limit=1)
    assert page.items == (second,) and page.total_evaluations == 2
    await evaluate(
        service, request(manifest, selection, expected_evaluation_id=second.evaluation_id)
    )
    older = await service.history_page(
        manifest.opportunity_id,
        tenant_id="a",
        limit=1,
        cursor=page.next_cursor,
        as_of=page.as_of,
        snapshot_id=page.snapshot_evaluation_id,
    )
    assert older.items == (first,) and older.total_evaluations == 2 and older.next_cursor is None
    assert await service.get(first.evaluation_id, tenant_id="a") == first


async def test_parallel_distinct_writes_cannot_both_replace_one_head(results):
    service, manifest, selection, _, _ = results
    values = await asyncio.gather(
        evaluate(service, request(manifest, selection)),
        evaluate(service, request(manifest, selection)),
        return_exceptions=True,
    )
    assert sum(isinstance(v, ExperimentEvaluationRecord) for v in values) == 1
    assert (
        sum(
            isinstance(v, ResearchExperimentError)
            and str(v) == "experiment_evaluation_head_conflict"
            for v in values
        )
        == 1
    )
    assert await count(service) == 1


async def test_post_flush_failure_rolls_back_before_a_retry(results, monkeypatch):
    service, manifest, selection, _, _ = results
    append = ResearchExperimentResultRepository.append

    async def fail(self, value):
        await append(self, value)
        raise RuntimeError("injected evaluation flush failure")

    body = request(manifest, selection)
    with monkeypatch.context() as patch:
        patch.setattr(ResearchExperimentResultRepository, "append", fail)
        with pytest.raises(RuntimeError, match="flush failure"):
            await evaluate(service, body)
    assert await count(service) == 0
    assert (await evaluate(service, body)).evaluation_number == 1


async def test_known_result_is_not_overwritten_by_older_source_or_hidden_by_tenant_or_cutoff(
    results,
):
    service, manifest, selection, time, revisions = results
    first = await evaluate(service, request(manifest, selection))
    old_root = revisions[0].proposal.terms.sources.snapshot_id
    with pytest.raises(ResearchExperimentError, match="knowledge_clock_regression"):
        await evaluate(
            service,
            request(
                manifest,
                selection,
                expected_evaluation_id=first.evaluation_id,
                evaluation_snapshot_id=old_root,
            ),
        )
    assert await count(service) == 1
    for tenant, at in (("b", None), ("a", time["now"] - timedelta(microseconds=1))):
        with pytest.raises(ResearchExperimentError, match="not_found"):
            await service.get(first.evaluation_id, tenant_id=tenant, as_of=at)
    with pytest.raises(ResearchExperimentError, match="requires_cutoff_and_snapshot"):
        await service.history_page(
            manifest.opportunity_id, tenant_id="a", cursor=first.evaluation_id
        )


async def test_prefix_revision_is_recorded_as_unknown_while_previous_result_remains(results):
    service, manifest, selection, time, revisions = results
    first = await evaluate(service, request(manifest, selection))
    bad = await evaluation(service.strategies, revisions[0], revised_prefix=True)
    time["now"] = bad.published_at
    unknown = await evaluate(
        service,
        request(
            manifest,
            selection,
            expected_evaluation_id=first.evaluation_id,
            evaluation_snapshot_id=bad.snapshot_id,
        ),
    )
    baseline = next(r for r in unknown.rows if r.arm == "price_breakout")
    assert baseline.status == "source_unavailable" and baseline.net_return_percent is None
    assert await service.get(first.evaluation_id, tenant_id="a") == first
    assert unknown.previous_evaluation_id == first.evaluation_id and await count(service) == 2


async def test_clients_cannot_upload_returns_and_payload_hash_tampering_is_detected(results):
    service, manifest, selection, _, _ = results
    with pytest.raises(ValidationError):
        request(manifest, selection, net_return_percent="100000")
    first = await evaluate(service, request(manifest, selection))
    with pytest.raises(ValidationError, match="result_hash_invalid"):
        ExperimentEvaluationRecord.model_validate(
            first.model_dump(mode="json") | {"result_hash": "f" * 64}
        )
