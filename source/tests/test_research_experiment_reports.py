"""Trusted-inventory reports from synthetic archives, never live profit proof."""

import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError
from test_research_experiment_results import opportunity as opportunity
from test_research_experiment_results import paired as paired
from test_research_experiment_results import publications as publications
from test_research_experiment_results import registered_inputs as registered_inputs
from test_research_experiment_results import request as evaluation_request
from test_research_experiment_results import results as results

from app.repositories.research_experiment_reports import ResearchExperimentReportRepository
from app.schemas.research_experiment_report import ExperimentReportRecord, ExperimentReportWrite
from app.services.research_experiment_reports import ResearchExperimentReportService
from app.services.research_experiments import ResearchExperimentError


def request(registration_id, **changes):
    return ExperimentReportWrite.model_validate(
        dict(
            request_id=uuid4(),
            registration_id=registration_id,
            reason="Freeze all registered opportunities and their latest stored results",
        )
        | changes
    )


async def report(service, body):
    return await service.snapshot(body, tenant_id="a", actor_id="researcher")


async def test_missing_entire_result_is_counted_unknown_and_old_snapshot_is_immutable(
    results, monkeypatch
):
    results_service, manifest, selection, _, _ = results
    reports = ResearchExperimentReportService(results_service)
    first = await report(reports, request(manifest.registration_id))
    assert first.total_registered_opportunities == 1 and first.evaluated_opportunities == 0
    split = first.metrics.splits["test"]
    assert split.episodes == 1
    assert all(
        arm.unknown == 1 and arm.all_opportunity_mean_net_return_percent is None
        for arm in split.arms.values()
    )
    assert first.bindings[0].evaluation_id is None
    result = await results_service.evaluate(
        evaluation_request(manifest, selection), tenant_id="a", actor_id="researcher"
    )

    async def forbidden(*args, **kwargs):
        raise AssertionError("Report cannot replay,fetch or infer unstored results")

    monkeypatch.setattr(results_service.strategies, "replay", forbidden)
    monkeypatch.setattr(results_service.strategies.publications, "history", forbidden)
    second = await report(reports, request(manifest.registration_id))
    assert second.report_number == 2 and second.previous_report_id == first.report_id
    assert (
        second.evaluated_opportunities == 1
        and second.bindings[0].evaluation_id == result.evaluation_id
    )
    baseline = second.metrics.splits["test"].arms["price_breakout"]
    assert baseline.known == 1 and baseline.known_mean_net_return_percent > 0
    assert await reports.get(first.report_id, tenant_id="a") == first
    assert first.metrics.portfolio_pnl_evaluation == "not_evaluated"
    assert first.market_universe_completeness == "not_established"
    assert (
        first.metrics.parameter_search_audit == "local_registry_plus_declared_external_unverified"
    )


async def test_snapshot_retry_uses_exact_original_selection_even_after_more_results(results):
    result_service, manifest, selection, _, _ = results
    reports = ResearchExperimentReportService(result_service)
    body = request(manifest.registration_id)
    original = await report(reports, body)
    await result_service.evaluate(
        evaluation_request(manifest, selection), tenant_id="a", actor_id="researcher"
    )
    recovered = await report(reports, body)
    assert recovered == original and recovered.evaluated_opportunities == 0
    with pytest.raises(ResearchExperimentError, match="idempotency_conflict"):
        await report(
            reports,
            request(manifest.registration_id, request_id=body.request_id, reason="Different"),
        )


async def test_post_flush_report_failure_cannot_publish_half_a_snapshot(results, monkeypatch):
    result_service, manifest, _, _, _ = results
    reports = ResearchExperimentReportService(result_service)
    body = request(manifest.registration_id)
    append = ResearchExperimentReportRepository.append

    async def fail(self, value):
        await append(self, value)
        raise RuntimeError("injected report after flush")

    with monkeypatch.context() as patch:
        patch.setattr(ResearchExperimentReportRepository, "append", fail)
        with pytest.raises(RuntimeError, match="after flush"):
            await report(reports, body)
    record = await report(reports, body)
    assert record.report_number == 1 and record.previous_report_id is None


async def test_report_cutoff_tenant_and_typed_hash_validation(results):
    result_service, manifest, _, time, _ = results
    reports = ResearchExperimentReportService(result_service)
    record = await report(reports, request(manifest.registration_id))
    for tenant, at in (("b", None), ("a", time["now"] - timedelta(microseconds=1))):
        with pytest.raises(ResearchExperimentError, match="not_found"):
            await reports.get(record.report_id, tenant_id=tenant, as_of=at)
    with pytest.raises(ValidationError, match="manifest_invalid"):
        ExperimentReportRecord.model_validate(
            record.model_dump(mode="json") | {"input_manifest_hash": "f" * 64}
        )
    for changes in (
        dict(rows=[]),
        dict(evaluation_ids=[]),
        dict(net_return_percent="100"),
        dict(equity="10000"),
    ):
        with pytest.raises(ValidationError):
            request(manifest.registration_id, **changes)


async def test_report_history_pins_same_clock_inventory_and_never_recomputes(results, monkeypatch):
    result_service, manifest, _, _, _ = results
    reports = ResearchExperimentReportService(result_service)
    first = await report(reports, request(manifest.registration_id))
    second = await report(reports, request(manifest.registration_id))
    page = await reports.history_page(manifest.registration_id, tenant_id="a", limit=1)
    assert page.items == (second,) and page.total_reports == 2
    await report(reports, request(manifest.registration_id))

    async def forbidden(*args, **kwargs):
        raise AssertionError("GET history must not generate reports or evaluate prices")

    monkeypatch.setattr(reports, "snapshot", forbidden)
    monkeypatch.setattr(result_service, "evaluate", forbidden)
    older = await reports.history_page(
        manifest.registration_id,
        tenant_id="a",
        as_of=page.as_of,
        limit=1,
        cursor=page.next_cursor,
        snapshot_id=page.snapshot_report_id,
    )
    assert older.items == (first,) and older.total_reports == 2 and older.next_cursor is None
    fresh = await reports.history_page(manifest.registration_id, tenant_id="a")
    assert fresh.total_reports == 3 and len(fresh.items) == 3
    assert await reports.get(first.report_id, tenant_id="a") == first


async def test_empty_history_stays_empty_and_cursors_cannot_cross_known_snapshot(results):
    result_service, manifest, _, time, _ = results
    reports = ResearchExperimentReportService(result_service)
    empty = await reports.history_page(manifest.registration_id, tenant_id="a")
    assert empty.items == () and empty.total_reports == 0
    assert empty.snapshot_report_id is None and empty.next_cursor is None
    first = await report(reports, request(manifest.registration_id))
    second = await report(reports, request(manifest.registration_id))
    for kwargs, error in (
        ({"cursor": first.report_id}, "requires_cutoff_and_snapshot"),
        ({"snapshot_id": "research-experiment-report:" + "f" * 64}, "snapshot_invalid"),
        (
            {"as_of": time["now"], "snapshot_id": first.report_id, "cursor": second.report_id},
            "cursor_invalid",
        ),
    ):
        with pytest.raises(ResearchExperimentError, match=error):
            await reports.history_page(manifest.registration_id, tenant_id="a", **kwargs)
    with pytest.raises(ResearchExperimentError, match="not_found"):
        await reports.history_page(manifest.registration_id, tenant_id="b")
    before = await reports.history_page(
        manifest.registration_id, tenant_id="a", as_of=first.recorded_at - timedelta(microseconds=1)
    )
    assert before.total_reports == 0


@pytest.mark.parametrize("limit", [0, 51, True])
async def test_history_rejects_unbounded_or_boolean_limit(results, limit):
    result_service, manifest, _, _, _ = results
    with pytest.raises(ResearchExperimentError, match="limit_invalid"):
        await ResearchExperimentReportService(result_service).history_page(
            manifest.registration_id, tenant_id="a", limit=limit
        )


async def test_concurrent_report_writers_preserve_chain_and_exact_retry(results):
    result_service, manifest, _, _, _ = results
    reports = ResearchExperimentReportService(result_service)
    body = request(manifest.registration_id)
    same = await asyncio.gather(report(reports, body), report(reports, body))
    assert same[0] == same[1] and same[0].report_number == 1
    more = await asyncio.gather(
        *[report(reports, request(manifest.registration_id)) for _ in range(2)]
    )
    assert sorted(r.report_number for r in more) == [2, 3]
    page = await reports.history_page(manifest.registration_id, tenant_id="a")
    assert [r.report_number for r in page.items] == [3, 2, 1]
    assert [r.previous_report_id for r in page.items] == [
        page.items[1].report_id,
        same[0].report_id,
        None,
    ]
